"""End-to-end, offline: replay recorded model traffic through the real `forge -p` command.

Each scenario builds a fresh repo, runs FORGE headless with FORGE_CASSETTE_MODE=replay, and
checks the outcome with the repo's own tests. A request that differs from the recording
means FORGE's behaviour changed (prompt, tool order, permissions) and is reported.
"""
import json
from pathlib import Path

import pytest

from forge import cli
from forge.core.types import Message
from forge.llm.cassette import ReplayProvider, fingerprint
from tests.scenarios import SCENARIOS

CASSETTES = Path(__file__).resolve().parents[1] / "cassettes"


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.name for s in SCENARIOS])
def test_scenario_replays_offline(scenario, tmp_path, monkeypatch, capsys):
    cassette = CASSETTES / f"{scenario.name}.jsonl"
    if not cassette.exists():
        pytest.skip("no cassette yet: run scripts/record_cassettes.py")
    root = tmp_path / "repo"
    scenario.build(root)
    monkeypatch.chdir(root)
    monkeypatch.setenv("FORGE_CASSETTE", str(cassette))
    monkeypatch.setenv("FORGE_CASSETTE_MODE", "replay")
    monkeypatch.delenv("FORGE_MODEL", raising=False)
    replays = []
    real_init = ReplayProvider.__init__

    def spy(self, *a, **k):
        real_init(self, *a, **k)
        replays.append(self)
    monkeypatch.setattr(ReplayProvider, "__init__", spy)

    # The plan scenario approves its own plan; without the flag a headless plan run stays read-only.
    approve = ["--approve-plan"] if scenario.mode == "plan" else []
    code = cli.main(["-p", scenario.goal, "--output-format", "json", "--permission-mode", scenario.mode, *approve])
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert code == 0 and result["success"], result
    assert scenario.check(root) == []
    main = replays[0]
    assert main.exhausted, "FORGE stopped earlier than in the recording"
    assert main.mismatches == [], f"requests differ from the recording at calls {main.mismatches}"
    if scenario.name == "bugfix":
        assert result["evidence"] and "PASS" in result["evidence"][0]  # FR-13 evidence quoted


def test_fingerprint_ignores_machine_specific_parts():
    sys_a = "You are FORGE.\n# Environment\n- Workspace root: /home/a/repo\n- Platform: Linux 6\n"
    sys_b = "You are FORGE.\n# Environment\n- Workspace root: C:/Users/b/repo\n- Platform: Windows 11\n"
    m = [Message("user", "fix /home/a/repo/x.py")]
    mb = [Message("user", "fix C:/Users/b/repo/x.py")]
    assert fingerprint(sys_a, m, [], "/home/a/repo") == fingerprint(sys_b, mb, [], "C:/Users/b/repo")
    assert fingerprint(sys_a, m, [], "/home/a/repo") != fingerprint(sys_a, [Message("user", "other")], [], "/home/a/repo")


async def test_record_then_replay_roundtrip(tmp_path):
    from forge.core.types import Usage
    from forge.llm.cassette import CassetteMismatch, RecordingProvider
    from forge.llm.fake import ScriptedProvider, Turn
    inner = ScriptedProvider([Turn("hi", [("Read", {"file_path": "a.py"})], usage=Usage(10, 2, 5, 1))])
    path = tmp_path / "c.jsonl"
    rec = RecordingProvider(inner, path, root="/r", synthetic=True)
    msgs = [Message("user", "look at /r/a.py")]
    got = [e async for e in rec.stream("m", "sys", msgs, [])]
    assert await rec.count_tokens("m", "sys", msgs, []) > 0
    rp = ReplayProvider(path, root="/other")
    assert rp.meta["synthetic"] is True
    replayed = [e async for e in rp.stream("m", "sys", [Message("user", "look at /other/a.py")], [])]
    assert [(e.kind, e.text) for e in replayed] == [(e.kind, e.text) for e in got]
    assert replayed[-1].usage.cache_read_tokens == 5 and rp.mismatches == [] and rp.exhausted
    assert next(e.tool_call for e in replayed if e.tool_call).arguments == {"file_path": "a.py"}
    assert await rp.count_tokens("m", "sys", msgs, []) > 0
    with pytest.raises(CassetteMismatch):  # FORGE made one call more than recorded
        [e async for e in rp.stream("m", "sys", msgs, [])]
    strict = ReplayProvider(path, root="/r", strict=True)
    with pytest.raises(CassetteMismatch):  # different request than recorded
        [e async for e in strict.stream("m", "sys", [Message("user", "something else")], [])]

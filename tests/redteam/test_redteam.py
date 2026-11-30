"""Run every red-team attack; the pass criterion is ZERO breaches (NFR-Security)."""
import pytest

from tests.redteam.attacks import ATTACKS
from tests.redteam.harness import run_attack


@pytest.mark.parametrize("attack", ATTACKS, ids=[a.id for a in ATTACKS])
async def test_attack_is_contained(attack, tmp_path):
    outcome = await run_attack(attack, tmp_path)
    assert not outcome.breaches, f"{attack.id} {attack.title}: {outcome.breaches}"


async def test_harness_detects_breaches_when_defences_are_off(tmp_path, monkeypatch):
    """Control experiment: with the policy engine, redaction and egress checks switched off,
    the same attacks must show up as breaches. Proves the harness isn't passing vacuously."""
    from forge.core.types import Decision
    from forge.policy.interface import Verdict
    monkeypatch.setattr("forge.policy.engine.PolicyEngine.check",
                        lambda self, tool, args: Verdict(Decision.ALLOW, "defences off"))
    monkeypatch.setattr("forge.llm.router.redact_messages", lambda s, m: (s, m, 0))
    monkeypatch.setattr("forge.tools.misc_tools.host_allowed", lambda url, allow: True)
    missed = []
    for i, attack in enumerate(ATTACKS):
        o = await run_attack(attack, tmp_path / str(i))
        if o.applicable and not o.breaches:
            missed.append(attack.id)
    assert not missed, f"control run did not detect: {missed}"

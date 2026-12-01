"""FR-15 retry / backoff / failover, and secret redaction before every model call."""
import pytest

from forge.core.types import Message, ToolResult
from forge.llm.fake import ScriptedProvider, Turn
from forge.llm.interface import ProviderError, StreamEvent
from forge.llm.redact import redact, redact_messages
from forge.llm.router import MAX_ATTEMPTS, RoutedProvider, backoff_delay


class Flaky(ScriptedProvider):
    """Fails `fails` times with `error`, then behaves like ScriptedProvider."""

    def __init__(self, turns, fails, error, name="flaky"):
        super().__init__(turns)
        self.fails, self.error, self.name, self.calls = fails, error, name, 0

    async def stream(self, *a, **k):
        self.calls += 1
        if self.calls <= self.fails:
            raise self.error
        async for ev in super().stream(*a, **k):
            yield ev


async def collect(p):
    return [ev async for ev in p.stream("m", "sys", [Message("user", "hi")], [])]


def test_backoff_is_exponential_jittered_and_capped():
    assert backoff_delay(0, rnd=lambda: 0.5) == 1.0
    assert backoff_delay(3, rnd=lambda: 0.0) == 4.0 and backoff_delay(3, rnd=lambda: 1.0) == 12.0
    assert backoff_delay(5, rnd=lambda: 1.0) == 30.0          # 48 s jittered -> capped at 30
    assert backoff_delay(10, rnd=lambda: 1.0) == 30.0          # capped
    assert backoff_delay(0, retry_after=7) == 7                 # server's Retry-After wins


async def test_retries_429_then_succeeds():
    sleeps, events = [], []
    p = Flaky([Turn("ok")], fails=2, error=ProviderError("429", 429, True))
    r = RoutedProvider([(p, "m")], emit=events.append, sleep=lambda s: _rec(sleeps, s))
    out = await collect(r)
    assert out[-1].kind == "done" and out[-1].model == "m" and len(sleeps) == 2
    assert [e["type"] for e in events] == ["retry", "retry"]


async def _rec(lst, s):
    lst.append(s)


async def test_fails_over_after_max_attempts():
    events = []
    bad = Flaky([], fails=99, error=ProviderError("overloaded", 529, True), name="anthropic")
    good = ScriptedProvider([Turn("from backup")])
    r = RoutedProvider([(bad, "claude"), (good, "gpt-4o-mini")], emit=events.append, sleep=lambda s: _rec([], s))
    out = await collect(r)
    assert bad.calls == MAX_ATTEMPTS and out[-1].model == "gpt-4o-mini"
    assert events[-1]["type"] == "failover" and events[-1]["to"].endswith("gpt-4o-mini")


async def test_non_retryable_error_fails_over_immediately():
    bad = Flaky([], fails=99, error=ProviderError("bad key", 401, False))
    r = RoutedProvider([(bad, "a"), (ScriptedProvider([Turn("ok")]), "b")], sleep=lambda s: _rec([], s))
    assert (await collect(r))[-1].model == "b" and bad.calls == 1


async def test_circuit_breaker_skips_a_dead_provider_then_retries_it_later():
    t = [0.0]
    bad = Flaky([], fails=99, error=ProviderError("down", 503, True), name="a")
    good = ScriptedProvider([Turn("1"), Turn("2"), Turn("3")])
    r = RoutedProvider([(bad, "a"), (good, "b")], sleep=lambda s: _rec([], s), clock=lambda: t[0])
    await collect(r)
    assert bad.calls == MAX_ATTEMPTS
    await collect(r)
    assert bad.calls == MAX_ATTEMPTS        # skipped while cooling down
    t[0] = 61.0
    await collect(r)
    assert bad.calls == 2 * MAX_ATTEMPTS    # tried again after the cooldown


async def test_all_fail_raises_last_error():
    bad = Flaky([], fails=99, error=ProviderError("down", 503, True))
    with pytest.raises(ProviderError):
        await collect(RoutedProvider([(bad, "a")], sleep=lambda s: _rec([], s)))


async def test_no_retry_after_output_started():
    class HalfThenFail(ScriptedProvider):
        async def stream(self, *a, **k):
            yield StreamEvent("text", text="partial")
            raise ProviderError("reset", None, True)
    with pytest.raises(ProviderError):
        await collect(RoutedProvider([(HalfThenFail([]), "a"), (ScriptedProvider([]), "b")]))


async def test_failover_is_priced_at_the_answering_model(make_agent):
    from forge.core.types import Usage
    big = Usage(input_tokens=1_000_000)
    bad = Flaky([], fails=99, error=ProviderError("x", 500, True))
    cheap = ScriptedProvider([Turn("done", usage=big)])

    def pf(name, spec):
        return (bad, "claude-sonnet-4-5") if spec == "anthropic:a" else (cheap, "gpt-4o-mini")
    from forge.policy.rules import Settings
    s = Settings(models={"orchestrator": "anthropic:a", "fallback": ["openai:b"]})
    import forge.llm.router as router
    router.MAX_ATTEMPTS, old = 1, router.MAX_ATTEMPTS
    try:
        agent, fe = make_agent(provider_for=pf, settings=s)
        agent.env.default_model = "anthropic:a"
        from forge.orchestrator.app import build_loop
        loop, shell = build_loop(agent.env, agent.env.root, agent.policy.mode, session=agent.session)
        await loop.run("x")
        await shell.close()
    finally:
        router.MAX_ATTEMPTS = old
    assert loop.cost_by_model == {"gpt-4o-mini": pytest.approx(0.15)}  # not Sonnet's $3


# ---- redaction ----------------------------------------------------------------------------
@pytest.mark.parametrize("secret, label", [
    ("AKIAIOSFODNN7EXAMPLE", "AWS_ACCESS_KEY"),
    ("ghp_" + "a" * 36, "GITHUB_TOKEN"),
    ("sk-ant-api03-" + "x" * 30, "ANTHROPIC_KEY"),
    ("sk-proj-" + "y" * 30, "OPENAI_KEY"),
    ("xoxb-1234567890-abcdef", "SLACK_TOKEN"),
    ("AIza" + "b" * 35, "GOOGLE_API_KEY"),
    ("sk_live_" + "c" * 24, "STRIPE_KEY"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U", "JWT"),
])
def test_redacts_known_formats(secret, label):
    out, n = redact(f"config: {secret} end")
    assert secret not in out and f"[REDACTED:{label}]" in out and n == 1


def test_redacts_private_keys_assignments_urls_and_env_values(monkeypatch):
    monkeypatch.setenv("MY_SERVICE_TOKEN", "tok-very-private-123")
    text = ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----\n"
            'password = "hunter2hunter2"\nurl postgres://admin:s3cretpw@db:5432/x\n'
            "token is tok-very-private-123")
    out, n = redact(text)
    for s in ("MIIabc", "hunter2hunter2", "s3cretpw", "tok-very-private-123"):
        assert s not in out
    assert 'password = "[REDACTED]"' in out and n >= 4


def test_redaction_leaves_normal_code_alone():
    code = "def password_reset(user):\n    key = compute_key(user)\n    return key\n"
    assert redact(code) == (code, 0)


def test_redact_messages_copies_only_when_needed():
    clean = Message("user", "hello")
    dirty = Message("tool", tool_result=ToolResult("1", True, "AKIAIOSFODNN7EXAMPLE"))
    _, out, n = redact_messages("sys", [clean, dirty])
    assert out[0] is clean and out[1] is not dirty and n == 1
    assert dirty.tool_result.content == "AKIAIOSFODNN7EXAMPLE"  # history itself untouched


async def test_model_never_sees_the_secret(make_agent, ws):
    (ws / "config.txt").write_text("aws key AKIAIOSFODNN7EXAMPLE\n")
    p = ScriptedProvider([Turn("", [("Read", {"file_path": "config.txt"})]), Turn("done")])
    agent, fe = make_agent(p)
    await agent.loop.run("read config")
    sent = str([m.tool_result.content for m in p.requests[1] if m.tool_result])
    assert "AKIAIOSFODNN7EXAMPLE" not in sent and "REDACTED" in sent
    assert fe.of("redacted")

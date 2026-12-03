"""The real Anthropic and OpenAI adapters, driven by fake HTTP servers that speak each API's
actual streaming (server-sent events) format. No API key or network needed."""
import json

import httpx2 as httpx  # both SDKs (anthropic 2.x, openai 2.x) are built on httpx2
import pytest

from forge.core.types import Message, ToolCall, ToolResult
from forge.llm.anthropic_provider import AnthropicProvider
from forge.llm.interface import ProviderError
from forge.llm.openai_provider import OpenAIProvider

TOOLS = [{"name": "Read", "description": "read", "input_schema": {"type": "object", "properties": {
    "file_path": {"type": "string"}}, "required": ["file_path"]}}]
HISTORY = [Message("user", "what is in a.py?"),
           Message("assistant", "", [ToolCall("toolu_1", "Read", {"file_path": "a.py"})]),
           Message("tool", tool_result=ToolResult("toolu_1", True, "x = 1",
                                                  meta={"image": {"media_type": "image/png", "data": "AAAA"}}))]


def sse(events):
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


ANTHROPIC_STREAM = [
    ("message_start", {"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-4-5", "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 1, "cache_read_input_tokens": 900,
                  "cache_creation_input_tokens": 30}}}),
    ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Let me "}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "check."}}),
    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
    ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {
        "type": "tool_use", "id": "toolu_2", "name": "Read", "input": {}}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {
        "type": "input_json_delta", "partial_json": '{"file_path": "b'}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {
        "type": "input_json_delta", "partial_json": '.py"}'}}),
    ("content_block_stop", {"type": "content_block_stop", "index": 1}),
    ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                       "usage": {"output_tokens": 42}}),
    ("message_stop", {"type": "message_stop"}),
]


def anthropic_with(handler):
    import anthropic
    client = anthropic.AsyncAnthropic(api_key="sk-ant-test", max_retries=0,
                                      http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return AnthropicProvider(client=client)


async def test_anthropic_stream_text_tool_calls_usage_and_request_shape():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, content=sse(ANTHROPIC_STREAM), headers={"content-type": "text/event-stream"})

    events = [e async for e in anthropic_with(handler).stream("claude-sonnet-4-5", "SYS", HISTORY, TOOLS)]
    assert "".join(e.text for e in events if e.kind == "text") == "Let me check."
    call = next(e.tool_call for e in events if e.kind == "tool_call")
    assert (call.id, call.name, call.arguments) == ("toolu_2", "Read", {"file_path": "b.py"})
    done = events[-1]
    assert done.kind == "done" and done.stop_reason == "tool_use"
    assert (done.usage.input_tokens, done.usage.output_tokens) == (120, 42)
    assert (done.usage.cache_read_tokens, done.usage.cache_write_tokens) == (900, 30)
    body = seen["body"]  # what was actually sent
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    result = body["messages"][2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1"
    assert result["content"][1]["type"] == "image"  # images from Read reach the model
    assert body["stream"] is True


@pytest.mark.parametrize("status, retryable", [(429, True), (529, True), (500, True), (400, False), (401, False)])
async def test_anthropic_errors_become_provider_errors(status, retryable):
    def handler(req):
        return httpx.Response(status, json={"type": "error", "error": {"type": "x", "message": "nope"}},
                              headers={"retry-after": "3"})
    with pytest.raises(ProviderError) as e:
        [ev async for ev in anthropic_with(handler).stream("m", "s", HISTORY[:1], TOOLS)]
    assert e.value.status == status and e.value.retryable == retryable
    assert e.value.retry_after == 3.0


async def test_anthropic_connection_error_is_retryable():
    def handler(req):
        raise httpx.ConnectError("network is down")
    with pytest.raises(ProviderError) as e:
        [ev async for ev in anthropic_with(handler).stream("m", "s", HISTORY[:1], TOOLS)]
    assert e.value.retryable and e.value.status is None


async def test_anthropic_exact_token_count():
    def handler(req):
        assert req.url.path.endswith("/count_tokens")
        return httpx.Response(200, json={"input_tokens": 4321})
    assert await anthropic_with(handler).count_tokens("m", "s", HISTORY, TOOLS) == 4321


def test_anthropic_needs_a_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ProviderError):
        AnthropicProvider()


# ---- OpenAI -------------------------------------------------------------------------------
def chunk(delta=None, finish=None, usage=None):
    c = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "gpt-4.1",
         "choices": [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage:
        c["usage"] = usage
    return f"data: {json.dumps(c)}\n\n"


OPENAI_STREAM = (
    chunk({"role": "assistant", "content": "Checking"}) + chunk({"content": " now."})
    + chunk({"tool_calls": [{"index": 0, "id": "call_9", "type": "function",
                             "function": {"name": "Read", "arguments": '{"file_'}}]})
    + chunk({"tool_calls": [{"index": 0, "function": {"arguments": 'path": "c.py"}'}}]})
    + chunk({"tool_calls": [{"index": 1, "id": "call_10", "type": "function",
                             "function": {"name": "Read", "arguments": "not json"}}]})
    + chunk({}, finish="tool_calls")
    + chunk(None, usage={"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050,
                         "prompt_tokens_details": {"cached_tokens": 700}})
    + "data: [DONE]\n\n")


def openai_with(handler):
    import openai
    client = openai.AsyncOpenAI(api_key="sk-test", max_retries=0,
                                http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return OpenAIProvider(client=client)


async def test_openai_stream_and_request_shape():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, content=OPENAI_STREAM.encode(), headers={"content-type": "text/event-stream"})

    events = [e async for e in openai_with(handler).stream("gpt-4.1", "SYS", HISTORY, TOOLS)]
    assert "".join(e.text for e in events if e.kind == "text") == "Checking now."
    calls = [e.tool_call for e in events if e.kind == "tool_call"]
    assert calls[0].arguments == {"file_path": "c.py"} and calls[0].id == "call_9"
    assert calls[1].arguments == {"__invalid_json__": "not json"}  # reported to the model by schema check
    done = events[-1]
    assert (done.usage.input_tokens, done.usage.cache_read_tokens, done.usage.output_tokens) == (300, 700, 50)
    body = seen["body"]
    assert body["messages"][0] == {"role": "system", "content": "SYS"}
    assert body["messages"][2]["tool_calls"][0]["function"]["name"] == "Read"
    assert body["messages"][3]["role"] == "tool" and body["messages"][4]["role"] == "user"  # image follow-up
    assert body["stream_options"] == {"include_usage": True} and body["tools"][0]["type"] == "function"
    key = body["prompt_cache_key"]  # same prefix -> same key -> same cache servers (FR-08)
    assert key.startswith("forge-") and len(key) == 22
    [e async for e in openai_with(handler).stream("gpt-4.1", "SYS", HISTORY[:1], TOOLS)]
    assert seen["body"]["prompt_cache_key"] == key
    [e async for e in openai_with(handler).stream("gpt-4.1", "OTHER", HISTORY[:1], TOOLS)]
    assert seen["body"]["prompt_cache_key"] != key
    groq = openai_with(handler)
    groq.name = "groq"
    [e async for e in groq.stream("m", "SYS", HISTORY[:1], TOOLS)]
    assert "prompt_cache_key" not in seen["body"]   # only sent to OpenAI itself


async def test_rate_limit_wait_is_read_from_groq_message():
    msg = {"error": {"message": "Rate limit reached ... Please try again in 8.025s. Need more tokens?",
                     "type": "tokens", "code": "rate_limit_exceeded"}}
    with pytest.raises(ProviderError) as e:
        [ev async for ev in openai_with(lambda r: httpx.Response(429, json=msg)).stream("m", "s", HISTORY[:1], [])]
    assert e.value.retryable and e.value.retry_after == 8.025


class FakeEncoding:
    """Stand-in for a tiktoken vocabulary, so the test never downloads anything."""
    @staticmethod
    def encode(text):
        return text.split()


async def test_openai_errors_and_token_count(monkeypatch):
    import tiktoken
    monkeypatch.setattr(tiktoken, "encoding_for_model", lambda m: (_ for _ in ()).throw(KeyError(m)))
    monkeypatch.setattr(tiktoken, "get_encoding", lambda name: FakeEncoding())
    def handler(req):
        return httpx.Response(503, json={"error": {"message": "overloaded"}}, headers={"retry-after": "2"})
    with pytest.raises(ProviderError) as e:
        [ev async for ev in openai_with(handler).stream("gpt-4.1", "s", HISTORY[:1], TOOLS)]
    assert e.value.retryable and e.value.retry_after == 2.0

    def broke(req):  # the error a real account with no credits returns
        return httpx.Response(429, json={"error": {"message": "You have no credits remaining.",
                                                   "type": "insufficient_quota", "code": "credit_balance_exhausted"}})
    with pytest.raises(ProviderError) as e:
        [ev async for ev in openai_with(broke).stream("gpt-4.1", "s", HISTORY[:1], [])]
    assert e.value.status == 429 and not e.value.retryable   # fail over at once, don't wait

    def down(req):
        raise httpx.ConnectError("no route")
    with pytest.raises(ProviderError) as e:
        [ev async for ev in openai_with(down).stream("gpt-4.1", "s", HISTORY[:1], [])]
    assert e.value.retryable
    n = await openai_with(handler).count_tokens("gpt-4.1", "You are FORGE.", HISTORY, TOOLS)
    assert 20 < n < 400


async def test_openai_count_without_tiktoken_data_falls_back(monkeypatch):
    import tiktoken

    def offline(*a):
        raise OSError("no network")
    monkeypatch.setattr(tiktoken, "encoding_for_model", offline)
    with pytest.raises(ProviderError):
        await openai_with(lambda r: httpx.Response(200)).count_tokens("gpt-4.1", "s", [], [])


def test_openai_needs_a_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ProviderError):
        OpenAIProvider()


def test_groq_is_an_openai_compatible_second_provider(monkeypatch):
    from forge.orchestrator.app import _make_real_provider
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "x" * 30)
    p, model = _make_real_provider("groq:openai/gpt-oss-120b")
    assert (p.name, model) == ("groq", "openai/gpt-oss-120b")
    assert str(p.client.base_url).rstrip("/") == "https://api.groq.com/openai/v1"
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(ProviderError, match="GROQ_API_KEY is not set"):
        _make_real_provider("groq:openai/gpt-oss-120b")


def test_groq_keys_are_redacted():
    from forge.llm.redact import redact
    assert "gsk_" not in redact("key=gsk_" + "A1" * 20)[0]


def test_new_model_prices():
    from forge.core.types import Usage
    from forge.llm.prices import cost
    u = Usage(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000)
    assert cost("gpt-5-mini", u) == pytest.approx(0.25 + 2.00 + 0.025)
    assert cost("openai/gpt-oss-120b", u) == pytest.approx(0.15 + 0.60 + 0.075)


def test_ollama_local_models_are_free(monkeypatch):
    from forge.core.types import Usage
    from forge.llm.prices import cost
    from forge.orchestrator.app import _make_real_provider
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    p, model = _make_real_provider("ollama:qwen2.5-coder:7b")
    assert (p.name, model) == ("ollama", "qwen2.5-coder:7b")
    assert str(p.client.base_url).rstrip("/") == "http://127.0.0.1:11434/v1"
    assert cost("qwen2.5-coder:7b", Usage(input_tokens=10**6, output_tokens=10**6)) == 0.0
    assert cost("unknown-model", Usage(input_tokens=10**6)) > 0   # unknown is still charged


def test_missing_key_falls_back_to_the_main_model():
    """`forge --model ollama:...` must work with no OpenAI/Groq keys: tiers and fallbacks
    whose provider can't be built are skipped, ending at the main model."""
    from types import SimpleNamespace

    from forge.orchestrator.app import routed_provider

    def provider_for(agent, spec):
        if not spec.startswith("ollama:"):
            raise ProviderError(f"key for {spec} is not set")
        return object(), spec.partition(":")[2]
    env = SimpleNamespace(settings=SimpleNamespace(models={"fallback": ["groq:x"]}),
                          default_model="ollama:llama3.1:8b", provider_for=provider_for)
    rp, model = routed_provider(env, "summariser", "groq:openai/gpt-oss-120b", lambda e: None)
    assert model == "llama3.1:8b" and len(rp.chain) == 1
    env.default_model = "openai:gpt-5-mini"
    with pytest.raises(ProviderError, match="groq:openai/gpt-oss-120b"):
        routed_provider(env, "main", "groq:openai/gpt-oss-120b", lambda e: None)


async def test_groq_invented_tool_name_becomes_a_normal_unknown_tool_call():
    """Groq aborts the stream when the model calls a tool that wasn't offered ('glob' for 'Glob').
    Found on the first real Groq run: it crashed FORGE. Now the model gets UNKNOWN_TOOL and retries."""
    body = ('data: {"id":"1","object":"chat.completion.chunk","created":1,"model":"m","choices":'
            '[{"index":0,"delta":{"content":"Let me look."},"finish_reason":null}]}\n\n'
            'data: {"error":{"message":"Tool call validation failed: attempted to call tool '
            '\'glob\' which was not in request.tools","type":"invalid_request_error"}}\n\n')

    def handler(req):
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})
    events = [e async for e in openai_with(handler).stream("m", "s", HISTORY[:1], TOOLS)]
    assert [e.kind for e in events] == ["text", "tool_call", "done"]
    assert events[1].tool_call.name == "glob" and events[1].tool_call.arguments == {}

    other = 'data: {"error":{"message":"server hiccup","type":"server_error"}}\n\n'
    with pytest.raises(ProviderError) as e:
        [ev async for ev in openai_with(lambda r: httpx.Response(
            200, content=other.encode(), headers={"content-type": "text/event-stream"})).stream("m", "s", HISTORY[:1], [])]
    assert e.value.retryable and e.value.status is None

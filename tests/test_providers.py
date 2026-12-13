import asyncio
import json

import httpx
import pytest

from livewire.brain import BrainContext, LocalBrain
from livewire.providers import (
    Conversation, GeminiProvider, LocalProvider, OpenAICompatProvider, ProviderError, ResilientBrain, build_brain,
)

pytestmark = pytest.mark.anyio


class Scripted:
    """Fake provider: yields tokens, then optionally raises or hangs."""

    def __init__(self, tokens=(), fail=None, hang_after=None, name="remote"):
        self.tokens, self.fail, self.hang_after, self.name, self.calls = list(tokens), fail, hang_after, name, 0

    async def stream(self, text, convo):
        self.calls += 1
        for i, t in enumerate(self.tokens):
            if self.hang_after is not None and i == self.hang_after:
                await asyncio.sleep(3600)
            yield t
        if self.fail:
            raise self.fail


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


async def collect(brain, text="what is dns", convo=None):
    events, out = [], []

    async def hook(info):
        events.append(info)

    async for src, tok in brain.stream(text, convo or Conversation(), hook):
        out.append((src, tok))
    return out, events


def local_text(text="what is dns"):
    return LocalBrain().reply(text, BrainContext()).text


async def test_primary_success_passes_through():
    out, events = await collect(ResilientBrain(Scripted(["Hel", "lo"])))
    assert out == [("remote", "Hel"), ("remote", "lo")] and events == []


async def test_error_before_first_token_falls_back_to_local():
    out, events = await collect(ResilientBrain(Scripted(fail=ConnectionError("refused"))))
    assert {s for s, _ in out} == {"local"}
    assert "".join(t for _, t in out) == local_text()
    assert events[0]["status"] == "degraded" and events[0]["partial"] is False
    assert "ConnectionError" in events[0]["reason"]


async def test_first_token_timeout_falls_back():
    b = ResilientBrain(Scripted(["x"], hang_after=0), first_token_timeout=0.05)
    out, events = await collect(b)
    assert out[0][0] == "local" and "no first token within 0.05s" in events[0]["reason"]


async def test_mid_stream_failure_keeps_partial_then_local_continues():
    b = ResilientBrain(Scripted(["Partial", " answer"], fail=RuntimeError("boom")))
    out, events = await collect(b)
    assert out[:2] == [("remote", "Partial"), ("remote", " answer")]
    assert "".join(t for s, t in out if s == "local").strip() == local_text()
    assert events[0]["partial"] is True


async def test_cooldown_skips_primary_then_retries_and_restores():
    clock, primary = Clock(), Scripted(fail=OSError("down"))
    b = ResilientBrain(primary, clock=clock, cooldown_s=30)
    await collect(b)
    assert b.active == "local" and primary.calls == 1
    clock.t = 10
    out, _ = await collect(b)
    assert primary.calls == 1 and out[0][0] == "local"       # benched: not even tried
    clock.t = 31
    primary.fail, primary.tokens = None, ["back"]
    out, events = await collect(b)
    assert out == [("remote", "back")] and events[0]["status"] == "restored" and not b.degraded


def sse(lines):
    return "".join(f"data: {line}\n\n" for line in lines).encode()


async def test_openai_compatible_sse_parsing_and_request_shape():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        chunks = [json.dumps({"choices": [{"delta": {"content": c}}]}) for c in ["Hi", " there", "."]]
        return httpx.Response(200, content=sse(chunks + ["[DONE]"]))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    p = OpenAICompatProvider("http://x/v1", "m", "k", client=client)
    convo = Conversation()
    convo.add("earlier", "reply")
    assert [t async for t in p.stream("hello", convo)] == ["Hi", " there", "."]
    assert seen["auth"] == "Bearer k" and seen["body"]["stream"] is True
    assert [m["role"] for m in seen["body"]["messages"]] == ["system", "user", "assistant", "user"]


async def test_openai_http_error_or_truncated_stream_triggers_fallback():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    p = OpenAICompatProvider("http://x/v1", "m", client=client)
    with pytest.raises(ProviderError):
        [t async for t in p.stream("hi", Conversation())]
    out, events = await collect(ResilientBrain(p))
    assert out[0][0] == "local" and "HTTP 503" in events[0]["reason"]
    # connection closes after one chunk, with no [DONE] and no finish_reason
    cut = sse([json.dumps({"choices": [{"delta": {"content": "Par"}}]})])
    p = OpenAICompatProvider("http://x/v1", "m", client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=cut))))
    out, events = await collect(ResilientBrain(p))
    assert out[0] == ("openai", "Par") and "ended before completion" in events[0]["reason"]


async def test_gemini_sse_parsing():
    def handler(request):
        assert request.headers["x-goog-api-key"] == "g"
        assert request.url.path.endswith(":streamGenerateContent")
        body = [json.dumps({"candidates": [{"content": {"parts": [{"text": t}]}}]}) for t in ["One", " two."]]
        body.append(json.dumps({"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}))
        return httpx.Response(200, content=sse(body))

    p = GeminiProvider("g", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert [t async for t in p.stream("hi", Conversation())] == ["One", " two."]


async def test_local_provider_updates_context_deterministically():
    p, c1, c2 = LocalProvider(), Conversation(), Conversation()
    a = "".join([t async for t in p.stream("what is git", c1)])
    b = "".join([t async for t in p.stream("what is git", c2)])
    assert a == b and c1.brain_ctx == c2.brain_ctx and c1.brain_ctx.last_topic == "git"


def test_build_brain_from_env():
    assert build_brain({}).primary is None
    b = build_brain({"LIVEWIRE_PROVIDER": "gemini"})
    assert b.primary is None and "GEMINI_API_KEY" in b.status()["reason"]
    b = build_brain({"LIVEWIRE_PROVIDER": "openai", "OPENAI_BASE_URL": "http://localhost:11434/v1"})
    assert isinstance(b.primary, OpenAICompatProvider)          # keyless local server is allowed
    assert build_brain({"LIVEWIRE_PROVIDER": "gemini", "GEMINI_API_KEY": "k"}).status()["active"] == "gemini"

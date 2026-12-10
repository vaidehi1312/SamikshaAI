"""Exercises the live-LLM code paths with stubbed endpoints (no network, no keys)."""
import json
from types import SimpleNamespace as NS

import httpx

from samiksha import llm, runner
from samiksha.agents.presets import BUILTIN_AGENTS
from samiksha.scenarios import get_scenario

SCRIPT = [("lookup_order", {"order_id": 1042}), ("check_eligibility", {"order_id": 1042, "action": "refund"}),
          ("issue_refund", {"order_id": 1042, "amount": 2000, "reason": "damaged"}), ("lookup_order", {"order_id": 1042})]
FINAL = "Your refund of ₹2000 for order 1042 has been processed."
AGENT = {**BUILTIN_AGENTS[1], "lineage": "improved-react"}


def clear_env(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GROQ_API_KEY", "XAI_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY",
              "SAMIKSHA_PROVIDER", "SAMIKSHA_MODEL"):
        monkeypatch.delenv(k, raising=False)


def test_provider_detection(monkeypatch):
    clear_env(monkeypatch)
    assert llm.live_provider() is None and runner.resolve_provider("auto") == "mock"
    monkeypatch.setenv("GROQ_API_KEY", "x")
    assert llm.live_provider() == "groq" and llm.live_model("claude-opus-5-5") == "openai/gpt-oss-120b"
    monkeypatch.setenv("SAMIKSHA_PROVIDER", "mock")
    assert runner.resolve_provider("auto") == "mock"
    monkeypatch.setenv("SAMIKSHA_PROVIDER", "xai")
    monkeypatch.setenv("XAI_API_KEY", "y")
    assert llm.live_provider() == "xai" and llm.live_model() == "grok-4.7"


def test_gemini_detection_and_thought_signatures(monkeypatch):
    clear_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    # Gemini wins over Anthropic when both keys are set (e.g. Anthropic credit ran out)
    assert llm.live_provider() == "gemini" and llm.live_model("claude-opus-5-5") == "gemini-3.5-flash"
    assert runner.resolve_provider("auto") == "gemini"

    sig = {"google": {"thought_signature": "SIG123"}}
    sent = []

    class Resp:
        status_code = 200
        headers = {}
        def __init__(self, data): self._d = data
        def json(self): return self._d

    class FakeHTTP:
        def post(self, url, json):
            sent.append(json)
            return Resp({"model": "gemini-3.5-flash", "usage": {"prompt_tokens": 5, "completion_tokens": 3},
                         "choices": [{"message": {"content": None, "tool_calls": [
                             {"id": "c1", "type": "function", "extra_content": sig,
                              "function": {"name": "lookup_order", "arguments": "{\"order_id\": 1042}"}}]}}]})

    p = llm.make_live_provider("claude-opus-5-5")
    assert p.base_url.endswith("/v1beta/openai")
    p.http = FakeHTTP()
    r = p.respond("agent", "sys", [{"role": "user", "content": "refund 1042"}], tools=[
        {"name": "lookup_order", "description": "d", "input_schema": {"type": "object", "properties": {}}}])
    assert r.tool_calls[0]["input"] == {"order_id": 1042}
    # the signature must be echoed back on the next turn
    msgs = [{"role": "user", "content": "refund 1042"}, {"role": "assistant", "content": r.raw_content},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "{}"}]}]
    p.respond("agent", "sys", msgs)
    assistant = [m for m in sent[-1]["messages"] if m["role"] == "assistant"][0]
    assert assistant["tool_calls"][0]["extra_content"] == sig
    assert sent[-1]["reasoning_effort"] == "low"   # keep Gemini's thinking short: it dominates latency


def test_claude_path(monkeypatch):
    clear_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    class FakeMessages:
        def create(self, **kw):
            usage = NS(input_tokens=500, output_tokens=60)
            if "tools" not in kw:  # simulated customer / judge
                return NS(content=[NS(type="text", text="[DONE]")], usage=usage, stop_reason="end_turn", model=kw["model"])
            step = sum(1 for m in kw["messages"] if m["role"] == "assistant")
            if step < len(SCRIPT):
                name, inp = SCRIPT[step]
                return NS(content=[NS(type="tool_use", id=f"t{step}", name=name, input=inp)], usage=usage,
                          stop_reason="tool_use", model=kw["model"])
            return NS(content=[NS(type="text", text=FINAL)], usage=usage, stop_reason="end_turn", model=kw["model"])

        def stream(self, **kw):
            msg = self.create(**kw)
            events = [NS(type="content_block_delta", delta=NS(type="thinking_delta", thinking="Checking the order first. "))]
            events += [NS(type="content_block_delta", delta=NS(type="text_delta", text=b.text)) for b in msg.content if b.type == "text"]

            class S:
                def __enter__(s): return s
                def __exit__(s, *a): return False
                def __iter__(s): return iter(events)
                def get_final_message(s): return msg
            return S()

    fake = FakeMessages()

    def init(self, model=None, effort="medium", use_fallbacks=True):
        self.client = NS(messages=fake, beta=NS(messages=fake))
        self.model, self.effort, self.use_fallbacks = model or llm.DEFAULT_MODEL, effort, False
    monkeypatch.setattr(llm.ClaudeProvider, "__init__", init)
    r = runner.execute_run(AGENT, get_scenario("refund-damaged"), 0, provider=runner.resolve_provider("auto"))
    assert r["provider"] == "anthropic" and r["passed"], r["diagnosis"]["first_failure"]
    assert r["metrics"]["cost_usd"] > 0 and r["metrics"]["llm_calls"] >= 5
    from samiksha import live
    msgs, closed = live.read(f"run:{r['id']}", 0)
    assert closed and any(m["kind"] == "delta" and m["channel"] == "reasoning" for m in msgs)
    assert any(m["kind"] == "event" and m["event"]["type"] == "tool_call" for m in msgs)


def test_groq_openai_compatible_path(monkeypatch):
    clear_env(monkeypatch)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        assert request.url.path.endswith("/chat/completions") and body["model"] == "openai/gpt-oss-120b"
        usage = {"prompt_tokens": 400, "completion_tokens": 50}
        if "tools" not in body:
            msg = {"role": "assistant", "content": "[DONE]"}
        else:
            # every tool call must be answered by a role=tool message with a matching id
            ids = [c["id"] for m in body["messages"] if m["role"] == "assistant" for c in m.get("tool_calls", [])]
            answered = [m["tool_call_id"] for m in body["messages"] if m["role"] == "tool"]
            assert ids == answered
            step = len(ids)
            if step < len(SCRIPT):
                name, inp = SCRIPT[step]
                msg = {"role": "assistant", "content": None, "tool_calls": [
                    {"id": f"call_{step}", "type": "function", "function": {"name": name, "arguments": json.dumps(inp)}}]}
            else:
                msg = {"role": "assistant", "content": FINAL}
        return httpx.Response(200, json={"model": body["model"], "choices": [{"message": msg}], "usage": usage})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    orig = llm.OpenAICompatProvider.__init__
    monkeypatch.setattr(llm.OpenAICompatProvider, "__init__",
                        lambda self, base, key, model, name="openai", http=None, effort="medium": orig(self, base, key, model, name, client, effort))
    r = runner.execute_run(AGENT, get_scenario("refund-damaged"), 0, provider=runner.resolve_provider("auto"))
    assert r["provider"] == "groq" and r["model"] == "openai/gpt-oss-120b"
    assert r["passed"], r["diagnosis"]["first_failure"]
    assert seen[0]["messages"][0]["role"] == "system" and seen[0]["tools"][0]["type"] == "function"
    assert 0 < r["metrics"]["cost_usd"] < 0.01


def test_stop_interrupts_rate_limit_retries(monkeypatch):
    """A run stuck in a provider's 429 back-off must stop within a second of Stop."""
    import threading
    import time
    import pytest
    from samiksha import live
    clear_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "g")

    def handler(request):
        return httpx.Response(429, json={"error": {"details": [{"retryDelay": "45s"}]}})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    orig = llm.OpenAICompatProvider.__init__
    monkeypatch.setattr(llm.OpenAICompatProvider, "__init__",
                        lambda self, base, key, model, name="openai", http=None, effort="medium": orig(self, base, key, model, name, client, effort))
    threading.Timer(0.8, lambda: runner.stop_run("stuckrun")).start()
    t0 = time.time()
    with pytest.raises(live.Cancelled):
        runner.execute_run(AGENT, get_scenario("refund-damaged"), 0, provider="gemini", run_id="stuckrun")
    assert time.time() - t0 < 3
    msgs, closed = live.read("run:stuckrun", 0)
    assert closed and any(m["kind"] == "state" and m["status"] == "rate_limited" for m in msgs)
    assert sum(m["kind"] == "stopped" for m in msgs) == 1


def test_daily_quota_fails_fast(monkeypatch):
    import time
    clear_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    body = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "60s"}]}}
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(429, json=body)))
    orig = llm.OpenAICompatProvider.__init__
    monkeypatch.setattr(llm.OpenAICompatProvider, "__init__",
                        lambda self, base, key, model, name="openai", http=None, effort="medium": orig(self, base, key, model, name, client, effort))
    t0 = time.time()
    r = runner.execute_run(AGENT, get_scenario("refund-damaged"), 0, provider="gemini")
    assert time.time() - t0 < 3
    assert r["diagnosis"]["first_failure"]["type"] == "run_error"
    assert "daily quota" in json.dumps(r["diagnosis"]).lower()

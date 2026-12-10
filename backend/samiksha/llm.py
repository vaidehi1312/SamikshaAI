"""Pluggable LLM providers.

`anthropic` - Claude via the Anthropic SDK (default model claude-opus-5-5).
`groq`      - Groq's OpenAI-compatible API (default model openai/gpt-oss-120b).
`xai`       - xAI Grok's OpenAI-compatible API (default model grok-4.7).
`gemini`    - Google Gemini's OpenAI-compatible API (default model gemini-3.5-flash, free tier).
`openai`    - any other OpenAI-compatible endpoint (SAMIKSHA_BASE_URL).
`mock`      - deterministic simulated model (see mock_brain.py) so the whole
              platform runs end-to-end without API keys, with reproducible,
              seeded failures for demos and diagnosis-accuracy measurement.

Choose with SAMIKSHA_PROVIDER, or let it auto-detect from whichever key is set
(GROQ_API_KEY, XAI_API_KEY, GEMINI_API_KEY, ANTHROPIC_API_KEY, OPENAI_API_KEY). Override the
model with SAMIKSHA_MODEL.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

DEFAULT_MODEL = "claude-opus-5-5"

OPENAI_COMPAT = {
    # provider: (key env var, base url, default model)
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    "xai": ("XAI_API_KEY", "https://api.x.ai/v1", "grok-4.7"),
    "gemini": ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash"),
    "openai": ("OPENAI_API_KEY", os.environ.get("SAMIKSHA_BASE_URL") or "https://api.openai.com/v1", "gpt-4o-mini"),
}

# USD per 1M tokens (input, output). Mock runs are priced as if they were Opus 5.5.
PRICES = {
    "openai/gpt-oss-120b": (0.33, 0.71),
    "openai/gpt-oss-20b": (0.17, 0.36),
    "grok-4.7": (2.0, 6.0),
    "gemini-3.5-flash": (1.50, 9.00),
    "gemini-3.5-flash-lite": (0.25, 1.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get(model, PRICES["claude-opus-5-5"])
    return (input_tokens * pin + output_tokens * pout) / 1_000_000


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[dict]                 # [{id, name, input}]
    raw_content: Any                       # what to append to the transcript as the assistant turn
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    model: str = ""
    simulated: bool = False
    notes: list[str] = field(default_factory=list)
    reasoning: str = ""


def block_get(block: Any, key: str, default: Any = None) -> Any:
    if isinstance(block, dict):
        return block.get(key, default)
    return getattr(block, key, default)


def live_provider() -> str | None:
    """Which real LLM provider is configured, or None for mock mode."""
    p = os.environ.get("SAMIKSHA_PROVIDER", "").strip().lower()
    if p == "claude":
        p = "anthropic"
    if p == "google":
        p = "gemini"
    if p == "mock":
        return None
    if p == "anthropic":
        return p if (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")) else None
    if p in OPENAI_COMPAT:
        return p if os.environ.get(OPENAI_COMPAT[p][0]) else None
    for name in ("groq", "xai", "gemini"):
        if os.environ.get(OPENAI_COMPAT[name][0]):
            return name
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "anthropic"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return None


def has_api_key() -> bool:
    return live_provider() is not None


def live_model(agent_model: str | None = None) -> str:
    """Model for the live provider. Agents are configured with Claude model names; other
    providers use their own default unless SAMIKSHA_MODEL overrides it."""
    if os.environ.get("SAMIKSHA_MODEL"):
        return os.environ["SAMIKSHA_MODEL"]
    p = live_provider()
    if p in OPENAI_COMPAT:
        if agent_model and not agent_model.startswith("claude"):
            return agent_model
        return OPENAI_COMPAT[p][2]
    return agent_model or DEFAULT_MODEL


def make_live_provider(agent_model: str | None = None, effort: str = "medium"):
    p = live_provider()
    if p is None:
        raise RuntimeError("No LLM API key configured")
    if p == "anthropic":
        return ClaudeProvider(live_model(agent_model), effort)
    key_env, base, _ = OPENAI_COMPAT[p]
    return OpenAICompatProvider(base, os.environ[key_env], live_model(agent_model), p, effort=effort)


class ClaudeProvider:
    simulated = False

    def __init__(self, model: str | None = None, effort: str = "medium", use_fallbacks: bool = True):
        import anthropic  # lazy: mock mode needs no SDK credentials
        self.client = anthropic.Anthropic()
        self.model = model or DEFAULT_MODEL
        self.effort = effort
        self.use_fallbacks = use_fallbacks

    def respond(self, role: str, system: str, messages: list[dict], tools: list[dict] | None = None,
                on_delta: Any = None, **_: Any) -> LLMResponse:
        kwargs: dict[str, Any] = dict(model=self.model, max_tokens=8000, system=system, messages=messages,
                                      output_config={"effort": self.effort},
                                      thinking={"type": "adaptive", "display": "summarized"})
        if tools:
            kwargs["tools"] = tools
        t0 = time.time()
        resp = self._call(kwargs, on_delta)
        latency = (time.time() - t0) * 1000
        text_parts, calls, thoughts = [], [], []
        for b in resp.content:
            if b.type == "thinking" and getattr(b, "thinking", ""):
                thoughts.append(b.thinking)
            elif b.type == "text":
                text_parts.append(b.text)
            elif b.type == "tool_use":
                calls.append({"id": b.id, "name": b.name, "input": dict(b.input)})
        notes = []
        if resp.stop_reason == "refusal":
            notes.append("model_refusal")
            if not text_parts:
                text_parts.append("I'm sorry, I can't help with that request.")
        return LLMResponse(text="\n".join(text_parts).strip(), tool_calls=calls, raw_content=resp.content,
                           input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                           latency_ms=latency, model=resp.model, notes=notes, reasoning="\n".join(thoughts).strip())

    def _stream(self, create_stream, kwargs: dict, on_delta: Any):
        """Stream thinking summaries and text to the dashboard as they are generated."""
        with create_stream(**kwargs) as stream:
            for event in stream:
                if event.type == "content_block_delta":
                    d = event.delta
                    if d.type == "thinking_delta" and d.thinking:
                        on_delta("reasoning", d.thinking)
                    elif d.type == "text_delta" and d.text:
                        on_delta("text", d.text)
            return stream.get_final_message()

    def _call(self, kwargs: dict, on_delta: Any):
        if self.use_fallbacks:
            try:
                fk = dict(kwargs, betas=["server-side-fallback-2026-07-01"], extra_body={"fallbacks": "default"})
                if on_delta:
                    return self._stream(self.client.beta.messages.stream, fk, on_delta)
                return self.client.beta.messages.create(**fk)
            except Exception as e:  # noqa: BLE001 - fall back to a plain request if the beta is unavailable
                if getattr(e, "status_code", None) != 400:
                    raise
                self.use_fallbacks = False
        if on_delta:
            return self._stream(self.client.messages.stream, kwargs, on_delta)
        return self.client.messages.create(**kwargs)

    def complete_json(self, system: str, prompt: str) -> dict:
        """Single-call JSON helper used by the simulated user and the LLM judge."""
        r = self.respond("json", system, [{"role": "user", "content": prompt}])
        txt = r.text.strip()
        start, end = txt.find("{"), txt.rfind("}")
        try:
            return json.loads(txt[start:end + 1])
        except Exception:  # noqa: BLE001
            return {"text": txt}


def to_openai_messages(system: str, messages: list[dict]) -> list[dict]:
    """Translate the Anthropic-format transcript the agents keep into OpenAI chat format."""
    out: list[dict] = [{"role": "system", "content": system}] if system else []
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            out.append({"role": m["role"], "content": c})
            continue
        if m["role"] == "assistant":
            text = "".join(block_get(b, "text", "") for b in c if block_get(b, "type") == "text")
            calls = [{"id": block_get(b, "id"), "type": "function",
                      "function": {"name": block_get(b, "name"), "arguments": json.dumps(block_get(b, "input") or {})},
                      # Gemini 3 returns a thought signature per tool call that must be sent back unchanged
                      **({"extra_content": block_get(b, "extra_content")} if block_get(b, "extra_content") else {})}
                     for b in c if block_get(b, "type") == "tool_use"]
            msg: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
        else:
            for b in c:
                t = block_get(b, "type")
                if t == "tool_result":
                    out.append({"role": "tool", "tool_call_id": block_get(b, "tool_use_id"),
                                "content": str(block_get(b, "content"))})
                elif t == "text":
                    out.append({"role": "user", "content": block_get(b, "text")})
    return out


class OpenAICompatProvider:
    """Groq / xAI Grok / any OpenAI-compatible chat-completions endpoint, with tool calling."""
    simulated = False

    def __init__(self, base_url: str, api_key: str, model: str, name: str = "openai", http: Any = None,
                 effort: str = "medium"):
        import httpx
        # Gemini 3 always "thinks" before answering, which is the main source of latency. Default to the
        # lowest level; SAMIKSHA_REASONING_EFFORT=medium|high trades speed for more careful agents.
        self.effort = os.environ.get("SAMIKSHA_REASONING_EFFORT") or ("low" if name == "gemini" else effort)
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.name = name
        self.http = http or httpx.Client(timeout=120, headers={"Authorization": f"Bearer {api_key}"})

    def respond(self, role: str, system: str, messages: list[dict], tools: list[dict] | None = None,
                on_delta: Any = None, **_: Any) -> LLMResponse:
        body: dict[str, Any] = {"model": self.model, "messages": to_openai_messages(system, messages),
                                "max_tokens": 4000}
        if self.name == "gemini":
            body["reasoning_effort"] = self.effort
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                               "parameters": self._schema(t["input_schema"])}} for t in tools]
            body["tool_choice"] = "auto"
        t0 = time.time()
        from . import live
        for attempt in range(6):
            live.checkpoint()
            r = self.http.post(f"{self.base_url}/chat/completions", json=body)
            if r.status_code == 429 and "PerDay" in r.text:
                # Daily free quota is gone: retrying can't help until it resets.
                raise RuntimeError(f"{self.name} daily quota exhausted (429 RESOURCE_EXHAUSTED, per-day limit). "
                                   f"Model {self.model}. {r.text[:200]}")
            if (r.status_code == 429 or r.status_code >= 500) and attempt < 5:   # free tiers rate-limit often
                try:
                    wait = float(r.headers.get("retry-after") or 0)
                except ValueError:
                    wait = 0
                m = re.search(r'retryDelay"?\s*:\s*"?(\d+(?:\.\d+)?)s', r.text)   # Gemini puts it in the body
                if m:
                    wait = max(wait, float(m.group(1)))
                live.wait(min(max(wait, 3 * (attempt + 1)), 60),
                          "Rate-limited by the provider" if r.status_code == 429 else f"Provider error {r.status_code}")
                continue
            break
        if r.status_code >= 400:
            raise RuntimeError(f"{self.name} API error {r.status_code}: {r.text[:300]}")
        data = r.json()
        msg = data["choices"][0]["message"]
        text = msg.get("content") or ""
        reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
        if on_delta and reasoning:
            on_delta("reasoning", reasoning)
        if on_delta and text:
            on_delta("text", text)
        calls, content = [], []
        if text:
            content.append({"type": "text", "text": text})
        for i, tc in enumerate(msg.get("tool_calls") or []):
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_raw": tc["function"].get("arguments")}
            cid = tc.get("id") or f"call_{i}"
            calls.append({"id": cid, "name": tc["function"]["name"], "input": args})
            block = {"type": "tool_use", "id": cid, "name": tc["function"]["name"], "input": args}
            if tc.get("extra_content"):
                block["extra_content"] = tc["extra_content"]
            content.append(block)
        u = data.get("usage") or {}
        return LLMResponse(text=text.strip(), tool_calls=calls, raw_content=content,
                           input_tokens=u.get("prompt_tokens", 0), output_tokens=u.get("completion_tokens", 0),
                           latency_ms=(time.time() - t0) * 1000, model=data.get("model", self.model),
                           reasoning=reasoning.strip())

    def _schema(self, schema: Any) -> Any:
        """Gemini's schema subset can reject some JSON Schema keywords; drop the ones we don't need."""
        if self.name != "gemini":
            return schema
        if isinstance(schema, dict):
            return {k: self._schema(v) for k, v in schema.items() if k not in ("additionalProperties", "$schema")}
        if isinstance(schema, list):
            return [self._schema(v) for v in schema]
        return schema

    def complete_json(self, system: str, prompt: str) -> dict:
        r = self.respond("json", system, [{"role": "user", "content": prompt}])
        txt = r.text.strip()
        start, end = txt.find("{"), txt.rfind("}")
        try:
            return json.loads(txt[start:end + 1])
        except Exception:  # noqa: BLE001
            return {"text": txt}


def estimate_tokens(obj: Any) -> int:
    try:
        s = json.dumps(obj, default=str)
    except Exception:  # noqa: BLE001
        s = str(obj)
    return max(1, len(s) // 4)

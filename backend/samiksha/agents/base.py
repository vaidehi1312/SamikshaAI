"""Agent adapter contract.

    class AgentAdapter:
        def run(self, ctx: RunContext) -> str   # final response to the customer

The agent receives the customer (ctx.user), Samiksha's wrapped tools
(ctx.call_tool), and an optional `emit` for internal events (plans,
handoffs). How it orchestrates internally is up to it. Black-box agents only
use ctx.call_tool / ctx.user; instrumented agents also emit spans, which raises
diagnostic depth (which component made the bad call).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from ..events import Tracer
from ..llm import LLMResponse, cost_usd
from ..proxy import ToolProxy
from ..live import LiveRun, NullLive
from ..user_sim import SimUser

MAX_STEPS = 12


@dataclass
class RunContext:
    tracer: Tracer
    proxy: ToolProxy
    user: SimUser
    make_brain: Callable[[], Any]
    config: dict
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                                                 "llm_latency_ms": 0.0, "llm_calls": 0})
    simulated: bool = True
    live: LiveRun = field(default_factory=NullLive)

    def emit(self, type_: str, name: str, agent: str | None = None, **attrs: Any):
        return self.tracer.emit(type_, name, agent=agent, **attrs)

    def user_says(self, text: str) -> None:
        self.tracer.emit("user_message", "customer", agent="customer", text=text)

    def agent_says(self, agent: str, text: str) -> None:
        self.tracer.emit("agent_message", agent, agent=agent, text=text)


class AgentAdapter:
    orchestration = "custom"

    def __init__(self, config: dict):
        self.config = config

    def system_prompt(self) -> str:
        rules = self.config.get("rules") or []
        p = self.config.get("system_prompt", "")
        if rules:
            p += "\n\nAdditional rules:\n" + "\n".join(f"- {r}" for r in rules)
        return p

    def run(self, ctx: RunContext) -> str:  # pragma: no cover - interface
        raise NotImplementedError


def llm_step(ctx: RunContext, brain: Any, role: str, agent: str, system: str, msgs: list[dict],
             tools: list[dict] | None, **extra: Any) -> LLMResponse:
    with ctx.tracer.span("llm_call", role, agent=agent) as ev:
        ctx.live.state(agent, "thinking", role)
        resp: LLMResponse = brain.respond(role, system, msgs, tools,
                                          on_delta=lambda ch, t: ctx.live.delta(agent, ch, t), **extra)
        if resp.simulated:
            ctx.live.pace_think(agent, resp.reasoning)
        priced_as = ctx.config.get("model", "claude-opus-5-5") if resp.simulated else resp.model
        cost = cost_usd(priced_as, resp.input_tokens, resp.output_tokens)
        ev.attributes.update(model=resp.model, input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                             cost_usd=round(cost, 6), latency_ms=round(resp.latency_ms, 1), text=resp.text,
                             tool_calls=[{"name": c["name"], "input": c["input"]} for c in resp.tool_calls],
                             reasoning=resp.reasoning,
                             simulated=resp.simulated, notes=resp.notes)
    u = ctx.usage
    u["input_tokens"] += resp.input_tokens
    u["output_tokens"] += resp.output_tokens
    u["cost_usd"] += cost
    u["llm_latency_ms"] += resp.latency_ms
    u["llm_calls"] += 1
    return resp


def react_loop(ctx: RunContext, brain: Any, role: str, agent: str, system: str, msgs: list[dict],
               tools: list[dict], intercept: dict[str, Callable[[dict], dict]] | None = None,
               **extra: Any) -> tuple[str, dict | None]:
    """Generic tool-use loop. Returns (final text, intercepted call or None)."""
    for _ in range(MAX_STEPS):
        resp = llm_step(ctx, brain, role, agent, system, msgs, tools, **extra)
        msgs.append({"role": "assistant", "content": resp.raw_content})
        if not resp.tool_calls:
            return resp.text, None
        results = []
        stop_with: dict | None = None
        for c in resp.tool_calls:
            if intercept and c["name"] in intercept:
                out, is_err = intercept[c["name"]](c["input"]), False
                stop_with = {"name": c["name"], "input": c["input"]}
            else:
                out, is_err = ctx.proxy.call(c["name"], c["input"], agent=agent)
            results.append({"type": "tool_result", "tool_use_id": c["id"], "content": json.dumps(out, default=str),
                            "is_error": is_err})
        msgs.append({"role": "user", "content": results})
        if stop_with:
            return resp.text, stop_with
    ctx.emit("fault", "step_budget_exhausted", agent=agent, detail=f"{agent} exceeded {MAX_STEPS} steps")
    return "", None

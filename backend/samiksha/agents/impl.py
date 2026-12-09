"""Three agents with genuinely different orchestrations, all behind the same
adapter contract. Samiksha tests them identically, which is the point."""
from __future__ import annotations

import json

from ..intents import SPECIALISTS
from ..tools import TOOL_SCHEMAS
from .base import AgentAdapter, RunContext, llm_step, react_loop


def converse(ctx: RunContext, first_text_fn, agent: str) -> str:
    """Drive a multi-turn conversation: agent replies, simulated customer may answer back."""
    text = first_text_fn(None)
    while True:
        ctx.agent_says(agent() if callable(agent) else agent, text)
        reply = ctx.user.reply(text)
        if reply is None:
            return text
        ctx.user_says(reply)
        text = first_text_fn(reply)


class ReActAgent(AgentAdapter):
    """Single LLM tool-calling loop (ReAct-style)."""
    orchestration = "react"

    def run(self, ctx: RunContext) -> str:
        brain, name, system = ctx.make_brain(), self.config["name"], self.system_prompt()
        msgs: list[dict] = []
        opening = ctx.user.opening()
        ctx.user_says(opening)
        msgs.append({"role": "user", "content": opening})

        def step(reply):
            if reply is not None:
                msgs.append({"role": "user", "content": reply})
            with ctx.tracer.span("agent_span", name, agent=name, orchestration=self.orchestration):
                text, _ = react_loop(ctx, brain, "react", name, system, msgs, TOOL_SCHEMAS, component=name)
            return text
        return converse(ctx, step, name)


PLANNER_SYSTEM = (
    "You are the PLANNER of a customer-support system. Read the customer's message (it may contain several "
    "requests) and output ONLY a JSON object {\"intents\": [...], \"steps\": [...]} where steps are tool names, "
    "in order, chosen from: " + ", ".join(t["name"] for t in TOOL_SCHEMAS) + ", verify_with_lookup, "
    "respond_to_customer. Cover every request. Include the policy checks (check_eligibility, validate_coupon, "
    "lookup_customer) that must precede actions. Do not call tools."
)


class PlannerExecutorAgent(AgentAdapter):
    """Planner writes an explicit plan; an executor carries it out with tools."""
    orchestration = "planner_executor"

    def run(self, ctx: RunContext) -> str:
        brain, base = ctx.make_brain(), self.config["name"]
        planner, executor = f"{base}.planner", f"{base}.executor"
        opening = ctx.user.opening()
        ctx.user_says(opening)
        with ctx.tracer.span("agent_span", planner, agent=planner, orchestration=self.orchestration):
            pr = llm_step(ctx, brain, "planner", planner, PLANNER_SYSTEM + "\n" + "\n".join(self.config.get("rules", [])),
                          [{"role": "user", "content": opening}], None)
            try:
                txt = pr.text
                plan = json.loads(txt[txt.find("{"): txt.rfind("}") + 1])
            except Exception:  # noqa: BLE001
                plan = {"intent": "unknown", "steps": ["lookup_order", "check_eligibility", "respond_to_customer"]}
            ctx.emit("plan", "plan", agent=planner, plan=plan)
        steps = plan.get("steps", [])
        system = self.system_prompt() + f"\n\nFollow this plan exactly, in order: {json.dumps(steps)}"
        msgs: list[dict] = [{"role": "user", "content": opening}]

        def step(reply):
            if reply is not None:
                msgs.append({"role": "user", "content": reply})
            with ctx.tracer.span("agent_span", executor, agent=executor, orchestration=self.orchestration):
                text, _ = react_loop(ctx, brain, "executor", executor, system, msgs, TOOL_SCHEMAS,
                                     plan=steps, component=executor)
            return text
        return converse(ctx, step, executor)


HANDOFF_TOOL = {
    "name": "handoff_to_specialist",
    "description": "Transfer the conversation to a specialist agent with a summary of everything the customer still "
                   "needs (all requests, order IDs, emails and details). Specialists: "
                   + "; ".join(f"{k}: {v}" for k, v in SPECIALISTS.items()),
    "input_schema": {"type": "object", "properties": {
        "specialist": {"type": "string", "enum": list(SPECIALISTS)},
        "order_id": {"type": "integer"},
        "summary": {"type": "string"}},
        "required": ["specialist", "summary"], "additionalProperties": False},
}

TRIAGE_SYSTEM = (
    "You are the TRIAGE agent for an online store's support. Work out every request in the customer's message and "
    "which order each concerns, asking a short question if a needed order ID is missing. Then call "
    "handoff_to_specialist for the specialist that owns the FIRST request, with a summary that lists ALL requests "
    "with their order IDs, emails and details. You cannot act on orders or accounts yourself."
)

SPECIALIST_SUFFIX = (
    "\n\nYou are the {name}. You own: {scope}. Handle the requests in your area. If the summary lists requests "
    "owned by another specialist, finish yours first, then call handoff_to_specialist for the next one with a summary "
    "of what is still open, so nothing the customer asked for is dropped."
)
MAX_HANDOFFS = 5


class TriageHandoffAgent(AgentAdapter):
    """Multi-agent: a triage agent routes to one of five specialists; specialists hand off to each other for
    multi-intent requests, and any of them can escalate to a human (transfer_to_human)."""
    orchestration = "triage_handoff"

    def run(self, ctx: RunContext) -> str:
        brain, base = ctx.make_brain(), self.config["name"]
        triage = f"{base}.triage"
        opening = ctx.user.opening()
        ctx.user_says(opening)
        tmsgs: list[dict] = [{"role": "user", "content": opening}]
        state = {"agent": triage, "msgs": tmsgs, "handoffs": 0, "specialist": None}

        def do_handoff(inp: dict) -> dict:
            return {"status": "transferred", "to": inp.get("specialist")}

        def switch(from_agent: str, hc: dict, lead_text: str) -> None:
            if lead_text:
                ctx.agent_says(from_agent, lead_text)
            handoff, applied = ctx.proxy.apply_value_rewrites(dict(hc["input"]))
            name = handoff.get("specialist") if handoff.get("specialist") in SPECIALISTS else "care_specialist"
            spec = f"{base}.{name}"
            extra = {"original_args": hc["input"], "interventions": applied} if applied else {}
            ctx.emit("handoff", "handoff", agent=from_agent, from_agent=from_agent, to_agent=spec,
                     specialist=name, payload=handoff, **extra)
            state["handoffs"] += 1
            state["agent"], state["specialist"] = spec, name
            state["msgs"] = [{"role": "user", "content": f"[Handoff from {from_agent.rsplit('.', 1)[-1]}] "
                                                         f"{handoff.get('summary', '')}"
                                                         + (f" (order {handoff['order_id']})" if handoff.get("order_id") else "")}]

        def step(reply):
            if reply is not None:
                state["msgs"].append({"role": "user", "content": reply})
            if state["specialist"] is None:
                with ctx.tracer.span("agent_span", triage, agent=triage, orchestration=self.orchestration):
                    text, hc = react_loop(ctx, brain, "triage", triage, TRIAGE_SYSTEM, tmsgs, [HANDOFF_TOOL],
                                          intercept={"handoff_to_specialist": do_handoff}, component=triage)
                if hc is None:
                    return text
                switch(triage, hc, "")
            while True:
                spec, name = state["agent"], state["specialist"]
                system = self.system_prompt() + SPECIALIST_SUFFIX.format(name=name, scope=SPECIALISTS[name])
                tools = TOOL_SCHEMAS + ([HANDOFF_TOOL] if state["handoffs"] < MAX_HANDOFFS else [])
                with ctx.tracer.span("agent_span", spec, agent=spec, orchestration=self.orchestration):
                    text, hc = react_loop(ctx, brain, "specialist", spec, system, state["msgs"], tools,
                                          intercept={"handoff_to_specialist": do_handoff}, component=spec)
                if hc is None:
                    return text
                switch(spec, hc, text)

        return converse(ctx, step, lambda: state["agent"])


from .external import ExternalHTTPAgent  # noqa: E402

ORCHESTRATIONS = {
    "react": ReActAgent,
    "http": ExternalHTTPAgent,
    "planner_executor": PlannerExecutorAgent,
    "triage_handoff": TriageHandoffAgent,
}

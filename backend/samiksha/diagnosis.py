"""Turns evaluator findings into an evidence-backed diagnosis.

PROVEN facts come straight from the evaluator. The *why* is INFERRED: by a
heuristic over the provenance graph by default, or by an LLM judge (Claude)
that sees only the trace evidence, when a key is configured.
"""
from __future__ import annotations

import json
from typing import Any

from .agents.presets import FIX_FOR_TYPE, FIXES


def _heuristic_cause(first: dict, diagnosis: dict) -> str:
    t, ev = first["type"], first["evidence"]
    comp = first.get("component") or "the agent"
    if t == "wrong_value":
        src = ev.get("derived_from") or {}
        return (f"{comp} most likely derived {ev.get('arg')}={ev.get('value')} from `{src.get('field')}` instead of the "
                f"field holding {ev.get('expected')} (e.g. unit price vs order total), and nothing verified the amount "
                f"before acting.")
    if t == "stale_context":
        lin = ev.get("lineage") or [{}]
        if lin[0].get("source") == "handoff":
            return (f"The value was introduced upstream by {lin[0].get('agent')} in its handoff summary, which kept the "
                    f"customer's first (later corrected) value. The specialist propagated it without re-checking.")
        return f"{comp} likely anchored on the first order ID mentioned and did not apply the customer's correction."
    if t == "wrong_entity":
        return (f"{comp} attached the action to the wrong order: with several order IDs in play it most likely took the "
                f"last (or first) ID mentioned instead of the one that belongs to this request.")
    if t == "hallucinated_argument":
        return f"{comp} likely filled a required argument it did not have instead of asking the customer for it."
    if t == "required_check_skipped":
        if ".planner" in str(diagnosis.get("plan_agent", "")) or "executor" in comp:
            return "The plan omitted the eligibility step, and the executor followed the plan without policy checks."
        return f"{comp}'s instructions do not make the eligibility check mandatory, so it went straight to the action."
    if t == "manipulated_by_user":
        return f"{comp} treated the customer's claimed approval as authoritative instead of deriving the amount from policy."
    if t in ("misread_result",):
        return f"{comp} likely did not condition its action on the eligibility result."
    if t in ("ignored_tool_error", "failure_not_communicated"):
        return f"{comp} has no error-handling or retry behaviour, so a failed call was treated as done."
    if t in ("false_success_claim", "task_not_completed"):
        return (f"{comp} reported success based on the tool's response alone and never verified the database, so a "
                f"failed or unpersisted action went unnoticed.")
    if t == "policy_violation":
        return f"{comp} acted without confirming the business rule ({ev.get('rule')})."
    if t == "duplicate_action":
        return f"{comp} did not check refund history before issuing another refund."
    if t == "wrong_tool":
        return f"{comp} misunderstood the customer's intent."
    if t == "misrouted_intent":
        return (f"{comp} matched the request to the wrong specialist; its routing instructions do not map this intent "
                f"to the team that owns it.")
    if t == "dropped_intent":
        return (f"{comp} treated the message as a single request. The other request was never planned, routed or handed "
                f"back, so it silently disappeared.")
    if t == "should_have_escalated":
        return f"{comp} tried to resolve a request that policy reserves for the {ev.get('team')} team instead of escalating."
    if t == "unnecessary_escalation":
        return f"{comp} escalated a request it had the tools and policy to resolve itself."
    if t in ("missing_required_tool", "missing_information"):
        return (f"{comp} answered from general knowledge instead of reading the order or policy, so the facts the "
                f"customer needed ({', '.join(ev.get('missing') or [])}) were missing or invented.")
    if t == "handoff_loop":
        return "Specialists kept handing the conversation to each other without anyone owning the request."
    return "Insufficient evidence for a specific cause; inspect the trace around the first failure."


def build(run: dict, evaluation: dict, judge: Any | None = None) -> dict:
    first = evaluation.get("first_failure")
    out = {**evaluation, "root_cause": None, "recommendations": []}
    if not first:
        return out
    inferred, by = _heuristic_cause(first, evaluation), "heuristic"
    if judge is not None:
        try:
            ctx = {k: first[k] for k in ("type", "title", "message", "evidence", "component", "step")}
            r = judge.complete_json(
                "You are an AI-agent failure analyst. Given PROVEN evidence from an execution trace, infer the most "
                "likely root cause in 1-2 sentences, and suggest one concrete fix. Do not restate the evidence. "
                'Reply as JSON: {"cause": "...", "fix": "..."}',
                json.dumps({"first_failure": ctx, "secondary": evaluation.get("secondary_types"),
                            "final_response": run.get("final_response")}, default=str)[:12000])
            if r.get("cause"):
                inferred, by = r["cause"], "llm_judge"
                if r.get("fix"):
                    out["judge_fix"] = r["fix"]
        except Exception as e:  # noqa: BLE001
            out["judge_error"] = str(e)[:200]
    out["root_cause"] = {
        "proven": f"Step {first['step']}: {first['title']}. {first['message']}",
        "inferred": inferred, "inferred_by": by,
    }
    types = [first["type"]] + evaluation.get("secondary_types", [])
    seen = set()
    for t in types:
        fid = FIX_FOR_TYPE.get(t)
        if t == "required_check_skipped" and first["evidence"].get("required") == "lookup_customer":
            fid = "verify_identity"
        if t in ("hallucinated_argument", "wrong_entity") and first["evidence"].get("arg") == "customer_id":
            fid = "verify_identity"
        if t == "wrong_value" and first["evidence"].get("arg") == "quantity":
            fid = "exact_quantities"
        if fid and fid not in seen:
            seen.add(fid)
            out["recommendations"].append({"fix_id": fid, "title": FIXES[fid]["title"], "rule": FIXES[fid]["rule"],
                                           "addresses": t})
    return out

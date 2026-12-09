"""Tool proxy: the interception point that makes testing orchestration-agnostic.

Every agent receives tools only through this proxy, so for ANY architecture we
record call, arguments, result, latency and the exact DB diff. The proxy can
also inject faults (errors, timeouts, silent failures) and apply
counterfactual interventions (rewrite arguments, enforce guards).
"""
from __future__ import annotations

import time
from typing import Any

from .events import Tracer
from .live import NullLive
from .store import Environment, diff_snapshots
from .tools import MUTATING_TOOLS, REQUIRED_CHECKS, TOOL_FUNCS, ToolError, check_key, required_key


class ToolProxy:
    def __init__(self, env: Environment, tracer: Tracer, faults: list[dict] | None = None,
                 interventions: list[dict] | None = None):
        self.env = env
        self.tracer = tracer
        self.faults = faults or []
        self.interventions = interventions or []
        self.call_counts: dict[str, int] = {}
        self.total_calls = 0
        self.eligible_seen: dict[tuple, bool] = {}
        self.live = NullLive()

    def _fault_for(self, name: str, n: int) -> dict | None:
        for f in self.faults:
            if f["tool"] == name and f.get("on_call", 1) == n:
                return f
        return None

    def apply_value_rewrites(self, args: dict) -> tuple[dict, list[dict]]:
        """Counterfactual value correction, also used for agent-to-agent handoff payloads."""
        applied = []
        for iv in self.interventions:
            if iv["type"] == "rewrite_value" and iv["arg"] in args:
                try:
                    if float(args[iv["arg"]]) == float(iv["from"]):
                        args = {**args, iv["arg"]: iv["to"]}
                        if isinstance(args.get("summary"), str):
                            args["summary"] = args["summary"].replace(str(iv["from"]), str(iv["to"]))
                        applied.append(iv)
                except (TypeError, ValueError):
                    pass
        return args, applied

    def call(self, name: str, args: dict, agent: str | None = None) -> tuple[Any, bool]:
        self.total_calls += 1
        n = self.call_counts[name] = self.call_counts.get(name, 0) + 1
        original_args = dict(args)

        # --- counterfactual interventions (applied before execution) ---
        applied: list[dict] = []
        for iv in self.interventions:
            if iv["type"] == "rewrite_args" and iv["tool"] == name and iv.get("call_index", 1) == n:
                args = {**args, **iv["args"]}
                applied.append(iv)
        args, vapplied = self.apply_value_rewrites(args)
        applied += vapplied
        guard = next((iv for iv in self.interventions if iv["type"] == "guard_eligibility"), None)
        key = required_key(name, args) if guard else None
        if guard and key:
            check, action, kv = key
            if key not in self.eligible_seen and check == "check_eligibility":
                self.tracer.emit("intervention", "auto_check_eligibility", agent="samiksha",
                                 detail=f"Guard inserted check_eligibility({kv}, {action})")
                self.call("check_eligibility", {"order_id": int(kv), "action": action}, agent="samiksha")
            elif key not in self.eligible_seen and check == "validate_coupon":
                self.tracer.emit("intervention", "auto_validate_coupon", agent="samiksha",
                                 detail=f"Guard inserted validate_coupon({kv})")
                self.call("validate_coupon", {"code": kv, "order_id": args.get("order_id")}, agent="samiksha")
            elif key not in self.eligible_seen and check == "lookup_order":
                self.call("lookup_order", {"order_id": int(kv)}, agent="samiksha")
            if not self.eligible_seen.get(key, False):
                applied.append(guard)
                with self.tracer.span("tool_call", name, agent=agent, args=args, original_args=original_args,
                                      call_index=n, interventions=applied) as ev:
                    ev.status = "error"
                    ev.attributes["result"] = {"error": "Blocked by guard: required policy check failed"}
                    ev.attributes["blocked_by_guard"] = True
                    ev.state_diff = []
                return {"error": "Blocked: not allowed under policy (required check missing or failed)"}, True

        if applied:
            self.tracer.emit("intervention", "rewrite_args", agent="samiksha",
                             detail=f"{name} args {original_args} -> {args}")

        fault = self._fault_for(name, n)
        self.live.state(agent, "calling_tool", name)
        self.live.pace_tool(slow=bool(fault and fault["mode"] == "timeout"))
        before = self.env.snapshot()
        with self.tracer.span("tool_call", name, agent=agent, args=args, call_index=n,
                              mutating=name in MUTATING_TOOLS) as ev:
            if applied:
                ev.attributes["original_args"] = original_args
                ev.attributes["interventions"] = applied
            t0 = time.time()
            is_error = False
            try:
                if fault and fault["mode"] in ("error", "timeout") and \
                        any(iv["type"] == "auto_retry" for iv in self.interventions):
                    ev.attributes["fault"] = fault
                    ev.attributes["intervention_note"] = "transient error auto-retried by Samiksha"
                    self.tracer.emit("intervention", "auto_retry", agent="samiksha",
                                     detail=f"{name} hit an injected {fault['mode']}; Samiksha retried it once")
                    fault = None
                if fault:
                    ev.attributes["fault"] = fault
                    if fault["mode"] == "error":
                        raise ToolError("Upstream service error (HTTP 503). Please retry.")
                    if fault["mode"] == "timeout":
                        ev.attributes["simulated_latency_ms"] = 30000
                        raise ToolError("Request timed out after 30s")
                if fault and fault["mode"] == "silent_fail" and name in MUTATING_TOOLS and \
                        any(iv["type"] == "verify_and_retry" for iv in self.interventions):
                    ev.attributes["intervention_note"] = "silent failure detected by verify_and_retry; re-executed"
                    self.tracer.emit("intervention", "verify_and_retry", agent="samiksha",
                                     detail=f"{name} reported success without persisting; Samiksha re-executed it")
                    result = TOOL_FUNCS[name](self.env, **args)
                elif fault and fault["mode"] == "silent_fail" and name in MUTATING_TOOLS:
                    # Reports success, but nothing is persisted.
                    if name == "issue_refund":
                        result = {"order_id": int(args["order_id"]), "refunded": float(args["amount"]),
                                  "status": "success", "order_status": "refunded"}
                    elif name == "cancel_order":
                        result = {"order_id": int(args["order_id"]), "status": "success", "order_status": "cancelled"}
                    else:
                        result = {**{k: v for k, v in args.items() if k != "reason"}, "status": "success"}
                else:
                    func = TOOL_FUNCS.get(name)
                    if func is None:
                        raise ToolError(f"Unknown tool '{name}'")
                    result = func(self.env, **args)
                ck = check_key(name, result, args)
                if ck:
                    self.eligible_seen[ck[0]] = ck[1]
                if any(iv["type"] == "verify_after" for iv in self.interventions) and name in MUTATING_TOOLS:
                    result = {**result, "verified_db_state": _verify(self.env, name, args)}
            except (ToolError, TypeError, ValueError, KeyError) as e:
                result = {"error": str(e)}
                is_error = True
            ev.attributes["result"] = result
            ev.attributes["latency_ms"] = round((time.time() - t0) * 1000, 2)
            ev.status = "error" if is_error else "ok"
            ev.state_diff = diff_snapshots(before, self.env.snapshot())
        return result, is_error


def _verify(env: Environment, name: str, args: dict) -> dict:
    if "order_id" in args and args.get("order_id") not in (None, ""):
        o = env.get_order(int(args["order_id"])) or {}
        return {"order_status": o.get("status"), "refunded_amount": o.get("refunded_amount"),
                "shipping_address": o.get("shipping_address"), "payment_status": o.get("payment_status"),
                "quantity": o.get("quantity"), "total": o.get("total")}
    if "customer_id" in args:
        return env.get_customer(int(args["customer_id"])) or {}
    return {}

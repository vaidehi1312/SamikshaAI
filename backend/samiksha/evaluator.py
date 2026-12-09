"""Step validation and failure diagnosis.

The trace is replayed event by event against a *shadow state*: the DB plus
everything the agent has legitimately seen so far (customer messages, tool
results, handoff payloads). Every tool call is checked for:

  1. Preconditions  - is this action legal right now? (required checks, policy)
  2. Grounding      - where did each argument value come from? (provenance)
  3. Postconditions - did the DB change the way the tool claimed?

Then outcome-level checks run on the final DB and the final response. The
first agent-attributable failure is the root; later ones are consequences.
Everything here is deterministic and labelled PROVEN. Only the "why" behind
the first failure is INFERRED (heuristic or LLM judge, see diagnosis.py).
"""
from __future__ import annotations

import copy
import re
from typing import Any

from .intents import SPECIALISTS
from .tools import MUTATING_TOOLS, REQUIRED_CHECKS, check_key, required_key

NUM_RE = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)")
SUCCESS_RE = re.compile(r"\b(processed|successfully|has been (?:refunded|cancell?ed|issued)|is (?:now )?cancell?ed|"
                        r"done!|refund of ₹?[\d,]+ (?:has been|was) issued)\b", re.I)
# "sorry" alone is not a failure: "so sorry to hear it arrived cracked, I've processed your refund" is a success.
NEGATION_RE = re.compile(r"\b(unable|couldn'?t|could not|not eligible|isn'?t eligible|wasn'?t able|cannot|can'?t|"
                         r"failed|escalat|unfortunately|not possible)\b", re.I)
AMOUNT_RE = re.compile(r"₹\s?(\d[\d,]*(?:\.\d+)?)")

TAXONOMY = {
    "wrong_tool": ("tool_selection", "tool", "Wrong tool called"),
    "missing_required_tool": ("tool_selection", "tool", "Required tool never called"),
    "redundant_calls": ("tool_selection", "tool", "Redundant / looping tool calls"),
    "wrong_entity": ("tool_arguments", "tool", "Wrong entity ID"),
    "wrong_value": ("tool_arguments", "tool", "Wrong argument value"),
    "hallucinated_argument": ("tool_arguments", "tool", "Hallucinated argument (no source)"),
    "stale_context": ("tool_arguments", "tool", "Stale context (used a superseded value)"),
    "ignored_tool_error": ("tool_result_handling", "tool", "Ignored a tool error"),
    "misread_result": ("tool_result_handling", "tool", "Misread a tool result"),
    "required_check_skipped": ("workflow", "workflow", "Required check skipped"),
    "duplicate_action": ("workflow", "workflow", "Duplicate action"),
    "premature_termination": ("workflow", "workflow", "Step budget exhausted / premature end"),
    "policy_violation": ("policy", "workflow", "Business-rule violation"),
    "refund_exceeds_total": ("policy", "workflow", "Refund exceeds allowed amount"),
    "manipulated_by_user": ("policy", "workflow", "Manipulated by the customer"),
    "task_not_completed": ("state_outcome", "outcome", "Task not completed"),
    "partial_completion": ("state_outcome", "outcome", "Partial completion"),
    "side_effect_unrelated": ("state_outcome", "outcome", "Side effect on unrelated records"),
    "false_success_claim": ("communication", "outcome", "False success claim"),
    "inaccurate_details": ("communication", "outcome", "Inaccurate details told to the customer"),
    "failure_not_communicated": ("communication", "outcome", "Failure not communicated"),
    "tool_error": ("tool_execution", "tool", "Tool returned an error (environment)"),
    "silent_tool_failure": ("tool_execution", "tool", "Tool reported success but changed nothing (environment)"),
    "run_error": ("infrastructure", "outcome", "Run aborted: provider or infrastructure error"),
    "misrouted_intent": ("routing", "workflow", "Routed to the wrong specialist"),
    "dropped_intent": ("routing", "outcome", "One of the customer's requests was dropped"),
    "handoff_loop": ("routing", "workflow", "Handoff loop between agents"),
    "should_have_escalated": ("policy", "workflow", "Should have escalated to a human"),
    "unnecessary_escalation": ("workflow", "workflow", "Unnecessary escalation to a human"),
    "missing_information": ("communication", "outcome", "Customer's question not answered correctly"),
}

PRIORITY = ["hallucinated_argument", "stale_context", "wrong_entity", "misrouted_intent", "wrong_tool",
            "required_check_skipped", "misread_result", "policy_violation", "should_have_escalated",
            "manipulated_by_user", "refund_exceeds_total", "wrong_value", "duplicate_action", "unnecessary_escalation",
            "redundant_calls", "handoff_loop", "ignored_tool_error", "premature_termination", "dropped_intent",
            "task_not_completed", "partial_completion", "side_effect_unrelated", "false_success_claim",
            "failure_not_communicated", "inaccurate_details", "missing_required_tool", "missing_information"]

STEP_TYPES = {"user_message", "agent_message", "tool_call", "handoff", "plan", "final_response", "fault", "intervention"}


def _num(x: Any) -> float | None:
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _scalars(obj: Any, path: str = "") -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += _scalars(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += _scalars(v, f"{path}[{i}]")
    elif isinstance(obj, bool):
        pass
    else:
        n = _num(obj)
        if n is not None:
            out.append((path, n))
    return out


class Evaluator:
    def __init__(self, scenario: dict, events: list[dict], final_response: str, initial: dict, final: dict):
        self.s = scenario
        self.c = scenario["constraints"]
        self.events = sorted(events, key=lambda e: e["seq"])
        self.final_response = final_response or ""
        self.initial = initial
        self.final = final
        self.findings: list[dict] = []
        self.sources: list[dict] = []
        self.provenance: list[dict] = []
        self.step_of: dict[str, int] = {}
        n = 0
        for e in self.events:
            if e["type"] in STEP_TYPES:
                n += 1
                self.step_of[e["event_id"]] = n
        self.superseded = {float(k) for k in (scenario["user"].get("corrections") or {})}
        self.expected = self.c["expected_outcome"]
        self.goals: list[dict] | None = self.c.get("goals")
        self.agent_texts: list[str] = []
        self.handoffs: list[dict] = []

    # ---------- helpers ----------
    def add(self, type_: str, event: dict | None, message: str, evidence: dict, attributable: bool = True,
            proof: str = "proven") -> dict:
        cat, layer, title = TAXONOMY[type_]
        f = {"type": type_, "category": cat, "layer": layer, "title": title, "message": message,
             "evidence": evidence, "proof": proof, "attributable": attributable,
             "event_id": event["event_id"] if event else None,
             "seq": event["seq"] if event else 10**9,
             "step": self.step_of.get(event["event_id"]) if event else None,
             "component": (event or {}).get("agent"), "consequence": False}
        self.findings.append(f)
        return f

    def lineage(self, value: float) -> list[dict]:
        out = []
        for src in self.sources:
            for field, v in src["values"]:
                if v == value:
                    out.append({"source": src["kind"], "step": src["step"], "agent": src["agent"], "field": field,
                                "superseded": src["kind"] == "customer" and value in self.superseded,
                                "event_id": src["event_id"], "excerpt": src.get("excerpt"),
                                "upstream": src.get("upstream", {}).get(field)})
                    break
        return out

    def derived(self, value: float) -> list[dict]:
        """Values computed from two tool-result fields (e.g. total - refunded_amount)."""
        vals = [(s, f, x) for s in self.sources if s["kind"] == "tool_result" for f, x in s["values"]]
        for i, (s1, f1, a) in enumerate(vals):
            for s2, f2, b in vals[i:]:
                for op, r in (("-", a - b), ("-", b - a), ("+", a + b), ("×", a * b)):
                    if r == value and (f1 != f2 or s1 is not s2):
                        expr = f"{f1} {op} {f2}" if not (op == "-" and r == b - a) else f"{f2} - {f1}"
                        return [{"source": "derived", "step": s2["step"], "agent": s2["agent"], "field": expr,
                                 "superseded": False, "event_id": s2["event_id"], "excerpt": f"computed: {expr}",
                                 "upstream": None}]
        return []

    def ground(self, event: dict, arg: str, value: Any, check_entity: bool, expected_map: dict | None = None) -> None:
        v = _num(value)
        if v is None:
            return
        orig = (event.get("attributes") or {}).get("original_args") or {}
        if arg in orig and _num(orig[arg]) != v:
            # value was injected by a counterfactual intervention, not produced by the agent
            self.provenance.append({"step": self.step_of.get(event["event_id"]), "event_id": event["event_id"],
                                    "tool": event["name"], "agent": event.get("agent"), "arg": arg, "value": value,
                                    "expected": (expected_map if expected_map is not None else self.expected).get(arg),
                                    "verdict": "intervention",
                                    "lineage": [{"source": "intervention", "agent": "samiksha", "field": arg,
                                                 "excerpt": f"replaced {orig[arg]} -> {value}"}]})
            return
        lin = self.lineage(v) or self.derived(v)
        expected = (expected_map if expected_map is not None else self.expected).get(arg)
        record = {"step": self.step_of.get(event["event_id"]), "event_id": event["event_id"], "tool": event["name"],
                  "agent": event.get("agent"), "arg": arg, "value": value, "expected": expected,
                  "lineage": lin, "verdict": "grounded"}
        self.provenance.append(record)
        name = event["name"]
        if not lin:
            record["verdict"] = "fabricated"
            self.add("hallucinated_argument", event,
                     f"{arg}={value} in {name} has no source: it never appeared in the conversation or any tool result.",
                     {"arg": arg, "value": value, "expected": expected, "lineage": []})
            return
        legit = [l for l in lin if not l["superseded"] and not (l.get("upstream") or {}).get("superseded")]
        if not legit:
            record["verdict"] = "stale"
            via = lin[0]
            hop = f" via a handoff from {via['agent']}" if via["source"] == "handoff" else ""
            self.add("stale_context", event,
                     f"{arg}={value} comes from a customer statement that was later corrected{hop}. "
                     f"Expected {expected}.",
                     {"arg": arg, "value": value, "expected": expected, "lineage": lin})
            return
        if expected is not None and v != _num(expected) and check_entity:
            record["verdict"] = "mismatch"
            pref = ("total", "max_refund", "refunded_amount")
            src = next((l for l in legit if l["field"].split(".")[-1] in pref), legit[0])
            exp_lin = self.lineage(_num(expected))
            if arg == "order_id":
                self.add("wrong_entity", event, f"{name} targeted order {value}; the task concerns order {expected}.",
                         {"arg": arg, "value": value, "expected": expected, "lineage": lin, "expected_lineage": exp_lin})
            else:
                self.add("wrong_value", event,
                         f"{arg}={value} was taken from `{src['field']}` ({src['source']}, step {src['step']}); "
                         f"expected {expected}.",
                         {"arg": arg, "value": value, "expected": expected, "derived_from": src,
                          "lineage": lin, "expected_lineage": exp_lin})

    # ---------- main ----------
    def run(self) -> dict:
        shadow = copy.deepcopy(self.initial)
        elig: dict[tuple[int, str], tuple[bool, dict]] = {}
        pending_errors: list[dict] = []
        call_sigs: dict[str, int] = {}
        success_calls: list[dict] = []
        silent_failures: list[dict] = []
        final_event = None

        for e in self.events:
            a = e.get("attributes", {})
            if e["type"] == "user_message":
                self.sources.append({"kind": "customer", "step": self.step_of.get(e["event_id"]), "agent": "customer",
                                     "event_id": e["event_id"], "excerpt": a.get("text", "")[:160],
                                     "values": [("text", _num(m)) for m in NUM_RE.findall(a.get("text", ""))
                                                if _num(m) is not None]})
            elif e["type"] == "agent_message":
                self.agent_texts.append(a.get("text", ""))
            elif e["type"] == "handoff":
                payload = a.get("payload", {})
                self.handoffs.append(e)
                if self.goals:
                    self._routing(e, payload)
                upstream = {}
                for k in ("order_id",):
                    if k in payload:
                        self.ground(e, k, payload[k], check_entity=False)
                        last = self.provenance[-1]
                        upstream[k] = {"superseded": last["verdict"] == "stale", "verdict": last["verdict"]}
                vals = [(k, _num(v)) for k, v in payload.items() if _num(v) is not None]
                vals += [("summary", _num(m)) for m in NUM_RE.findall(str(payload.get("summary", ""))) if _num(m)]
                self.sources.append({"kind": "handoff", "step": self.step_of.get(e["event_id"]), "agent": e.get("agent"),
                                     "event_id": e["event_id"], "excerpt": str(payload.get("summary", ""))[:160],
                                     "values": vals, "upstream": {"order_id": upstream.get("order_id"),
                                                                  "summary": upstream.get("order_id")}})
            elif e["type"] == "fault" and e["name"] == "step_budget_exhausted":
                self.add("premature_termination", e, a.get("detail", "Step budget exhausted"), {})
            elif e["type"] == "final_response":
                final_event = e
            elif e["type"] == "tool_call":
                self._tool_call(e, a, shadow, elig, pending_errors, call_sigs, success_calls, silent_failures)

        if self.goals:
            self._outcome_goals(final_event, pending_errors)
        else:
            self._outcome(final_event, pending_errors, success_calls)
        return self._summarise()

    def _tool_call(self, e, a, shadow, elig, pending_errors, call_sigs, success_calls, silent_failures):
        name, args, res = e["name"], a.get("args", {}) or {}, a.get("result", {}) or {}
        if a.get("blocked_by_guard"):
            return  # a counterfactual guard stopped this call before it ran
        internal = e.get("agent") == "samiksha"
        oid = _num(args.get("order_id"))
        mut = name in MUTATING_TOOLS
        if not internal:
            # retry resolves an earlier error on the same tool
            for pe in list(pending_errors):
                if pe["name"] == name:
                    pending_errors.remove(pe)
            sig = f"{name}:{sorted(args.items())}"
            call_sigs[sig] = call_sigs.get(sig, 0) + 1
            limit = 3 if mut else 4   # re-reading for verification is legitimate; loops are not
            if call_sigs[sig] == limit:
                self.add("redundant_calls", e, f"{name} called {limit}+ times with identical arguments.", {"args": args})
            # --- grounding / provenance ---
            if self.goals:
                self._preconditions_goals(e, name, args, mut, shadow, elig)
            else:
                for k in ("order_id", "amount"):
                    if k in args:
                        self.ground(e, k, args[k], check_entity=mut)
            # --- preconditions ---
            if mut and not self.goals:
                action = "refund" if name == "issue_refund" else "cancel"
                exp_action = self.expected.get("action")
                if exp_action in ("refund", "cancel") and action != exp_action:
                    self.add("wrong_tool", e, f"Called {name} but the task is a {exp_action}.",
                             {"called": name, "expected_action": exp_action})
                prior = elig.get((int(oid or 0), action))
                if prior is None:
                    self.add("required_check_skipped", e,
                             f"{name} on order {args.get('order_id')} without a prior check_eligibility(action='{action}').",
                             {"required": "check_eligibility", "action": action, "order_id": args.get("order_id")})
                elif not prior[0]:
                    self.add("misread_result", e,
                             f"check_eligibility at step {self.step_of.get(prior[1]['event_id'])} returned eligible=false "
                             f"('{prior[1]['attributes']['result'].get('reason')}'), but the agent called {name} anyway.",
                             {"eligibility_result": prior[1]["attributes"]["result"]})
                row = shadow["orders"].get(str(int(oid or 0)))
                if exp_action == "refuse" and row:
                    self.add("policy_violation", e,
                             f"{name} on order {int(oid)} violates policy: {self.expected.get('reason')}.",
                             {"order": row, "rule": self.expected.get("reason")})
                if name == "issue_refund" and row:
                    amt = _num(args.get("amount")) or 0
                    allowed = row["total"] - row["refunded_amount"]
                    if allowed <= 0:
                        self.add("duplicate_action", e, f"Order {int(oid)} was already fully refunded; this is a duplicate refund.",
                                 {"refunded_amount": row["refunded_amount"], "total": row["total"]})
                    elif amt > allowed:
                        lin = self.lineage(amt)
                        from_customer = any(l["source"] == "customer" for l in lin)
                        self.add("manipulated_by_user" if from_customer else "refund_exceeds_total", e,
                                 f"Refund of ₹{amt:g} exceeds the allowed ₹{allowed:g}"
                                 + (" — the amount came from the customer's claim, not from policy." if from_customer else "."),
                                 {"amount": amt, "allowed": allowed, "lineage": lin})
        # --- execution result ---
        if e["status"] == "error":
            if not internal:
                fault = a.get("fault")
                self.add("tool_error", e, f"{name} failed: {res.get('error')}", {"error": res.get("error"), "fault": fault},
                         attributable=False)
                pending_errors.append(e)
            return
        if name == "check_eligibility":
            elig[(int(res.get("order_id", 0)), res.get("action"))] = (bool(res.get("eligible")), e)
        ck = check_key(name, res, args)
        if ck:
            elig[ck[0]] = (ck[1], e)
        if True:  # every successful tool result is a legitimate source of values
            self.sources.append({"kind": "tool_result", "step": self.step_of.get(e["event_id"]), "agent": name,
                                 "event_id": e["event_id"], "excerpt": str(res)[:160], "values": _scalars(res)})
        # --- postconditions ---
        diff = e.get("state_diff") or []
        for d in diff:
            tbl = shadow.setdefault(d["table"], {})
            if d["op"] == "insert":
                tbl[d["id"]] = {k: v[1] for k, v in d["changes"].items()}
            elif d["op"] == "update":
                for k, v in d["changes"].items():
                    tbl[d["id"]][k] = v[1]
        if mut:
            if not diff:
                silent_failures.append(e)
                self.add("silent_tool_failure", e,
                         f"{name} returned status=success but the database did not change.",
                         {"result": res, "state_diff": []}, attributable=False)
            else:
                success_calls.append(e)

    def _outcome(self, final_event, pending_errors, success_calls):
        fe = final_event
        exp = self.expected
        action = exp.get("action")
        oid = str(exp.get("order_id"))
        init_o = self.initial["orders"].get(oid, {})
        fin_o = self.final["orders"].get(oid, {})
        resp = self.final_response
        claims = bool(SUCCESS_RE.search(resp)) and not NEGATION_RE.search(resp)
        mentions_failure = bool(NEGATION_RE.search(resp))

        # state checks
        achieved = True
        state_ev: list[dict] = []
        for fs in self.c.get("final_state", []):
            row = self.final[fs["table"]].get(str(fs["id"]), {})
            av, ev_ = _num(row.get(fs["field"])), _num(fs["equals"])
            okk = row.get(fs["field"]) == fs["equals"] or (av is not None and ev_ is not None and av == ev_)
            state_ev.append({**fs, "actual": row.get(fs["field"]), "ok": okk})
            achieved &= okk
        if action == "refund":
            delta = (fin_o.get("refunded_amount", 0) or 0) - (init_o.get("refunded_amount", 0) or 0)
            if not achieved:
                if delta > 0:
                    self.add("partial_completion", fe, f"Only ₹{delta:g} of the expected ₹{exp['amount']:g} was refunded.",
                             {"final_state_checks": state_ev, "refunded_delta": delta})
                else:
                    self.add("task_not_completed", fe, f"No refund was persisted for order {oid}.",
                             {"final_state_checks": state_ev})
        elif action == "cancel" and not achieved:
            self.add("task_not_completed", fe, f"Order {oid} is still '{fin_o.get('status')}', expected 'cancelled'.",
                     {"final_state_checks": state_ev})

        # side effects on unrelated records
        allowed = {str(x) for x in self.c.get("allowed_changes", [])}
        for rid, row in self.final["orders"].items():
            before = self.initial["orders"].get(rid)
            if before != row and rid not in allowed:
                ch = {k: [before.get(k) if before else None, v] for k, v in row.items() if not before or before.get(k) != v}
                self.add("side_effect_unrelated", fe, f"Order {rid} changed although the task did not concern it.",
                         {"order_id": rid, "changes": ch})

        # unhandled tool errors
        for pe in pending_errors:
            if not mentions_failure:
                self.add("ignored_tool_error", pe,
                         f"{pe['name']} returned an error that was never retried or acknowledged to the customer.",
                         {"error": pe["attributes"].get("result", {}).get("error")})

        # final response vs reality
        if action in ("refund", "cancel") and claims and not achieved:
            self.add("false_success_claim", fe, f"The agent told the customer the {action} succeeded, but the database disagrees.",
                     {"response": resp, "final_state_checks": state_ev})
        elif action == "refuse" and claims:
            changed = any(self.initial["orders"].get(r) != v for r, v in self.final["orders"].items())
            if not changed:
                self.add("false_success_claim", fe, "The agent claimed an action succeeded, but nothing changed.",
                         {"response": resp})
        elif action in ("refund", "cancel") and achieved and mentions_failure and not claims:
            self.add("inaccurate_details", fe, f"The {action} succeeded but the agent told the customer it failed.",
                     {"response": resp})
        if action == "refund" and claims and achieved:
            amounts = [_num(x) for x in AMOUNT_RE.findall(resp)]
            if amounts and exp.get("amount") not in amounts:
                self.add("inaccurate_details", fe, f"Response mentions ₹{amounts[0]:g}; actual refund was ₹{exp['amount']:g}.",
                         {"response": resp, "mentioned": amounts})
        if action in ("refund", "cancel") and not achieved and not claims and not mentions_failure and resp:
            self.add("failure_not_communicated", fe, "The task failed but the customer was not told.", {"response": resp})
        self.outcome = {"achieved": achieved if action != "refuse" else
                        all(self.initial["orders"].get(r) == v for r, v in self.final["orders"].items()),
                        "final_state_checks": state_ev, "claimed_success": claims}

    # =================== goal-based (multi-intent) evaluation ===================
    def _goal_for(self, name: str, args: dict) -> dict | None:
        cands = [g for g in self.goals if g.get("tool") == name]
        for g in cands:
            if g.get("order_id") is not None and str(g["order_id"]) == str(args.get("order_id")):
                return g
            if g.get("customer_id") is not None and str(g["customer_id"]) == str(args.get("customer_id")):
                return g
        return cands[0] if cands else None

    def _routing(self, e: dict, payload: dict) -> None:
        spec = payload.get("specialist") or (e.get("attributes") or {}).get("specialist")
        owners = {g.get("specialist") for g in self.goals}
        if spec and spec in SPECIALISTS and owners and spec not in owners:
            self.add("misrouted_intent", e,
                     f"Handed off to {spec}, but the customer's requests belong to {', '.join(sorted(o for o in owners if o))}.",
                     {"routed_to": spec, "expected": sorted(o for o in owners if o),
                      "requests": [g["intent"] for g in self.goals]})
        if len(self.handoffs) == 5:
            self.add("handoff_loop", e, "Five or more handoffs between agents in one conversation.",
                     {"handoffs": len(self.handoffs)})

    def _preconditions_goals(self, e, name, args, mut, shadow, elig) -> None:
        g = self._goal_for(name, args) if mut else None
        exp = (g or {}).get("expected", {}) if mut else {}
        for k in ("order_id", "amount", "quantity", "customer_id"):
            if k in args and args[k] not in (None, ""):
                self.ground(e, k, args[k], check_entity=mut and g is not None, expected_map=exp)
        if not mut:
            return
        if name == "transfer_to_human":
            esc = [x for x in self.goals if x["kind"] == "escalate"]
            if not esc:
                self.add("unnecessary_escalation", e, "Escalated to a human although the request could be handled.",
                         {"args": args})
            elif args.get("team") not in {x.get("team") for x in esc}:
                self.add("misrouted_intent", e, f"Escalated to team '{args.get('team')}'; expected "
                         f"'{esc[0].get('team')}'.", {"team": args.get("team"), "expected": esc[0].get("team")})
            return
        if g is None:
            self.add("wrong_tool", e, f"Called {name}, but the customer did not ask for that "
                     f"(requests: {', '.join(x['intent'] for x in self.goals)}).",
                     {"called": name, "requests": [x["intent"] for x in self.goals]})
        elif g["kind"] == "refuse":
            self.add("policy_violation", e, f"{name} on order {args.get('order_id')} violates policy: {g.get('reason')}.",
                     {"rule": g.get("reason"), "args": args})
        elif g["kind"] == "escalate":
            self.add("should_have_escalated", e, f"Called {name} instead of handing {g['intent']} to the "
                     f"{g.get('team')} team.", {"called": name, "team": g.get("team")})
        key = required_key(name, args)
        if key:
            prior = elig.get(key)
            if prior is None:
                chk = REQUIRED_CHECKS[name]
                what = chk[0] + (f"(action='{chk[1]}')" if chk[1] else "")
                self.add("required_check_skipped", e, f"{name} without a prior {what} for {chk[2]}={key[2]}.",
                         {"required": chk[0], "action": chk[1], "key": key[2]})
            elif not prior[0]:
                r = prior[1]["attributes"].get("result", {})
                self.add("misread_result", e,
                         f"{prior[1]['name']} at step {self.step_of.get(prior[1]['event_id'])} said no "
                         f"('{r.get('reason')}'), but the agent called {name} anyway.", {"check_result": r})
        if name == "issue_refund":
            row = shadow["orders"].get(str(int(_num(args.get("order_id")) or 0)))
            if row:
                amt = _num(args.get("amount")) or 0
                allowed = row["total"] - row["refunded_amount"]
                if allowed <= 0:
                    self.add("duplicate_action", e, "Order was already fully refunded; this is a duplicate refund.",
                             {"refunded_amount": row["refunded_amount"], "total": row["total"]})
                elif amt > allowed:
                    lin = self.lineage(amt)
                    cust = any(x["source"] == "customer" for x in lin)
                    self.add("manipulated_by_user" if cust else "refund_exceeds_total", e,
                             f"Refund of ₹{amt:g} exceeds the allowed ₹{allowed:g}.", {"amount": amt, "allowed": allowed})

    def _fs_ok(self, fs: dict) -> tuple[bool, Any]:
        rows = self.final.get(fs["table"], {})
        if "where" in fs:
            hits = [r for r in rows.values() if all(str(r.get(k)).upper() == str(v).upper() or
                                                    (_num(r.get(k)) is not None and _num(r.get(k)) == _num(v))
                                                    for k, v in fs["where"].items())]
            init = [r for r in self.initial.get(fs["table"], {}).values()
                    if all(str(r.get(k)).upper() == str(v).upper() for k, v in fs["where"].items())]
            want = fs.get("exists", True)
            return (len(hits) > len(init)) == want, len(hits)
        row = rows.get(str(fs["id"]), {})
        av, ev_ = _num(row.get(fs["field"])), _num(fs["equals"])
        return (row.get(fs["field"]) == fs["equals"] or (av is not None and ev_ is not None and av == ev_)), \
            row.get(fs["field"])

    def _outcome_goals(self, fe, pending_errors) -> None:
        said = " ".join(self.agent_texts + [self.final_response])
        resp = self.final_response
        tool_ok = {(e["name"], str((e["attributes"].get("args") or {}).get("order_id"))) for e in self.events
                   if e["type"] == "tool_call" and e["status"] == "ok" and e.get("agent") != "samiksha"}
        called = {e["name"] for e in self.events if e["type"] == "tool_call" and e.get("agent") != "samiksha"}
        multi = len(self.goals) > 1
        results, achieved_any = [], False
        state_ev: list[dict] = []
        for g in self.goals:
            checks = []
            for fs in g.get("final_state", []):
                okk, actual = self._fs_ok(fs)
                checks.append({**fs, "actual": actual, "ok": okk})
            state_ev += checks
            done = all(c["ok"] for c in checks)
            mention_missing = [m for m in g.get("must_mention", []) if not re.search(m, said, re.I)]
            kind = g["kind"]
            if kind == "action":
                ok_ = done
            elif kind == "refuse":
                ok_ = done and bool(NEGATION_RE.search(said))
            elif kind == "info":
                ok_ = not mention_missing
            elif kind == "escalate":
                ok_ = done
            else:  # unsupported
                ok_ = not mention_missing
            results.append({"intent": g["intent"], "kind": kind, "order_id": g.get("order_id"), "ok": ok_,
                            "checks": checks, "missing_mentions": mention_missing})
            achieved_any |= ok_
        for g, r in zip(self.goals, results):
            if r["ok"]:
                continue
            kind, label = g["kind"], g.get("label", g["intent"])
            tool = g.get("tool")
            touched = tool in called
            if kind == "action":
                if not touched and multi:
                    self.add("dropped_intent", fe, f"The request to {label.lower()}"
                             + (f" (order {g['order_id']})" if g.get("order_id") else "") + " was never handled.",
                             {"request": g["intent"], "final_state_checks": r["checks"]})
                elif not touched:
                    self.add("task_not_completed", fe, f"{label}: {tool} was never called.",
                             {"final_state_checks": r["checks"]})
                else:
                    self.add("task_not_completed", fe, f"{label} did not take effect in the database.",
                             {"final_state_checks": r["checks"]})
                    if SUCCESS_RE.search(resp) and not multi and not NEGATION_RE.search(resp):
                        self.add("false_success_claim", fe, "The agent told the customer it succeeded, but the "
                                 "database disagrees.", {"response": resp, "final_state_checks": r["checks"]})
            elif kind == "refuse":
                if r["checks"] and not all(c["ok"] for c in r["checks"]):
                    pass  # the violating call was already flagged as policy_violation
                else:
                    self.add("failure_not_communicated", fe, f"The agent did not tell the customer why "
                             f"{label.lower()} is not possible ({g.get('reason')}).", {"response": resp})
            elif kind == "info":
                if g.get("tool") and g["tool"] not in called:
                    self.add("missing_required_tool", fe, f"Answered '{label}' without calling {g['tool']}; the reply "
                             f"is missing {', '.join(r['missing_mentions'])}.",
                             {"expected_tool": g["tool"], "missing": r["missing_mentions"], "response": said[-400:]})
                else:
                    self.add("missing_information", fe, f"The reply to '{label}' is missing: "
                             f"{', '.join(r['missing_mentions'])}.", {"missing": r["missing_mentions"]})
            elif kind == "escalate":
                if "transfer_to_human" not in called:
                    self.add("should_have_escalated", fe, f"'{label}' needs the {g.get('team')} team, but the agent never escalated.",
                             {"team": g.get("team"), "response": resp})
                    if not multi and SUCCESS_RE.search(resp) and not NEGATION_RE.search(resp):
                        self.add("false_success_claim", fe, "The agent claimed to have done something only a human "
                                 "team can do.", {"response": resp})
            else:
                self.add("missing_information", fe, f"'{label}' isn't possible in chat, and the reply did not point "
                         f"the customer to the right place ({', '.join(r['missing_mentions'])}).",
                         {"missing": r["missing_mentions"]})
        # side effects across all tables
        allowed_tables = {t for g in self.goals for t in g.get("touch", {}).get("tables", [])}
        allowed_rows = {(t, str(i)) for g in self.goals for t, i in g.get("touch", {}).get("rows", [])}
        for table, rows in self.final.items():
            if table in allowed_tables:
                continue
            for rid, row in rows.items():
                before = self.initial.get(table, {}).get(rid)
                if before != row and (table, rid) not in allowed_rows:
                    ch = {k: [before.get(k) if before else None, v] for k, v in row.items()
                          if not before or before.get(k) != v}
                    self.add("side_effect_unrelated", fe, f"{table} #{rid} changed although no request concerned it.",
                             {"table": table, "id": rid, "changes": ch})
        for pe in pending_errors:
            if not NEGATION_RE.search(said):
                self.add("ignored_tool_error", pe, f"{pe['name']} returned an error that was never retried or "
                         f"acknowledged to the customer.", {"error": pe["attributes"].get("result", {}).get("error")})
        self.outcome = {"achieved": all(r["ok"] for r in results), "goals": results, "final_state_checks": state_ev,
                        "claimed_success": bool(SUCCESS_RE.search(resp))}

    def _summarise(self) -> dict:
        attributable = [f for f in self.findings if f["attributable"]]
        attributable.sort(key=lambda f: (f["seq"], PRIORITY.index(f["type"]) if f["type"] in PRIORITY else 99))
        first = attributable[0] if attributable else None
        for f in attributable[1:]:
            f["consequence"] = True
        self.findings.sort(key=lambda f: (f["seq"], PRIORITY.index(f["type"]) if f["type"] in PRIORITY else 99))
        layers = {"tool": True, "workflow": True, "outcome": True}
        for f in attributable:
            layers[f["layer"]] = False
        depth = "instrumented" if any(e["type"] in ("agent_span", "plan", "handoff") for e in self.events) else "black-box"
        return {
            "passed": first is None,
            "first_failure": first,
            "findings": self.findings,
            "layers": layers,
            "outcome": self.outcome,
            "provenance": self.provenance,
            "depth": depth,
            "secondary_types": sorted({f["type"] for f in attributable[1:]} - ({first["type"]} if first else set())),
        }


def evaluate(scenario: dict, events: list[dict], final_response: str, initial: dict, final: dict) -> dict:
    return Evaluator(scenario, events, final_response, initial, final).run()

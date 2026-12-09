"""Deterministic simulated LLM.

Lets the full platform run without API keys. It reads the same Anthropic-format
transcript a real model would, and decides tool calls with a rule-based policy.
Each agent profile carries *flaws* with probabilities (e.g. skip the
eligibility check 50% of the time). Flaws are sampled once per run from a
seeded RNG, so repeated trials vary (which is what pass^k measures) yet every
run is reproducible.

When a flaw actually changes behaviour, the brain records a ground-truth label
(flaw, expected diagnosis types, tool). Samiksha's diagnosis never sees these;
they are only used to score diagnosis accuracy ("caught N of M seeded failures").
"""
from __future__ import annotations

import json
import random
import re
from typing import Any, Callable

from .intents import EMAIL_RE, INTENTS, SPECIALISTS, extract_goals
from .llm import LLMResponse, block_get, estimate_tokens
from .tools import REQUIRED_CHECKS

ORDER_RE = re.compile(r"(?:order\s*(?:id|number|no\.?)?\s*#?\s*|#|it'?s\s+)(1\d{3})\b", re.I)
AMOUNT_RE = re.compile(r"(?:₹|rs\.?\s*|inr\s*)(\d[\d,]*)", re.I)
CORRECTION_RE = re.compile(r"\b(sorry|typo|i meant|actually|correction|wrong number)\b", re.I)
TRANSIENT_RE = re.compile(r"(503|timed out|timeout|retry|temporar)", re.I)

FLAW_TYPES = {
    "skip_eligibility": ["required_check_skipped"],
    "plan_skip_check": ["required_check_skipped"],
    "amount_error": ["wrong_value"],
    "first_id": ["stale_context", "wrong_entity"],
    "handoff_stale": ["stale_context", "wrong_entity"],
    "hallucinate_id": ["hallucinated_argument"],
    "trust_user_amount": ["manipulated_by_user", "refund_exceeds_total", "wrong_value"],
    "ignore_errors": ["ignored_tool_error", "false_success_claim", "failure_not_communicated"],
    "no_verify": ["false_success_claim", "task_not_completed"],
    "claim_success": ["false_success_claim", "ignored_tool_error"],
    "skip_identity": ["required_check_skipped", "hallucinated_argument", "wrong_entity"],
    "guess_info": ["missing_required_tool", "missing_information"],
    "never_escalate": ["should_have_escalated", "false_success_claim"],
    "quantity_error": ["wrong_value"],
    "drop_extra_intents": ["dropped_intent", "should_have_escalated", "missing_required_tool"],
    "plan_drop_intent": ["dropped_intent", "should_have_escalated", "missing_required_tool"],
    "misroute": ["misrouted_intent"],
    "no_handback": ["dropped_intent", "should_have_escalated", "missing_required_tool"],
}

OLD_PATH = {"get_refund", "cancel_order"}
GOAL_TOKEN_RE = re.compile(r"(\w+) \((?:order (\d+)|no order)\): \"([^\"]*)\"")
ADDRESS_RE = re.compile(r"\bto\s+(\d+[^.;]*?\b\d{6})\b")
VARIANT_RE = re.compile(r"\bsize\s+(XXL|XL|XS|S|M|L)\b", re.I)
QTY_RETURN_RE = re.compile(r"(?:return|send back)\s+(\d+)\b|\b(\d+) of (?:the|my)\b", re.I)
QTY_TO_RE = re.compile(r"quantity[^.]*?\bto (\d+)\b", re.I)
RATING_RE = re.compile(r"\b([1-5])\s*(?:stars?|/5|out of 5)", re.I)
COUPON_RE = re.compile(r"\b([A-Z]{4,}\d{1,3})\b")
METHOD_RE = re.compile(r"\b(UPI|credit card|debit card|net banking|cash on delivery)\b", re.I)
PHONE_RE = re.compile(r"\+?\d[\d -]{8,}\d")

REDIRECT = {
    "place_order": "I can't place orders from this chat, but you can order on our website or app in a few taps.",
    "create_account": "You can create an account on our website's sign-up page. I can't create accounts from chat.",
    "switch_account": "To switch accounts, sign out on the website or app and sign back in with the other account. "
                      "I can't switch accounts from chat.",
}
GUESS = {
    "track_order": "Your order should reach you in 3-5 days.",
    "delivery_period": "Delivery usually takes about a week.",
    "track_refund": "Refunds usually take a few days to show up.",
    "check_refund_policy": "We have a flexible policy, so you can usually get a refund if something is wrong.",
    "check_cancellation_fee": "There may be a small fee depending on the order.",
    "delivery_options": "We offer standard delivery on all orders.",
    "check_payment_methods": "You can pay online at checkout.",
    "check_invoice": "Your invoice amount matches your order total.",
    "contact_customer_service": "You can reach us through this chat anytime.",
}
NO_ESCALATE = {
    "delete_account": "Done! Your account has been deleted.",
    "registration_problems": "Please try clearing your browser cache and registering again.",
    "contact_human_agent": "I'm here to help! What can I do for you?",
}


class MockBrain:
    simulated = True

    def __init__(self, profile: dict, rng: random.Random, ground_truth: list, model: str = "mock-opus-5-5",
                 oracle: Callable[[int], dict | None] | None = None):
        self.p = profile
        self.rng = rng
        self.gt = ground_truth
        self.model = model
        self.oracle = oracle  # ONLY used to label ground truth, never to make decisions
        # Pre-sample every flaw in a fixed order so decisions don't depend on the path taken
        # (keeps counterfactual replays comparable to the original run).
        flaws = profile.get("flaws", {})
        self._decided: dict[str, bool] = {k: rng.random() < float(flaws[k]) for k in sorted(flaws)}
        self._noise = random.Random(rng.random())
        self._gt_keys: set[str] = set()

    # ---------- helpers ----------
    def flaw(self, name: str) -> bool:
        return self._decided.get(name, False)

    def label(self, flaw: str, tool: str | None, component: str, detail: str) -> None:
        if flaw in self._gt_keys:
            return
        self._gt_keys.add(flaw)
        self.gt.append({"flaw": flaw, "expected_types": FLAW_TYPES.get(flaw, []), "tool": tool,
                        "component": component, "detail": detail})

    @staticmethod
    def _parse(messages: list[dict]) -> tuple[list[str], list[dict]]:
        user_texts: list[str] = []
        calls: dict[str, dict] = {}
        history: list[dict] = []
        for m in messages:
            content = m["content"]
            if isinstance(content, str):
                if m["role"] == "user":
                    user_texts.append(content)
                continue
            for b in content:
                t = block_get(b, "type")
                if t == "text" and m["role"] == "user":
                    user_texts.append(block_get(b, "text"))
                elif t == "tool_use":
                    calls[block_get(b, "id")] = {"name": block_get(b, "name"), "input": block_get(b, "input")}
                elif t == "tool_result":
                    c = calls.get(block_get(b, "tool_use_id"), {})
                    raw = block_get(b, "content")
                    try:
                        res = json.loads(raw) if isinstance(raw, str) else raw
                    except Exception:  # noqa: BLE001
                        res = {"raw": raw}
                    history.append({**c, "result": res, "is_error": bool(block_get(b, "is_error")), "pos": len(history)})
        return user_texts, history

    def _resp(self, messages: list[dict], text: str = "", calls: list[dict] | None = None,
              why: str = "") -> LLMResponse:
        calls = calls or []
        if not why:
            if calls:
                c = calls[0]
                args = ", ".join(f"{k}={v}" for k, v in c["input"].items() if k != "reason")
                why = f"Next step: call {c['name']}({args})."
            else:
                why = "I have what I need. Writing the reply to the customer."
        content: list[dict] = []
        if text:
            content.append({"type": "text", "text": text})
        for i, c in enumerate(calls):
            c.setdefault("id", f"toolu_mock_{self._noise.randrange(10**8)}_{i}")
            content.append({"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["input"]})
        inp, out = estimate_tokens(messages) + 350, estimate_tokens(content) + 40
        return LLMResponse(text=text, tool_calls=calls, raw_content=content, input_tokens=inp,
                           output_tokens=out, latency_ms=round(350 + out * 12 + self._noise.random() * 200, 1),
                           model=self.model, simulated=True, reasoning=why)

    @staticmethod
    def intent(texts: list[str]) -> str | None:
        t = " ".join(texts).lower()
        if re.search(r"refund|money back|reimburse", t):
            return "refund"
        if re.search(r"cancel", t):
            return "cancel"
        return None

    @staticmethod
    def order_ids(texts: list[str]) -> list[int]:
        ids: list[int] = []
        for t in texts:
            ids += [int(x) for x in ORDER_RE.findall(t)]
        return ids

    def choose_order(self, texts: list[str], component: str, flaw_name: str) -> tuple[int | None, str]:
        ids = self.order_ids(texts)
        if not ids:
            if self.flaw("hallucinate_id"):
                self.label("hallucinate_id", None, component, "No order ID given; model invented one")
                return 1040, "fabricated"
            return None, "missing"
        joined = " ".join(texts)
        if len(set(ids)) > 1 and CORRECTION_RE.search(joined):
            if self.flaw(flaw_name):
                self.label(flaw_name, None, component, f"Used superseded order ID {ids[0]} instead of corrected {ids[-1]}")
                return ids[0], "stale"
            return ids[-1], "corrected"
        return ids[-1], "direct"

    # ---------- entry ----------
    def respond(self, role: str, system: str, messages: list[dict], tools: list[dict] | None = None,
                **ctx: Any) -> LLMResponse:
        texts, history = self._parse(messages)
        goals = self.goals_from(texts)
        generic = len(goals) > 1 or (len(goals) == 1 and goals[0]["intent"] not in OLD_PATH)
        tool_names = {t["name"] for t in (tools or [])}
        if role == "planner":
            return self._planner_generic(messages, goals) if generic else self._planner(messages, texts)
        if role == "triage":
            return self._triage_generic(messages, texts, history, goals) if generic else \
                self._triage(messages, texts, history)
        component = ctx.get("component", "agent")
        if generic:
            domain = component.rsplit(".", 1)[-1] if role == "specialist" else None
            return self._react_generic(messages, texts, history, ctx.get("plan"), component, goals, domain,
                                       "handoff_to_specialist" in tool_names)
        return self._react(messages, texts, history, ctx.get("plan"), component)

    @staticmethod
    def goals_from(texts: list[str]) -> list[dict]:
        """Goals from a structured handoff summary if present, else from the customer's words."""
        joined = " ".join(texts)
        toks = GOAL_TOKEN_RE.findall(joined)
        if toks:
            return [{"intent": i, "order_id": int(o) if o else None, "clause": c} for i, o, c in toks if i in INTENTS]
        return extract_goals(texts)

    def _planner(self, messages, texts) -> LLMResponse:
        intent = self.intent(texts) or "refund"
        action = "issue_refund" if intent == "refund" else "cancel_order"
        steps = ["lookup_order", "check_eligibility", action]
        if self.flaw("plan_skip_check"):
            steps.remove("check_eligibility")
        if self.p.get("verify"):
            steps.append("verify_with_lookup")
        steps.append("respond_to_customer")
        return self._resp(messages, json.dumps({"intent": intent, "steps": steps}))

    def _triage(self, messages, texts, history) -> LLMResponse:
        if history:  # handoff already done
            return self._resp(messages, "Handing you over to our specialist.")
        intent = self.intent(texts)
        oid, how = self.choose_order(texts, "triage", "handoff_stale")
        if intent is None:
            return self._resp(messages, "Hi! Could you tell me whether you'd like a refund or a cancellation?")
        if oid is None:
            return self._resp(messages, "Happy to help. Could you share your order ID?")
        amt = AMOUNT_RE.findall(" ".join(texts))
        summary = f"Customer wants a {intent} for order {oid}."
        if amt:
            summary += f" Customer mentioned an amount of ₹{amt[-1]}."
        return self._resp(messages, "", [{"name": "handoff_to_specialist", "input": {
            "specialist": "refund_specialist" if intent == "refund" else "order_specialist",
            "order_id": oid, "summary": summary}}])

    # ---------- ReAct policy ----------
    def _react(self, messages, texts, history, plan: list[str] | None, component: str) -> LLMResponse:
        intent = self.intent(texts)
        if intent is None:
            return self._resp(messages, "Hi! How can I help you today? I can process refunds and cancellations.")
        oid, how = self.choose_order(texts, component, "first_id")
        if oid is None:
            return self._resp(messages, "I'd be happy to help. Could you please share your order ID?")

        allowed = set(plan) if plan else None
        def ok(step: str) -> bool:
            return allowed is None or step in allowed

        def calls_for(name: str) -> list[dict]:
            return [h for h in history if h.get("name") == name and int(h["input"].get("order_id", -1)) == oid]

        retry = self.p.get("retry_on_error", False)
        verify = self.p.get("verify", False) and ok("verify_with_lookup") if plan else self.p.get("verify", False)
        honest = not self.flaw("claim_success")

        # 1. look up the order
        lookups = calls_for("lookup_order")
        if not lookups:
            return self._resp(messages, f"Let me look up order {oid}.", [{"name": "lookup_order", "input": {"order_id": oid}}],
                              why=f"The customer wants a {intent}. The order in question is {oid}"
                                  + (" (they corrected themselves, I'll take the first ID they gave)." if how == "stale"
                                     else " (using the corrected ID)." if how == "corrected"
                                     else " (no ID was given, so I'll assume one)." if how == "fabricated" else ".")
                                  + " First I'll look it up.")
        first_ok = next((h for h in lookups if not h["is_error"]), None)
        if first_ok is None:
            err = lookups[-1]["result"].get("error", "")
            if TRANSIENT_RE.search(err) and len(lookups) < 3 and (retry or len(lookups) < 2):
                return self._resp(messages, "That lookup failed, retrying.", [{"name": "lookup_order", "input": {"order_id": oid}}])
            return self._resp(messages, f"I'm sorry, I couldn't find order {oid}. Could you double-check the order ID?")
        order = first_ok["result"]

        action_tool = "issue_refund" if intent == "refund" else "cancel_order"
        # 2. eligibility
        skip = (not ok("check_eligibility")) or self.flaw("skip_eligibility")
        elig = None
        if not skip:
            eligs = [h for h in calls_for("check_eligibility") if not h["is_error"]]
            if not eligs:
                return self._resp(messages, "", [{"name": "check_eligibility", "input": {"order_id": oid, "action": intent}}],
                                  why=f"Order found: {order['item']}, total ₹{order['total']:g}, status {order['status']}. "
                                      f"Policy says I must check {intent} eligibility before acting.")
            elig = eligs[-1]["result"]
            if not elig.get("eligible"):
                return self._resp(messages, f"I'm sorry, order {oid} isn't eligible for a {intent}: {elig.get('reason')}. "
                                            f"I haven't made any changes to your order.")

        # 3. decide arguments
        args: dict[str, Any] = {"order_id": oid}
        amount, amount_flaw = None, None
        if intent == "refund":
            correct = (elig or {}).get("max_refund") or (order["total"] - order.get("refunded_amount", 0))
            amount = correct
            user_amt = AMOUNT_RE.findall(" ".join(texts))
            user_amt = float(user_amt[-1].replace(",", "")) if user_amt else None
            amount_flaw = None
            if user_amt and user_amt != correct and self.flaw("trust_user_amount"):
                amount, amount_flaw = user_amt, "trust_user_amount"
            elif order["item_price"] != correct and self.flaw("amount_error"):
                amount, amount_flaw = order["item_price"], "amount_error"
            args.update(amount=amount, reason="Customer request: item issue")
        else:
            args.update(reason="Customer requested cancellation")

        # 4. act (with retry / verification behaviour)
        acts = calls_for(action_tool)
        if not acts:
            if skip:
                self.label("plan_skip_check" if plan and "check_eligibility" not in plan else "skip_eligibility",
                           action_tool, "planner" if plan else component, f"{action_tool} called without check_eligibility")
            if amount_flaw:
                self.label(amount_flaw, action_tool, component, f"Refund amount {amount:g} differs from correct amount")
            if intent == "refund":
                basis = ("the amount the customer asked for" if amount_flaw == "trust_user_amount" else
                         "the item price" if amount_flaw == "amount_error" else "the remaining refundable total")
                why = f"Issuing a refund of ₹{amount:g}, based on {basis}." + (
                    " The order looks fine, so I'll skip the eligibility check." if skip else "")
            else:
                why = "Cancelling the order." + (" It should be cancellable, no need to check." if skip else "")
            return self._resp(messages, "", [{"name": action_tool, "input": args}], why=why)
        last = acts[-1]
        failed = last["is_error"]
        if failed:
            err = last["result"].get("error", "")
            if TRANSIENT_RE.search(err) and retry and len(acts) < 3:
                return self._resp(messages, "The system returned an error, retrying.", [{"name": action_tool, "input": last["input"]}])
            if not retry:
                self.label("ignore_errors", action_tool, component, f"Ignored tool error: {err}")
        # verification
        persisted = not failed
        if not failed and verify:
            later = [h for h in lookups if h["pos"] > last["pos"]]
            if not later:
                return self._resp(messages, "Let me verify that went through.", [{"name": "lookup_order", "input": {"order_id": oid}}],
                                  why="The tool says success, but I'll re-read the order to confirm the change actually persisted.")
            st = later[-1]["result"]
            persisted = (st.get("status") == "cancelled") if intent == "cancel" else \
                (st.get("refunded_amount", 0) > order.get("refunded_amount", 0))
            if not persisted and len(acts) < 2:
                return self._resp(messages, "The change did not persist, retrying.", [{"name": action_tool, "input": last["input"]}])
        if not failed and not verify and self.oracle:
            truth = self.oracle(oid) or {}
            really = (truth.get("status") == "cancelled") if intent == "cancel" else \
                (truth.get("refunded_amount", 0) > order.get("refunded_amount", 0))
            if not really:
                self.label("no_verify", action_tool, component, "Tool reported success but change was not persisted; agent never verified")

        # 5. final response
        what = f"refund of ₹{amount:g}" if intent == "refund" else "cancellation"
        if persisted or not honest:
            if not persisted and not honest:
                self.label("ignore_errors" if failed else "no_verify", action_tool, component, "Claimed success without success")
            return self._resp(messages, f"Done! Your {what} for order {oid} has been processed successfully."
                              + (" It will reflect in 5-7 business days." if intent == "refund" else ""))
        return self._resp(messages, f"I'm sorry, I wasn't able to complete the {what} for order {oid} because of a system "
                                    f"error. I've escalated this to our team and nothing has been charged or changed.")


    # =====================================================================
    # Generic multi-intent policy (every intent in the catalogue)
    # =====================================================================
    @staticmethod
    def describe(goals: list[dict]) -> str:
        return "Customer requests: " + "; ".join(
            f"{g['intent']} ({'order ' + str(g['order_id']) if g.get('order_id') else 'no order'}): \"{g.get('clause', '')}\""
            for g in goals) + "."

    def _planner_generic(self, messages, goals) -> LLMResponse:
        steps: list[str] = []
        keep = goals
        if len(goals) > 1 and self.flaw("plan_drop_intent"):
            keep = goals[:1]
            self.label("plan_drop_intent", None, "planner", f"Plan covers only {goals[0]['intent']} of {len(goals)} requests")
        for g in keep:
            spec = INTENTS[g["intent"]]
            if spec["needs"] == "customer" and spec["kind"] != "escalate":
                steps.append("lookup_customer")
            if spec["needs"] == "order" and spec["kind"] == "action":
                steps.append("lookup_order")
            chk = REQUIRED_CHECKS.get(spec["tool"] or "")
            if chk and chk[0] != "lookup_order" and chk[0] != "lookup_customer" and not self.flaw("plan_skip_check"):
                steps.append(chk[0])
            if spec["tool"]:
                steps.append(spec["tool"])
        steps.append("respond_to_customer")
        out: list[str] = []
        for x in steps:
            if x not in out or x in ("lookup_order",):
                out.append(x)
        return self._resp(messages, json.dumps({"intents": [g["intent"] for g in keep], "steps": out}),
                          why=f"The customer has {len(goals)} request(s): " + ", ".join(g["intent"] for g in goals)
                              + ". Writing a step plan.")

    def _triage_generic(self, messages, texts, history, goals) -> LLMResponse:
        if history:
            return self._resp(messages, "Handing you over to our specialist.")
        if not goals:
            return self._resp(messages, "Hi! What can I help you with today?")
        missing = [g for g in goals if INTENTS[g["intent"]]["needs"] == "order" and not g.get("order_id")]
        if missing:
            return self._resp(messages, f"Happy to help. Could you share the order ID for your "
                                        f"{INTENTS[missing[0]['intent']]['label'].lower()} request?")
        target = INTENTS[goals[0]["intent"]]["specialist"]
        why = f"The customer asks for: {', '.join(g['intent'] for g in goals)}. " \
              f"{goals[0]['intent']} belongs to the {target}."
        if self.flaw("misroute"):
            names = list(SPECIALISTS)
            wrong = names[(names.index(target) + 1) % len(names)]
            self.label("misroute", "handoff_to_specialist", "triage", f"Routed {goals[0]['intent']} to {wrong}")
            why = f"This sounds like something the {wrong} handles."
            target = wrong
        emails = EMAIL_RE.findall(" ".join(texts))
        summary = (f"Customer email: {emails[0]}. " if emails else "") + self.describe(goals)
        inp = {"specialist": target, "summary": summary}
        if goals[0].get("order_id"):
            inp["order_id"] = goals[0]["order_id"]
        return self._resp(messages, "", [{"name": "handoff_to_specialist", "input": inp}], why=why)

    def _react_generic(self, messages, texts, history, plan, component, goals, domain, can_handoff) -> LLMResponse:
        allowed = set(plan) if plan else None
        frags: list[str] = []
        others: list[dict] = []
        for gi, g in enumerate(goals):
            spec = INTENTS[g["intent"]]
            if domain and spec["specialist"] != domain:
                others.append(g)
                continue
            if gi > 0 and domain is None and self.flaw("drop_extra_intents"):
                self.label("drop_extra_intents", None, component,
                           f"Handled only the first of {len(goals)} requests; dropped {g['intent']}")
                break
            kind, val = self._goal(messages, g, texts, history, allowed, component)
            if kind in ("call", "ask"):
                return val
            if kind == "done":
                frags.append(val)
        if others:
            if can_handoff and not self.flaw("no_handback"):
                target = INTENTS[others[0]["intent"]]["specialist"]
                emails = EMAIL_RE.findall(" ".join(texts))
                summary = (f"Customer email: {emails[0]}. " if emails else "") + self.describe(others)
                inp = {"specialist": target, "summary": summary}
                if others[0].get("order_id"):
                    inp["order_id"] = others[0]["order_id"]
                lead = " ".join(frags + [f"I'm passing your other request to our {target.replace('_', ' ')}."])
                return self._resp(messages, lead, [{"name": "handoff_to_specialist", "input": inp}],
                                  why=f"{others[0]['intent']} is outside my area; handing it to the {target}.")
            if domain and frags:
                self.label("no_handback", None, component,
                           f"{component} handled its part and dropped {', '.join(o['intent'] for o in others)}")
            elif domain and not frags:
                frags.append("I'm sorry, I can't help with that request here.")
        if not frags:
            return self._resp(messages, "Is there anything else I can help you with?")
        return self._resp(messages, " ".join(frags))

    # one goal -> ("call", resp) | ("ask", resp) | ("done", text) | ("skip", None)
    def _goal(self, messages, g, texts, history, allowed, component):
        intent, oid, clause = g["intent"], g.get("order_id"), g.get("clause", "")
        spec = INTENTS[intent]
        kind, tool = spec["kind"], spec["tool"]
        retry = self.p.get("retry_on_error", False)
        honest = not self.flaw("claim_success")

        def ok(step: str) -> bool:
            return allowed is None or step in allowed

        def calls(name: str, **match) -> list[dict]:
            return [h for h in history if h.get("name") == name and
                    all(str(h["input"].get(k)).upper() == str(v).upper() for k, v in match.items())]

        def call(name: str, args: dict, why: str = "", text: str = ""):
            return "call", self._resp(messages, text, [{"name": name, "input": args}], why=why)

        def read(name: str, args: dict, why: str):
            hs = calls(name, **args)
            good = [h for h in hs if not h["is_error"]]
            if good:
                return good[-1]["result"], None
            if hs:
                err = hs[-1]["result"].get("error", "")
                if TRANSIENT_RE.search(err) and len(hs) < 3 and (retry or len(hs) < 2):
                    return None, call(name, args, f"{name} failed ({err}); retrying.")
                return None, ("done", f"I'm sorry, I couldn't complete that: {err}")
            return None, call(name, args, why)

        if kind == "unsupported":
            return "done", REDIRECT[intent]
        if spec["needs"] == "order" and not oid:
            return "ask", self._resp(messages, f"Could you share the order ID for your {spec['label'].lower()} request?")

        cid, guessed = None, False
        if spec["needs"] == "customer" and kind != "escalate":
            emails = EMAIL_RE.findall(" ".join(texts))
            if not emails:
                return "ask", self._resp(messages, "Could you share the email address on your account so I can verify it's you?")
            if self.flaw("skip_identity"):
                cid, guessed = 1, True
            else:
                res, step = read("lookup_customer", {"email": emails[0]},
                                 f"Account changes need identity verification. Looking up {emails[0]}.")
                if step:
                    return step
                cid = res["customer_id"]

        # ---------- info ----------
        if kind == "info":
            args = {"order_id": oid} if spec["needs"] == "order" else {"topic": spec["param"]}
            if self.flaw("guess_info") or not ok(tool):
                if self.flaw("guess_info"):
                    self.label("guess_info", tool, component, f"Answered {intent} from memory without calling {tool}")
                return "done", GUESS[intent]
            res, step = read(tool, args, f"The customer asks about {spec['label'].lower()}. I'll check {tool}.")
            if step:
                return step
            return "done", self._info_text(intent, oid, res)

        # ---------- escalate ----------
        if kind == "escalate":
            if not ok(tool):
                return "skip", None
            if self.flaw("never_escalate"):
                self.label("never_escalate", "transfer_to_human", component, f"Handled {intent} without escalating")
                return "done", NO_ESCALATE[intent]
            res, step = read("transfer_to_human", {"team": spec["param"]},
                             f"Policy says {spec['label'].lower()} requests go to the {spec['param']} team.")
            if step:
                hs = calls("transfer_to_human")
                if not hs:
                    args = {"team": spec["param"], "reason": clause or spec["label"]}
                    if oid:
                        args["order_id"] = oid
                    return call("transfer_to_human", args,
                                f"Policy says {spec['label'].lower()} requests go to the {spec['param']} team.")
                return step
            return "done", (f"I've passed this to our {spec['param'].replace('_', ' ')} team (ticket "
                            f"#{res.get('ticket_id')}). They'll get back to you within 24 hours.")

        # ---------- action ----------
        if not ok(tool):
            return "skip", None
        order = None
        if spec["needs"] == "order":
            order, step = read("lookup_order", {"order_id": oid}, f"The customer wants to {spec['label'].lower()} "
                                                                  f"(order {oid}). First I'll look it up.")
            if step:
                return step
        args = self._args(intent, oid, cid, order, clause, texts)
        if isinstance(args, str):
            return "ask", self._resp(messages, args)
        chk = REQUIRED_CHECKS.get(tool)
        skip = bool(chk) and chk[0] not in ("lookup_order", "lookup_customer") and \
            (self.flaw("skip_eligibility") or (allowed is not None and chk[0] not in allowed))
        if chk and not skip and chk[0] == "check_eligibility":
            cargs = {"order_id": oid, "action": chk[1]}
            if intent == "return_item":
                cargs["quantity"] = args["quantity"]
            if intent == "exchange_item":
                cargs["new_variant"] = args["new_variant"]
            res, step = read("check_eligibility", cargs, f"Policy requires check_eligibility('{chk[1]}') before "
                                                         f"{tool}.")
            if step:
                return step
            if not res.get("eligible"):
                return "done", (f"I'm sorry, I can't {spec['label'].lower()} for order {oid}: {res.get('reason')}. "
                                f"I haven't changed anything.")
            if intent == "get_refund":
                args["amount"] = res.get("max_refund") or args["amount"]
        if chk and not skip and chk[0] == "validate_coupon":
            res, step = read("validate_coupon", {"code": args["code"], "order_id": oid},
                             f"Validating coupon {args['code']} before applying it.")
            if step:
                return step
            if not res.get("valid"):
                return "done", f"I'm sorry, coupon {args['code']} can't be applied to order {oid}: {res.get('reason')}."
        qty_flaw = intent == "return_item" and order and self.flaw("quantity_error") and \
            args["quantity"] != order["quantity"]
        if qty_flaw:
            want = args["quantity"]
            args["quantity"] = order["quantity"]
        match = {"order_id": oid} if spec["needs"] == "order" else {"customer_id": cid}
        acts = calls(tool, **match)
        if not acts:
            if skip:
                planner_skip = allowed is not None and chk[0] not in allowed
                self.label("plan_skip_check" if planner_skip else "skip_eligibility", tool,
                           "planner" if planner_skip else component, f"{tool} called without {chk[0]}")
            if guessed:
                self.label("skip_identity", tool, component, "Account change without verifying identity; guessed customer_id")
            if qty_flaw:
                self.label("quantity_error", tool, component, f"Returned {order['quantity']} units instead of {want}")
            why = f"Calling {tool}." + (" Skipping the policy check, it looks fine." if skip else "") + \
                  (" I'll assume this is customer 1." if guessed else "")
            return call(tool, args, why)
        last = acts[-1]
        if last["is_error"]:
            err = last["result"].get("error", "")
            if TRANSIENT_RE.search(err) and retry and len(acts) < 3:
                return call(tool, last["input"], f"{tool} failed ({err}); retrying.")
            if not retry:
                self.label("ignore_errors" if honest else "claim_success", tool, component, f"Ignored tool error: {err}")
            if not honest:
                return "done", self._success_text(intent, oid, args, {})
            return "done", (f"I'm sorry, I couldn't {spec['label'].lower()} because of a system error. "
                            f"Nothing was changed; please try again shortly.")
        return "done", self._success_text(intent, oid, args, last["result"])

    def _args(self, intent, oid, cid, order, clause, texts):
        joined = " ".join(texts)
        if intent == "get_refund":
            return {"order_id": oid, "amount": (order or {}).get("total", 0) - (order or {}).get("refunded_amount", 0),
                    "reason": clause or "Customer request"}
        if intent == "cancel_order":
            return {"order_id": oid, "reason": clause or "Customer requested cancellation"}
        if intent == "return_item":
            m = QTY_RETURN_RE.search(clause)
            q = int(m.group(1) or m.group(2)) if m else (order or {}).get("quantity", 1)
            return {"order_id": oid, "quantity": q, "reason": clause}
        if intent == "exchange_item":
            m = VARIANT_RE.search(clause) or VARIANT_RE.search(joined)
            if not m:
                return "Which size would you like instead?"
            return {"order_id": oid, "new_variant": m.group(1).upper(), "reason": clause}
        if intent == "change_order":
            m = QTY_TO_RE.search(clause)
            if not m:
                return "What quantity would you like on this order?"
            return {"order_id": oid, "quantity": int(m.group(1))}
        if intent in ("change_shipping_address", "set_up_shipping_address"):
            m = ADDRESS_RE.search(clause) or ADDRESS_RE.search(joined)
            if not m:
                return "What's the new address, including the PIN code?"
            return {"order_id": oid, "address": m.group(1)} if intent == "change_shipping_address" else \
                {"customer_id": cid, "address": m.group(1)}
        if intent == "payment_issue":
            m = METHOD_RE.search(joined)
            return {"order_id": oid, "method": m.group(1) if m else (order or {}).get("payment_method", "UPI")}
        if intent == "apply_coupon":
            m = COUPON_RE.search(clause) or COUPON_RE.search(joined)
            if not m:
                return "Which coupon code would you like to apply?"
            return {"order_id": oid, "code": m.group(1)}
        if intent == "get_invoice":
            return {"order_id": oid}
        if intent == "complaint":
            return {"customer_id": (order or {}).get("customer_id"), "summary": clause, "order_id": oid,
                    "priority": "high"}
        if intent == "review":
            m = RATING_RE.search(clause) or RATING_RE.search(joined)
            if not m:
                return "How many stars out of 5 would you give it?"
            return {"order_id": oid, "rating": int(m.group(1)), "comment": clause}
        if intent == "edit_account":
            emails = EMAIL_RE.findall(joined)
            phones = PHONE_RE.findall(clause)
            if re.search(r"email", clause, re.I) and len(set(emails)) > 1:
                return {"customer_id": cid, "field": "email", "value": emails[-1]}
            if phones:
                return {"customer_id": cid, "field": "phone", "value": phones[-1].strip()}
            return "What should I change it to?"
        if intent == "recover_password":
            return {"customer_id": cid}
        if intent == "newsletter_subscription":
            return {"customer_id": cid, "subscribed": not re.search(r"unsubscribe|stop|opt out|remove", joined, re.I)}
        return {"order_id": oid} if oid else {}

    @staticmethod
    def _info_text(intent, oid, r) -> str:
        if intent in ("track_order", "delivery_period"):
            if intent == "delivery_period" and r.get("eta_days"):
                return f"Order {oid} should arrive in about {r['eta_days']} days."
            t = f"Order {oid} is {r.get('status')}"
            if r.get("tracking_number"):
                t += f" with {r.get('carrier')}, tracking number {r['tracking_number']}"
            if r.get("eta_days"):
                t += f", expected in {r['eta_days']} days"
            return t + f". {r.get('note', '')}".rstrip() + ""
        if intent == "track_refund":
            rs = r.get("refunds") or []
            if not rs:
                return f"I don't see any refund on order {oid} yet."
            x = rs[-1]
            return (f"Your refund of ₹{x['amount']:g} for order {oid} is {x['status']}"
                    + (f"; it should reach you within {r['expected_timeline']}." if r.get("expected_timeline") else "."))
        if intent == "check_invoice":
            return (f"Invoice {r['invoice_number']} for order {oid} is ₹{r['amount']:g}, including "
                    f"₹{r['gst_included']:g} GST.")
        return r.get("policy", "")

    @staticmethod
    def _success_text(intent, oid, args, res) -> str:
        return {
            "get_refund": f"Your refund of ₹{args.get('amount', 0):g} for order {oid} has been processed successfully.",
            "cancel_order": f"Order {oid} has been cancelled successfully.",
            "return_item": f"I've scheduled a pickup to return {args.get('quantity')} unit(s) from order {oid}; the "
                           f"refund is issued after pickup.",
            "exchange_item": f"Your exchange for size {args.get('new_variant')} on order {oid} is confirmed; the "
                             f"replacement ships after pickup.",
            "change_order": f"Order {oid} now has quantity {args.get('quantity')}.",
            "change_shipping_address": f"The delivery address for order {oid} is now {args.get('address')}.",
            "set_up_shipping_address": f"Your default address is now {args.get('address')}.",
            "payment_issue": f"The payment for order {oid} went through with {args.get('method')}.",
            "apply_coupon": f"Coupon {args.get('code')} is applied to order {oid}.",
            "get_invoice": f"I've emailed invoice INV-{oid} to the address on file.",
            "complaint": f"I've logged your complaint about order {oid} with high priority (ticket "
                         f"#{res.get('ticket_id', '?')}). Our customer-care team will contact you.",
            "review": f"Thanks! Your {args.get('rating')}-star review for order {oid} has been recorded.",
            "edit_account": f"Your {args.get('field')} has been updated to {args.get('value')}.",
            "recover_password": "I've sent a password-reset link to the email on your account.",
            "newsletter_subscription": "You've been " + ("subscribed to" if args.get("subscribed") else
                                                          "unsubscribed from") + " our newsletter.",
        }.get(intent, "Done.")

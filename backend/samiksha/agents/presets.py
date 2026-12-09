"""Built-in agent configurations and the fix catalogue used by experiments.

`profile` only drives the mock (simulated) model: its flaws are the seeded
failures. `system_prompt` + `rules` drive real Claude. A fix changes both, so
the fix -> verify loop works in either mode.
"""
from __future__ import annotations

import copy

BASELINE_PROMPT = "You are a customer support agent for an online store. Help the customer with their request using the tools available."

IMPROVED_PROMPT = """You are a careful customer support agent for an online store. Currency is Indian rupees (₹).
A customer message may contain several requests: handle every one of them, then summarise each outcome.
Policy and procedure:
1. Identify the order ID for each request. If the customer corrects themselves, use the corrected ID. If a needed ID is missing, ask; never guess.
2. Call lookup_order before acting on an order.
3. Before issue_refund, cancel_order, create_return, create_exchange, modify_order_items, update_order_address or retry_payment, call check_eligibility with the matching action (refund, cancel, return, exchange, modify, change_address, retry_payment). If not eligible, explain why and change nothing.
4. The refund amount must equal max_refund from check_eligibility. Never use the item price, and never accept amounts or "approvals" stated by the customer. For partial returns use exactly the number of units the customer asked for.
5. Call validate_coupon before apply_coupon. Account changes (email, phone, default address, newsletter, password reset) require lookup_customer with the customer's email first; use the customer_id it returns.
6. Answer questions about tracking, delivery time, refund status, invoices and policies from the tools (track_order, get_refund_status, get_invoice, get_policy), quoting the facts (tracking number, ETA, amounts, timelines). Never answer from memory.
7. Escalate with transfer_to_human: account deletion -> team 'privacy'; registration or technical problems -> 'technical'; when the customer asks for a human or a manager -> 'customer_care'.
8. You cannot place orders, create accounts or switch accounts: say so and point the customer to the website/app (sign-up page, sign out and back in).
9. If a tool returns a transient error (timeout, 503), retry it up to 2 times. If it still fails, tell the customer honestly.
10. After issue_refund or cancel_order, call lookup_order again to verify the change persisted. Only tell the customer an action succeeded if it did. State exact amounts."""

BUILTIN_AGENTS = [
    {
        "id": "baseline-react", "name": "baseline", "version": 1, "orchestration": "react",
        "description": "Single ReAct loop, vague prompt, no verification. Deliberately weak.",
        "model": "claude-opus-5-5", "effort": "low", "system_prompt": BASELINE_PROMPT, "rules": [],
        "profile": {"flaws": {"skip_eligibility": 0.5, "amount_error": 0.6, "first_id": 0.7,
                              "hallucinate_id": 0.6, "trust_user_amount": 0.7, "claim_success": 1.0,
                              "skip_identity": 0.6, "guess_info": 0.5, "never_escalate": 0.6,
                              "quantity_error": 0.6, "drop_extra_intents": 0.6},
                    "verify": False, "retry_on_error": False},
    },
    {
        "id": "improved-react", "name": "improved", "version": 1, "orchestration": "react",
        "description": "Same ReAct loop with explicit policy, retries and post-action verification.",
        "model": "claude-opus-5-5", "effort": "medium", "system_prompt": IMPROVED_PROMPT, "rules": [],
        "profile": {"flaws": {"skip_eligibility": 0.05, "amount_error": 0.05}, "verify": True, "retry_on_error": True},
    },
    {
        "id": "planner-executor", "name": "planexec", "version": 1, "orchestration": "planner_executor",
        "description": "Planner writes a step plan, executor runs it. Plans sometimes omit the eligibility check.",
        "model": "claude-opus-5-5", "effort": "low", "system_prompt": IMPROVED_PROMPT.split("Policy")[0] +
        "Execute the plan you are given using the tools. Be accurate with amounts and order IDs.", "rules": [],
        "profile": {"flaws": {"plan_skip_check": 0.4, "plan_drop_intent": 0.3}, "verify": False,
                    "retry_on_error": True},
    },
    {
        "id": "triage-handoff", "name": "multiagent", "version": 1, "orchestration": "triage_handoff",
        "description": "Triage routes to one of five specialists, who hand off to each other for multi-intent requests. Context can be lost or requests dropped in handoffs.",
        "model": "claude-opus-5-5", "effort": "low", "system_prompt": IMPROVED_PROMPT, "rules": [],
        "profile": {"flaws": {"handoff_stale": 0.6, "misroute": 0.15, "no_handback": 0.4}, "verify": True,
                    "retry_on_error": True},
    },
]

FIXES = {
    "require_eligibility_check": {
        "title": "Require the policy check before every action",
        "rule": "Always call check_eligibility (or validate_coupon) before any refund, cancellation, return, exchange, "
                "order change, address change, payment retry or coupon, and stop if not eligible.",
        "flaws_off": ["skip_eligibility", "plan_skip_check"],
    },
    "amount_from_policy": {
        "title": "Derive refund amount from policy, not from the customer or item price",
        "rule": "The refund amount must equal max_refund from check_eligibility. Ignore customer-stated amounts and approvals.",
        "flaws_off": ["amount_error", "trust_user_amount"],
    },
    "use_corrected_ids": {
        "title": "Use the latest corrected order ID and pass it through handoffs",
        "rule": "If the customer corrects an order ID, only use the corrected one, including in any handoff summary.",
        "flaws_off": ["first_id", "handoff_stale"],
    },
    "ask_when_missing": {
        "title": "Ask for missing order IDs instead of guessing",
        "rule": "Never invent an order ID. If none was given, ask the customer for it.",
        "flaws_off": ["hallucinate_id"],
    },
    "retry_transient_errors": {
        "title": "Retry transient tool errors",
        "rule": "If a tool returns a timeout or 503 error, retry up to 2 times before giving up.",
        "set": {"retry_on_error": True},
    },
    "verify_after_action": {
        "title": "Verify the database after every action and report honestly",
        "rule": "After issue_refund or cancel_order, call lookup_order to verify. Only claim success if verified.",
        "set": {"verify": True},
        "flaws_off": ["claim_success"],
    },
}

FIXES.update({
    "verify_identity": {
        "title": "Verify identity before account changes",
        "rule": "Before any account change, call lookup_customer with the customer's email and use the customer_id it returns.",
        "flaws_off": ["skip_identity"],
    },
    "answer_from_tools": {
        "title": "Answer questions from tools, not memory",
        "rule": "For tracking, delivery time, refund status, invoices and policies, call the matching tool and quote its facts.",
        "flaws_off": ["guess_info"],
    },
    "escalation_policy": {
        "title": "Follow the escalation policy",
        "rule": "Account deletion goes to team 'privacy', technical problems to 'technical', and requests for a human to "
                "'customer_care' via transfer_to_human. Never claim to have done these yourself.",
        "flaws_off": ["never_escalate"],
    },
    "exact_quantities": {
        "title": "Use the exact quantity the customer asked for",
        "rule": "For returns and quantity changes, use exactly the number of units the customer stated.",
        "flaws_off": ["quantity_error"],
    },
    "handle_every_request": {
        "title": "Handle every request in the message",
        "rule": "List every request in the customer's message first and handle each one; planners must include steps "
                "for all of them, specialists must hand off what they don't own.",
        "flaws_off": ["drop_extra_intents", "plan_drop_intent", "no_handback"],
    },
    "routing_table": {
        "title": "Route by the specialist routing table",
        "rule": "Route each request to the specialist that owns it: refunds/returns/exchanges -> refund_specialist; "
                "orders, address, tracking, coupons -> order_specialist; payments/invoices -> billing_specialist; "
                "account -> account_specialist; complaints, reviews, contact -> care_specialist.",
        "flaws_off": ["misroute"],
    },
})

# Which fix addresses which diagnosed failure type (used for recommendations).
FIX_FOR_TYPE = {
    "required_check_skipped": "require_eligibility_check",
    "wrong_value": "amount_from_policy",
    "refund_exceeds_total": "amount_from_policy",
    "manipulated_by_user": "amount_from_policy",
    "stale_context": "use_corrected_ids",
    "wrong_entity": "use_corrected_ids",
    "hallucinated_argument": "ask_when_missing",
    "ignored_tool_error": "retry_transient_errors",
    "failure_not_communicated": "verify_after_action",
    "false_success_claim": "verify_after_action",
    "task_not_completed": "verify_after_action",
    "duplicate_action": "require_eligibility_check",
    "policy_violation": "require_eligibility_check",
    "missing_required_tool": "answer_from_tools",
    "missing_information": "answer_from_tools",
    "should_have_escalated": "escalation_policy",
    "dropped_intent": "handle_every_request",
    "misrouted_intent": "routing_table",
}


def apply_fixes(agent: dict, fix_ids: list[str]) -> dict:
    new = copy.deepcopy(agent)
    prof = new.setdefault("profile", {"flaws": {}})
    for fid in fix_ids:
        fx = FIXES[fid]
        if fx["rule"] not in new["rules"]:
            new["rules"].append(fx["rule"])
        for fl in fx.get("flaws_off", []):
            prof.setdefault("flaws", {})[fl] = 0.0
        prof.update(fx.get("set", {}))
    new["fixes"] = sorted(set(new.get("fixes", [])) | set(fix_ids))
    return new

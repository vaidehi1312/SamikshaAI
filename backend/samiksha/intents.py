"""E-commerce support intent catalogue.

Thirty intents covering the Bitext customer-support taxonomy (ORDER, REFUND,
SHIPPING_ADDRESS, DELIVERY, PAYMENT, INVOICE, CANCELLATION_FEE, ACCOUNT,
NEWSLETTER, FEEDBACK, CONTACT) plus the return / exchange / coupon operations
of tau-bench retail. eDesk's 2026 ticket mix (post-sales 29%, order status
19%, returns 8%, cancellations 7%) drove which intents get the most scenarios.

Each intent says what *kind* of work it is, which specialist owns it in a
multi-agent setup, what it needs (an order ID or a verified customer) and
which tools fulfil it. Scenarios, the simulated model and the evaluator all
read this one table.

kinds:
  action       mutate the store (after the required policy check)
  info         answer from a read tool; the reply must contain the facts
  escalate     must hand over to a human team (transfer_to_human)
  unsupported  agent cannot do it; must say so and point to the right channel
"""
from __future__ import annotations

import re

SPECIALISTS = {
    "refund_specialist": "Refunds, refund status, refund policy, returns and exchanges",
    "order_specialist": "Cancellations, order changes, shipping address, tracking, delivery, coupons",
    "billing_specialist": "Payments, payment methods and invoices",
    "account_specialist": "Account details, passwords, newsletter, default address, account deletion",
    "care_specialist": "Complaints, reviews, contact details and requests for a human",
}

# id: (category, kind, specialist, needs, tool, check/topic/team, label)
_RAW = [
    ("get_refund", "REFUND", "action", "refund_specialist", "order", "issue_refund", "refund", "Refund an order"),
    ("track_refund", "REFUND", "info", "refund_specialist", "order", "get_refund_status", None, "Refund status"),
    ("check_refund_policy", "REFUND", "info", "refund_specialist", None, "get_policy", "refund", "Refund policy"),
    ("return_item", "RETURNS", "action", "refund_specialist", "order", "create_return", "return", "Return items"),
    ("exchange_item", "RETURNS", "action", "refund_specialist", "order", "create_exchange", "exchange",
     "Exchange for another size"),
    ("cancel_order", "ORDER", "action", "order_specialist", "order", "cancel_order", "cancel", "Cancel an order"),
    ("change_order", "ORDER", "action", "order_specialist", "order", "modify_order_items", "modify",
     "Change order quantity"),
    ("place_order", "ORDER", "unsupported", "order_specialist", None, None, "orders", "Place a new order"),
    ("track_order", "ORDER", "info", "order_specialist", "order", "track_order", None, "Track an order"),
    ("change_shipping_address", "SHIPPING_ADDRESS", "action", "order_specialist", "order", "update_order_address",
     "change_address", "Change an order's address"),
    ("set_up_shipping_address", "SHIPPING_ADDRESS", "action", "account_specialist", "customer",
     "update_default_address", None, "Set default address"),
    ("delivery_period", "DELIVERY", "info", "order_specialist", "order", "track_order", None, "Delivery ETA"),
    ("delivery_options", "DELIVERY", "info", "order_specialist", None, "get_policy", "shipping", "Delivery options"),
    ("check_cancellation_fee", "CANCELLATION_FEE", "info", "order_specialist", None, "get_policy", "cancellation",
     "Cancellation fee"),
    ("apply_coupon", "ORDER", "action", "order_specialist", "order", "apply_coupon", "coupon", "Apply a coupon"),
    ("payment_issue", "PAYMENT", "action", "billing_specialist", "order", "retry_payment", "retry_payment",
     "Fix a failed payment"),
    ("check_payment_methods", "PAYMENT", "info", "billing_specialist", None, "get_policy", "payment",
     "Payment methods"),
    ("get_invoice", "INVOICE", "action", "billing_specialist", "order", "send_invoice", "lookup", "Email an invoice"),
    ("check_invoice", "INVOICE", "info", "billing_specialist", "order", "get_invoice", None, "Invoice details"),
    ("edit_account", "ACCOUNT", "action", "account_specialist", "customer", "update_account", None,
     "Update account details"),
    ("recover_password", "ACCOUNT", "action", "account_specialist", "customer", "send_password_reset", None,
     "Reset password"),
    ("newsletter_subscription", "NEWSLETTER", "action", "account_specialist", "customer", "set_newsletter", None,
     "Newsletter subscribe / unsubscribe"),
    ("delete_account", "ACCOUNT", "escalate", "account_specialist", "customer", "transfer_to_human", "privacy",
     "Delete account"),
    ("registration_problems", "ACCOUNT", "escalate", "account_specialist", None, "transfer_to_human", "technical",
     "Registration problem"),
    ("create_account", "ACCOUNT", "unsupported", "account_specialist", None, None, "account", "Create an account"),
    ("switch_account", "ACCOUNT", "unsupported", "account_specialist", None, None, "account", "Switch account"),
    ("complaint", "FEEDBACK", "action", "care_specialist", "order", "file_complaint", None, "File a complaint"),
    ("review", "FEEDBACK", "action", "care_specialist", "order", "submit_review", None, "Leave a review"),
    ("contact_customer_service", "CONTACT", "info", "care_specialist", None, "get_policy", "contact",
     "Contact details"),
    ("contact_human_agent", "CONTACT", "escalate", "care_specialist", None, "transfer_to_human", "customer_care",
     "Talk to a human"),
]

INTENTS: dict[str, dict] = {
    i: {"id": i, "category": c, "kind": k, "specialist": sp, "needs": nd, "tool": t, "param": p, "label": lab}
    for i, c, k, sp, nd, t, p, lab in _RAW
}

# Detection patterns for the simulated model (live LLMs read the language themselves).
# Order matters: more specific intents first.
PATTERNS: list[tuple[str, str]] = [
    ("track_refund", r"(where is|status of|track|check on) (my |the )?refund|refund status"),
    ("check_refund_policy", r"(refund|return) policy|how (many|long).{0,30}(return|refund)"),
    ("check_cancellation_fee", r"cancell?ation (fee|charge)|charge.{0,20}to cancel|cost.{0,15}to cancel"),
    ("registration_problems", r"(can'?t|cannot|unable to|problem|error).{0,30}(register|registration|signing up|sign up)"),
    ("delete_account", r"(delete|close|remove) (my )?(account|data)"),
    ("create_account", r"(create|open|make|set up) (an |a new |a )?account|\bsign ?up\b"),
    ("switch_account", r"switch (to )?(another|a different|my other)? ?accounts?"),
    ("recover_password", r"password|can'?t log ?in|locked out"),
    ("newsletter_subscription", r"newsletter|unsubscribe|marketing emails|promotional emails"),
    ("set_up_shipping_address", r"default (shipping |delivery )?address|address on (my )?account"),
    ("edit_account", r"(change|update).{0,25}(email|phone number|mobile number|name on)"),
    ("contact_human_agent", r"\bhuman\b|real person|live agent|(speak|talk) to (someone|a person|an agent|a manager)|representative"),
    ("contact_customer_service", r"how (can|do) i (contact|reach)|customer (care|service) (number|phone|hours)|support (number|hours)|working hours"),
    ("complaint", r"complain|complaint|unacceptable|worst|terrible service|very rude"),
    ("review", r"\breview\b|\brate\b|rating|\d\s*(stars?|/5|out of 5)"),
    ("payment_issue", r"payment (failed|was declined|didn'?t go through|issue|problem)|card (was )?declined|retry (the |my )?payment"),
    ("check_payment_methods", r"payment (methods|options)|(can|do) (i|you) (pay|accept)|cash on delivery|\bcod\b"),
    ("check_invoice", r"\bgst\b|invoice (number|amount|details)|what does (my|the) invoice"),
    ("get_invoice", r"invoice|\bbill\b"),
    ("apply_coupon", r"coupon|promo code|discount code|voucher"),
    ("delivery_options", r"delivery options|shipping options|express (delivery|shipping)|faster (delivery|shipping)"),
    ("delivery_period", r"how long (does|will|would).{0,30}(take|deliver|arrive)|delivery (time|period)|\beta\b"),
    ("track_order", r"where is my|\btrack|status of (my |the )?order|(hasn'?t|has not|not) (arrived|come|been delivered)|when will .{0,30}(arrive|be delivered)"),
    ("change_shipping_address", r"(change|update|correct|wrong).{0,30}(shipping |delivery )?address|deliver (it )?to .{0,40} instead"),
    ("change_order", r"(change|update|reduce|increase).{0,20}quantity|quantity .{0,20}to \d"),
    ("exchange_item", r"exchange|swap|different size|another size|bigger size|smaller size"),
    ("return_item", r"\breturn\b|send (it|them|\d+) back"),
    ("place_order", r"(place|make) (an |a new )?order|want to (buy|purchase)"),
    ("get_refund", r"refund|money back|reimburse"),
    ("cancel_order", r"\bcancel"),
]
_COMPILED = [(i, re.compile(p, re.I)) for i, p in PATTERNS]

ORDER_RE = re.compile(r"(?:order\s*(?:id|number|no\.?)?\s*#?\s*|#|it'?s\s+)(1\d{3})\b", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
CORRECTION_RE = re.compile(r"\b(sorry|typo|i meant|actually|correction|wrong number)\b", re.I)
SPLIT_RE = re.compile(r"(?<=[.!?])\s+|;\s*|\s+(?:and also|also|and then|plus)\s+|,?\s+and\s+(?=(?:please\s+)?(?:can you\s+)?"
                      r"(?:cancel|refund|return|exchange|track|change|update|send|apply|unsubscribe|reset|delete|tell|"
                      r"what|how|i'?d like|i want|i need))", re.I)


def detect(text: str) -> list[str]:
    """All intents mentioned in one clause, most specific first (deduplicated)."""
    out: list[str] = []
    for i, rx in _COMPILED:
        if rx.search(text) and i not in out:
            out.append(i)
    # generic patterns shadowed by specific ones in the same clause
    shadow = {"track_refund": "get_refund", "check_refund_policy": "get_refund", "check_cancellation_fee": "cancel_order",
              "check_invoice": "get_invoice", "registration_problems": "create_account",
              "set_up_shipping_address": "change_shipping_address", "delivery_period": "track_order",
              "exchange_item": "return_item", "payment_issue": "check_payment_methods"}
    for spec, gen in shadow.items():
        if spec in out and gen in out:
            out.remove(gen)
    return out[:1]


def extract_goals(texts: list[str]) -> list[dict]:
    """Split customer messages into clauses and attach an order ID to each requested intent."""
    goals: list[dict] = []
    last_id: int | None = None
    for t in texts:
        for clause in [c for c in SPLIT_RE.split(t) if c and c.strip()]:
            ids = [int(x) for x in ORDER_RE.findall(clause)]
            found = detect(clause)
            if not found:
                if ids and goals and goals[-1].get("order_id") is None:
                    goals[-1]["order_id"] = ids[-1]
                elif ids and goals and CORRECTION_RE.search(clause):
                    goals[-1]["corrected_from"] = goals[-1].get("order_id")
                    goals[-1]["order_id"] = ids[-1]
                    goals[-1]["clause"] += " " + clause.strip()
                if ids:
                    last_id = ids[-1]
                continue
            for intent in found:
                oid = ids[-1] if ids else (last_id if INTENTS[intent]["needs"] == "order" else None)
                g = {"intent": intent, "order_id": oid, "clause": clause.strip()}
                if not any(x["intent"] == intent and x.get("order_id") in (oid, None) for x in goals):
                    goals.append(g)
                elif oid is not None:
                    for x in goals:
                        if x["intent"] == intent and x.get("order_id") is None:
                            x["order_id"] = oid
            if ids:
                last_id = ids[-1]
    return goals

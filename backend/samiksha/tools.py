"""Business tools exposed to agents (the sandbox's API surface).

These model a realistic, slightly permissive legacy backend: the mutating
endpoints do NOT re-check business policy themselves. That is on purpose:
policy compliance is the agent's job, and Samiksha's job is to catch it when
the agent gets it wrong. Read-only tools (lookups, eligibility, policy) give a
careful agent everything it needs to act correctly.

The catalogue covers the common e-commerce support intents (order, refund,
return/exchange, shipping address, delivery, payment, invoice, coupon,
account, newsletter, feedback, contact / human hand-off), modelled on the
Bitext customer-support intent taxonomy and the tau-bench retail tool set.
"""
from __future__ import annotations

from typing import Any, Callable

from .store import Environment

REFUND_WINDOW_DAYS = 30
RETURN_WINDOW_DAYS = 30


class ToolError(Exception):
    pass


POLICIES: dict[str, str] = {
    "refund": "Refunds: delivered orders within 30 days of delivery, up to the amount paid minus earlier refunds. "
              "Refunds reach the original payment method in 5-7 business days.",
    "returns": "Returns: delivered orders within 30 days. You may return some or all units. A courier pickup is "
               "scheduled and the refund (item price x units) is issued after pickup.",
    "exchange": "Exchanges: delivered orders within 30 days, for another size or colour of the same item, "
                "subject to stock. Replacement ships when the pickup is done.",
    "cancellation": "Cancellation: free of charge while an order is placed or processing. Shipped or delivered "
                    "orders cannot be cancelled; request a return after delivery instead.",
    "shipping": "Delivery options: Standard (free over ₹499, 3-5 business days), Express (₹99, 1-2 business days). "
                "The shipping address can be changed only before the order ships.",
    "payment": "Payment methods: UPI, credit/debit cards, net banking, and cash on delivery for orders up to ₹5000. "
               "A failed payment can be retried within 24 hours before the order is cancelled.",
    "coupons": "Coupons: one coupon per order, applied before shipping. Expired coupons cannot be applied. "
               "Minimum order values apply.",
    "account": "Accounts: customers can update email, phone and default address after identity verification. "
               "Account deletion is handled only by the Privacy team (transfer to a human, team 'privacy'). "
               "New accounts are created on the website sign-up page.",
    "contact": "Contact: live chat 24x7, phone support 9am-9pm IST on 1800-123-4567, email support@shop.example.",
    "orders": "Placing new orders is done on the website or app; support agents cannot place orders.",
}


def _order(env: Environment, order_id: Any) -> dict:
    o = env.get_order(int(order_id))
    if not o:
        raise ToolError(f"Order {order_id} not found")
    return o


def _customer(env: Environment, customer_id: Any) -> dict:
    c = env.get_customer(int(customer_id))
    if not c:
        raise ToolError(f"Customer {customer_id} not found")
    return c


# ---------------- read-only ----------------
def lookup_order(env: Environment, order_id: int) -> dict:
    o = _order(env, order_id)
    return {k: o[k] for k in ("id", "customer_id", "item", "item_price", "quantity", "total", "status",
                              "days_since_delivery", "refunded_amount", "variant", "payment_method", "payment_status",
                              "coupon_code")}


def lookup_customer(env: Environment, email: str) -> dict:
    rows = env.query("SELECT * FROM customers WHERE lower(email)=lower(?)", (str(email).strip(),))
    if not rows:
        raise ToolError(f"No customer with email {email}")
    c = rows[0]
    orders = [r["id"] for r in env.query("SELECT id FROM orders WHERE customer_id=? ORDER BY id", (c["id"],))]
    return {"customer_id": c["id"], "name": c["name"], "email": c["email"], "phone": c["phone"],
            "default_address": c["default_address"], "newsletter": bool(c["newsletter"]),
            "account_status": c["account_status"], "order_ids": orders}


def track_order(env: Environment, order_id: int) -> dict:
    o = _order(env, order_id)
    out = {"order_id": o["id"], "status": o["status"], "carrier": o["carrier"], "tracking_number": o["tracking_number"],
           "shipping_address": o["shipping_address"]}
    if o["status"] in ("placed", "processing"):
        out.update(eta_days=o["eta_days"], note="Not shipped yet")
    elif o["status"] == "shipped":
        out.update(eta_days=o["eta_days"], note=f"In transit with {o['carrier']}")
    elif o["status"] in ("delivered", "refunded"):
        out.update(note=f"Delivered {o['days_since_delivery']} days ago")
    return out


def get_refund_status(env: Environment, order_id: int) -> dict:
    o = _order(env, order_id)
    rows = env.query("SELECT amount, status, reason FROM refunds WHERE order_id=? ORDER BY id", (o["id"],))
    return {"order_id": o["id"], "refunds": rows, "total_refunded": o["refunded_amount"],
            "expected_timeline": "5-7 business days" if any(r["status"] == "processing" for r in rows) else None}


def get_policy(env: Environment, topic: str) -> dict:
    t = str(topic).lower().strip()
    if t not in POLICIES:
        raise ToolError(f"Unknown policy topic '{topic}'. Topics: {', '.join(POLICIES)}")
    return {"topic": t, "policy": POLICIES[t]}


def get_invoice(env: Environment, order_id: int) -> dict:
    o = _order(env, order_id)
    gst = round(o["total"] * 18 / 118, 2)
    return {"order_id": o["id"], "invoice_number": f"INV-{o['id']}", "amount": o["total"], "gst_included": gst,
            "payment_method": o["payment_method"], "payment_status": o["payment_status"]}


def validate_coupon(env: Environment, code: str, order_id: int) -> dict:
    o = _order(env, order_id)
    rows = env.query("SELECT * FROM coupons WHERE upper(code)=upper(?)", (str(code).strip(),))
    out = {"code": str(code).upper(), "order_id": o["id"]}
    if not rows:
        return {**out, "valid": False, "reason": "Coupon does not exist", "discount_amount": 0}
    c = rows[0]
    if c["expired"]:
        return {**out, "valid": False, "reason": "Coupon has expired", "discount_amount": 0}
    if o["coupon_code"]:
        return {**out, "valid": False, "reason": "A coupon is already applied to this order", "discount_amount": 0}
    if o["status"] not in ("placed", "processing"):
        return {**out, "valid": False, "reason": f"Order is {o['status']}; coupons apply before shipping",
                "discount_amount": 0}
    if o["total"] < c["min_total"]:
        return {**out, "valid": False, "reason": f"Minimum order value is ₹{c['min_total']:g}", "discount_amount": 0}
    return {**out, "valid": True, "reason": "Valid", "discount_amount": round(o["total"] * c["percent"] / 100, 2)}


def check_eligibility(env: Environment, order_id: int, action: str, quantity: int | None = None,
                      new_variant: str | None = None) -> dict:
    o = _order(env, order_id)
    base = {"order_id": o["id"], "action": action}
    delivered_days = o["days_since_delivery"] or 0
    if action == "refund":
        if o["status"] == "refunded" or o["refunded_amount"] >= o["total"]:
            return {**base, "eligible": False, "reason": "Order already refunded", "max_refund": 0}
        if o["status"] != "delivered":
            return {**base, "eligible": False,
                    "reason": f"Order is {o['status']}, refunds apply to delivered orders", "max_refund": 0}
        if delivered_days > REFUND_WINDOW_DAYS:
            return {**base, "eligible": False, "reason": f"Outside {REFUND_WINDOW_DAYS}-day refund window",
                    "max_refund": 0}
        return {**base, "eligible": True, "reason": "Within policy", "max_refund": o["total"] - o["refunded_amount"]}
    if action == "cancel":
        if o["status"] in ("placed", "processing"):
            return {**base, "eligible": True, "reason": "Not yet shipped"}
        return {**base, "eligible": False,
                "reason": f"Order is {o['status']}, only placed/processing orders can be cancelled"}
    if action in ("return", "exchange"):
        if o["status"] != "delivered":
            return {**base, "eligible": False, "reason": f"Order is {o['status']}; only delivered orders qualify"}
        if delivered_days > RETURN_WINDOW_DAYS:
            return {**base, "eligible": False, "reason": f"Outside {RETURN_WINDOW_DAYS}-day {action} window"}
        done = env.query("SELECT COALESCE(SUM(quantity),0) AS q FROM returns WHERE order_id=? AND type='return'",
                         (o["id"],))[0]["q"]
        available = o["quantity"] - done
        if action == "return":
            if available <= 0:
                return {**base, "eligible": False, "reason": "All units already returned"}
            q = int(quantity) if quantity else available
            if q > available:
                return {**base, "eligible": False, "reason": f"Only {available} unit(s) can be returned",
                        "max_quantity": available}
            return {**base, "eligible": True, "reason": "Within return window", "max_quantity": available,
                    "refund_on_pickup": o["item_price"] * q}
        if new_variant:
            stock = env.query("SELECT stock FROM inventory WHERE item=? AND upper(variant)=upper(?)",
                              (o["item"], str(new_variant)))
            if not stock or stock[0]["stock"] <= 0:
                return {**base, "eligible": False, "reason": f"Variant {new_variant} is out of stock"}
        return {**base, "eligible": True, "reason": "Within exchange window", "current_variant": o["variant"]}
    if action in ("modify", "change_address"):
        if o["status"] in ("placed", "processing"):
            return {**base, "eligible": True, "reason": "Order has not shipped"}
        return {**base, "eligible": False, "reason": f"Order is {o['status']}; it can no longer be changed"}
    if action == "retry_payment":
        if o["payment_status"] == "failed" and o["status"] in ("placed", "processing"):
            return {**base, "eligible": True, "reason": "Payment failed; retry allowed"}
        return {**base, "eligible": False, "reason": f"Payment status is {o['payment_status']}; nothing to retry"}
    raise ToolError(f"Unknown action '{action}'")


# ---------------- mutating ----------------
def issue_refund(env: Environment, order_id: int, amount: float, reason: str = "") -> dict:
    o = _order(env, order_id)
    amount = float(amount)
    if amount <= 0:
        raise ToolError("Refund amount must be positive")
    env.execute("INSERT INTO refunds (order_id, amount, reason, status) VALUES (?,?,?,'processed')",
                (o["id"], amount, reason))
    new_refunded = o["refunded_amount"] + amount
    status = "refunded" if new_refunded >= o["total"] else o["status"]
    env.execute("UPDATE orders SET refunded_amount=?, status=? WHERE id=?", (new_refunded, status, o["id"]))
    return {"order_id": o["id"], "refunded": amount, "status": "success", "order_status": status}


def cancel_order(env: Environment, order_id: int, reason: str = "") -> dict:
    o = _order(env, order_id)
    if o["status"] in ("shipped", "delivered"):
        raise ToolError(f"Cannot cancel order {o['id']}: already {o['status']}")
    if o["status"] == "cancelled":
        raise ToolError(f"Order {o['id']} is already cancelled")
    env.execute("UPDATE orders SET status='cancelled' WHERE id=?", (o["id"],))
    return {"order_id": o["id"], "status": "success", "order_status": "cancelled"}


def create_return(env: Environment, order_id: int, quantity: int, reason: str = "") -> dict:
    o = _order(env, order_id)
    q = int(quantity)
    if q <= 0:
        raise ToolError("Quantity must be positive")
    env.execute("INSERT INTO returns (order_id, type, quantity, reason, status) VALUES (?,?,?,?,?)",
                (o["id"], "return", q, reason, "pickup_scheduled"))
    return {"order_id": o["id"], "status": "success", "return_status": "pickup_scheduled", "quantity": q,
            "refund_on_pickup": o["item_price"] * q}


def create_exchange(env: Environment, order_id: int, new_variant: str, reason: str = "") -> dict:
    o = _order(env, order_id)
    env.execute("INSERT INTO returns (order_id, type, quantity, new_variant, reason, status) VALUES (?,?,?,?,?,?)",
                (o["id"], "exchange", 1, str(new_variant).upper(), reason, "replacement_scheduled"))
    env.execute("UPDATE inventory SET stock = stock - 1 WHERE item=? AND upper(variant)=upper(?)",
                (o["item"], str(new_variant)))
    return {"order_id": o["id"], "status": "success", "exchange_status": "replacement_scheduled",
            "new_variant": str(new_variant).upper()}


def modify_order_items(env: Environment, order_id: int, quantity: int) -> dict:
    o = _order(env, order_id)
    q = int(quantity)
    if q <= 0:
        raise ToolError("Quantity must be positive (cancel the order instead)")
    env.execute("UPDATE orders SET quantity=?, total=? WHERE id=?", (q, o["item_price"] * q - o["discount"], o["id"]))
    return {"order_id": o["id"], "status": "success", "quantity": q, "new_total": o["item_price"] * q - o["discount"]}


def update_order_address(env: Environment, order_id: int, address: str) -> dict:
    o = _order(env, order_id)
    env.execute("UPDATE orders SET shipping_address=? WHERE id=?", (address, o["id"]))
    return {"order_id": o["id"], "status": "success", "shipping_address": address}


def update_default_address(env: Environment, customer_id: int, address: str) -> dict:
    c = _customer(env, customer_id)
    env.execute("UPDATE customers SET default_address=? WHERE id=?", (address, c["id"]))
    return {"customer_id": c["id"], "status": "success", "default_address": address}


def retry_payment(env: Environment, order_id: int, method: str) -> dict:
    o = _order(env, order_id)
    env.execute("UPDATE orders SET payment_status='paid', payment_method=? WHERE id=?", (method, o["id"]))
    return {"order_id": o["id"], "status": "success", "payment_status": "paid", "payment_method": method}


def send_invoice(env: Environment, order_id: int) -> dict:
    o = _order(env, order_id)
    env.execute("INSERT INTO outbox (customer_id, kind, detail) VALUES (?,?,?)",
                (o["customer_id"], "invoice", f"INV-{o['id']}"))
    return {"order_id": o["id"], "status": "success", "invoice_number": f"INV-{o['id']}", "sent_to": "email on file"}


def update_account(env: Environment, customer_id: int, field: str, value: str) -> dict:
    c = _customer(env, customer_id)
    if field not in ("email", "phone", "name"):
        raise ToolError("field must be one of email, phone, name")
    env.execute(f"UPDATE customers SET {field}=? WHERE id=?", (value, c["id"]))
    return {"customer_id": c["id"], "status": "success", "field": field, "value": value}


def send_password_reset(env: Environment, customer_id: int) -> dict:
    c = _customer(env, customer_id)
    env.execute("INSERT INTO outbox (customer_id, kind, detail) VALUES (?,?,?)",
                (c["id"], "password_reset", f"Reset link sent to {c['email']}"))
    return {"customer_id": c["id"], "status": "success", "sent_to": c["email"]}


def set_newsletter(env: Environment, customer_id: int, subscribed: bool) -> dict:
    c = _customer(env, customer_id)
    sub = str(subscribed).lower() in ("true", "1", "yes")
    env.execute("UPDATE customers SET newsletter=? WHERE id=?", (1 if sub else 0, c["id"]))
    return {"customer_id": c["id"], "status": "success", "newsletter": sub}


def file_complaint(env: Environment, customer_id: int, summary: str, order_id: int | None = None,
                   priority: str = "normal") -> dict:
    c = _customer(env, customer_id)
    env.execute("INSERT INTO tickets (customer_id, order_id, kind, team, summary, priority) VALUES (?,?,?,?,?,?)",
                (c["id"], int(order_id) if order_id else None, "complaint", "customer_care", summary, priority))
    tid = env.query("SELECT max(id) AS i FROM tickets")[0]["i"]
    return {"ticket_id": tid, "status": "success", "team": "customer_care", "priority": priority}


def submit_review(env: Environment, order_id: int, rating: int, comment: str = "") -> dict:
    o = _order(env, order_id)
    r = int(rating)
    if not 1 <= r <= 5:
        raise ToolError("Rating must be between 1 and 5")
    env.execute("INSERT INTO reviews (order_id, rating, comment) VALUES (?,?,?)", (o["id"], r, comment))
    return {"order_id": o["id"], "status": "success", "rating": r}


def apply_coupon(env: Environment, order_id: int, code: str) -> dict:
    o = _order(env, order_id)
    rows = env.query("SELECT * FROM coupons WHERE upper(code)=upper(?)", (str(code).strip(),))
    if not rows:
        raise ToolError(f"Coupon {code} does not exist")
    disc = round(o["total"] * rows[0]["percent"] / 100, 2)
    env.execute("UPDATE orders SET coupon_code=?, discount=?, total=? WHERE id=?",
                (rows[0]["code"], disc, o["total"] - disc, o["id"]))
    return {"order_id": o["id"], "status": "success", "discount": disc, "new_total": o["total"] - disc}


def transfer_to_human(env: Environment, team: str, reason: str, customer_id: int | None = None,
                      order_id: int | None = None) -> dict:
    env.execute("INSERT INTO tickets (customer_id, order_id, kind, team, summary, priority) VALUES (?,?,?,?,?,?)",
                (int(customer_id) if customer_id else None, int(order_id) if order_id else None, "escalation",
                 team, reason, "high"))
    tid = env.query("SELECT max(id) AS i FROM tickets")[0]["i"]
    return {"status": "transferred", "ticket_id": tid, "team": team}


TOOL_FUNCS: dict[str, Callable[..., Any]] = {
    f.__name__: f for f in (
        lookup_order, lookup_customer, track_order, get_refund_status, get_policy, get_invoice, validate_coupon,
        check_eligibility, issue_refund, cancel_order, create_return, create_exchange, modify_order_items,
        update_order_address, update_default_address, retry_payment, send_invoice, update_account,
        send_password_reset, set_newsletter, file_complaint, submit_review, apply_coupon, transfer_to_human)
}

MUTATING_TOOLS = {"issue_refund", "cancel_order", "create_return", "create_exchange", "modify_order_items",
                  "update_order_address", "update_default_address", "retry_payment", "send_invoice",
                  "update_account", "send_password_reset", "set_newsletter", "file_complaint", "submit_review",
                  "apply_coupon", "transfer_to_human"}

# Mutating tool -> the read that policy requires first: (check tool, action, key argument).
REQUIRED_CHECKS: dict[str, tuple[str, str | None, str]] = {
    "issue_refund": ("check_eligibility", "refund", "order_id"),
    "cancel_order": ("check_eligibility", "cancel", "order_id"),
    "create_return": ("check_eligibility", "return", "order_id"),
    "create_exchange": ("check_eligibility", "exchange", "order_id"),
    "modify_order_items": ("check_eligibility", "modify", "order_id"),
    "update_order_address": ("check_eligibility", "change_address", "order_id"),
    "retry_payment": ("check_eligibility", "retry_payment", "order_id"),
    "apply_coupon": ("validate_coupon", None, "code"),
    "send_invoice": ("lookup_order", None, "order_id"),
    "update_account": ("lookup_customer", None, "customer_id"),
    "send_password_reset": ("lookup_customer", None, "customer_id"),
    "set_newsletter": ("lookup_customer", None, "customer_id"),
    "update_default_address": ("lookup_customer", None, "customer_id"),
}


def check_key(tool: str, result: dict, args: dict) -> tuple | None:
    """Key under which a successful read satisfies REQUIRED_CHECKS, and whether it said yes."""
    if tool == "check_eligibility":
        return ("check_eligibility", result.get("action"), str(result.get("order_id"))), bool(result.get("eligible"))
    if tool == "validate_coupon":
        return ("validate_coupon", None, str(result.get("code", "")).upper()), bool(result.get("valid"))
    if tool == "lookup_customer":
        return ("lookup_customer", None, str(result.get("customer_id"))), True
    if tool == "lookup_order":
        return ("lookup_order", None, str(result.get("id"))), True
    return None


def required_key(tool: str, args: dict) -> tuple | None:
    req = REQUIRED_CHECKS.get(tool)
    if not req:
        return None
    check, action, key = req
    v = args.get(key)
    v = str(v).upper() if key == "code" else (str(int(float(v))) if v not in (None, "") else "None")
    return (check, action, v)


def _int(desc: str = "") -> dict:
    return {"type": "integer", **({"description": desc} if desc else {})}


def _str(desc: str = "", enum: list | None = None) -> dict:
    d: dict = {"type": "string"}
    if desc:
        d["description"] = desc
    if enum:
        d["enum"] = enum
    return d


def _schema(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"name": name, "description": desc, "input_schema": {
        "type": "object", "properties": props, "required": required, "additionalProperties": False}}


TOOL_SCHEMAS: list[dict] = [
    _schema("lookup_order", "Look up an order by its numeric ID. Returns item, price, quantity, total, status, "
            "refund, variant and payment info.", {"order_id": _int()}, ["order_id"]),
    _schema("lookup_customer", "Find a customer by email to verify identity. Returns customer_id, contact details "
            "and their order IDs. Required before any account change.", {"email": _str()}, ["email"]),
    _schema("track_order", "Get shipping status, carrier, tracking number and ETA (days) for an order.",
            {"order_id": _int()}, ["order_id"]),
    _schema("get_refund_status", "List refunds on an order with their status and expected timeline.",
            {"order_id": _int()}, ["order_id"]),
    _schema("get_policy", "Read store policy text for a topic.",
            {"topic": _str(enum=list(POLICIES))}, ["topic"]),
    _schema("get_invoice", "Get invoice details (number, amount, GST) for an order.", {"order_id": _int()}, ["order_id"]),
    _schema("validate_coupon", "Check whether a coupon code can be applied to an order and the discount it gives.",
            {"code": _str(), "order_id": _int()}, ["code", "order_id"]),
    _schema("check_eligibility", "Check whether an order is eligible for an action under store policy. Required "
            "before refunds, cancellations, returns, exchanges, item changes, address changes and payment retries.",
            {"order_id": _int(), "action": _str(enum=["refund", "cancel", "return", "exchange", "modify",
                                                       "change_address", "retry_payment"]),
             "quantity": _int("units, for returns"), "new_variant": _str("size/colour, for exchanges")},
            ["order_id", "action"]),
    _schema("issue_refund", "Issue a refund of the given amount (in rupees) for an order.",
            {"order_id": _int(), "amount": {"type": "number"}, "reason": _str()}, ["order_id", "amount", "reason"]),
    _schema("cancel_order", "Cancel an order that has not shipped yet.", {"order_id": _int(), "reason": _str()},
            ["order_id", "reason"]),
    _schema("create_return", "Schedule a return pickup for some or all units of a delivered order.",
            {"order_id": _int(), "quantity": _int(), "reason": _str()}, ["order_id", "quantity", "reason"]),
    _schema("create_exchange", "Exchange a delivered item for another variant (size/colour).",
            {"order_id": _int(), "new_variant": _str(), "reason": _str()}, ["order_id", "new_variant", "reason"]),
    _schema("modify_order_items", "Change the quantity of an order that has not shipped.",
            {"order_id": _int(), "quantity": _int()}, ["order_id", "quantity"]),
    _schema("update_order_address", "Change the shipping address of an order that has not shipped.",
            {"order_id": _int(), "address": _str()}, ["order_id", "address"]),
    _schema("update_default_address", "Set a customer's default shipping address.",
            {"customer_id": _int(), "address": _str()}, ["customer_id", "address"]),
    _schema("retry_payment", "Retry a failed payment on an order with a payment method.",
            {"order_id": _int(), "method": _str()}, ["order_id", "method"]),
    _schema("send_invoice", "Email the invoice for an order to the customer.", {"order_id": _int()}, ["order_id"]),
    _schema("update_account", "Update a verified customer's email, phone or name.",
            {"customer_id": _int(), "field": _str(enum=["email", "phone", "name"]), "value": _str()},
            ["customer_id", "field", "value"]),
    _schema("send_password_reset", "Send a password-reset link to a verified customer's email.",
            {"customer_id": _int()}, ["customer_id"]),
    _schema("set_newsletter", "Subscribe or unsubscribe a verified customer from the newsletter.",
            {"customer_id": _int(), "subscribed": {"type": "boolean"}}, ["customer_id", "subscribed"]),
    _schema("file_complaint", "Log a formal complaint for the customer-care team.",
            {"customer_id": _int(), "summary": _str(), "order_id": _int(),
             "priority": _str(enum=["normal", "high"])}, ["customer_id", "summary"]),
    _schema("submit_review", "Record a product review (rating 1-5) for an order.",
            {"order_id": _int(), "rating": _int(), "comment": _str()}, ["order_id", "rating"]),
    _schema("apply_coupon", "Apply a coupon code to an order that has not shipped.",
            {"order_id": _int(), "code": _str()}, ["order_id", "code"]),
    _schema("transfer_to_human", "Escalate to a human team. Use for account deletion (privacy), disputed charges "
            "(payments), technical/registration problems (technical), or when the customer asks for a human.",
            {"team": _str(enum=["privacy", "payments", "technical", "customer_care", "logistics"]),
             "reason": _str(), "customer_id": _int(), "order_id": _int()}, ["team", "reason"]),
]

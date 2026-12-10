"""Example EXTERNAL agent: a stand-in for "your own" support bot, running as its own service.

It shows the full integration a company would build:
  * receives each customer turn from Samiksha over HTTP (POST /chat)
  * calls the sandboxed store tools Samiksha hands it (plain HTTP, or MCP with TOOL_MODE=mcp)
  * reports its internal steps as OpenTelemetry spans (OTLP/HTTP JSON), so Samiksha can blame the
    right component of this two-agent system: shopbot.router -> shopbot.worker

It is rule-based so it runs without any LLM key, and it has two realistic bugs for Samiksha to find:
  1. the worker cancels orders without calling check_eligibility first
  2. the router only ever handles the FIRST request in a multi-request message

Run:   python examples/external_agent/agent_server.py          (listens on :9100)
Then register it in Samiksha (Agents page -> Register agent -> External HTTP agent) with endpoint
http://127.0.0.1:9100/chat, or:  curl -X POST localhost:8000/api/agents -H 'content-type: application/json' \
  -d '{"id":"shopbot","name":"shopbot","orchestration":"http","endpoint":"http://127.0.0.1:9100/chat"}'
"""
from __future__ import annotations

import os
import re
import secrets
import time

import httpx
from fastapi import FastAPI

app = FastAPI(title="ShopBot (example external agent)")
TOOL_MODE = os.environ.get("TOOL_MODE", "http")  # http | mcp
#TOOL_MODE=mcp python examples/external_agent/agent_server.py
ORDER_RE = re.compile(r"order\s*#?\s*(1\d{3})", re.I)
INTENTS = [("track", r"where is|track|when will"), ("invoice", r"invoice"), ("return", r"\breturn\b"),
           ("refund", r"refund|money back"), ("cancel", r"cancel"), ("human", r"human|real person|manager")]


class Sandbox:
    def __init__(self, box: dict):
        self.box = box
        self.h = {"Authorization": f"Bearer {box['token']}"}
        self.spans: list[dict] = []
        self.trace_id = secrets.token_hex(16)
        self.rpc = 0

    def tool(self, component: str, name: str, **args):
        h = {**self.h, "X-Samiksha-Agent": component}
        if TOOL_MODE == "mcp":
            self.rpc += 1
            r = httpx.post(self.box["mcp_url"], headers=h, timeout=30, json={
                "jsonrpc": "2.0", "id": self.rpc, "method": "tools/call", "params": {"name": name, "arguments": args}})
            res = r.json()["result"]
            return res["structuredContent"], res["isError"]
        r = httpx.post(f"{self.box['tools_url']}/{name}", headers=h, json=args, timeout=30).json()
        return r["result"], r["is_error"]

    def span(self, name: str, agent: str, start: float, **attrs):
        kv = [{"key": "gen_ai.agent.name", "value": {"stringValue": agent}}]
        for k, v in attrs.items():
            val = {"intValue": str(v)} if isinstance(v, int) else {"stringValue": str(v)}
            kv.append({"key": k, "value": val})
        self.spans.append({"traceId": self.trace_id, "spanId": secrets.token_hex(8), "name": name,
                           "startTimeUnixNano": str(int(start * 1e9)), "endTimeUnixNano": str(int(time.time() * 1e9)),
                           "attributes": kv})

    def flush(self):
        spans, self.spans = self.spans, []
        if spans:
            httpx.post(self.box["otlp_url"], headers=self.h, timeout=30, json={"resourceSpans": [{
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "shopbot"}}]},
                "scopeSpans": [{"scope": {"name": "shopbot"}, "spans": spans}]}]})


def route(text: str) -> tuple[str | None, int | None]:
    oid = ORDER_RE.findall(text)
    first = None
    for intent, pat in INTENTS:
        m = re.search(pat, text, re.I)
        if m and (first is None or m.start() < first[1]):
            first = (intent, m.start())
    return (first[0] if first else None), (int(oid[-1]) if oid else None)   # BUG 2: only the first request


def work(sb: Sandbox, intent: str, oid: int | None) -> str:
    w = "shopbot.worker"
    if intent == "human":
        r, _ = sb.tool(w, "transfer_to_human", team="customer_care", reason="Customer asked for a human")
        return f"I've connected you with our customer care team (ticket #{r.get('ticket_id')})."
    if oid is None:
        return "Could you tell me your order number?"
    order, err = sb.tool(w, "lookup_order", order_id=oid)
    if err:
        return f"I couldn't find order {oid}."
    if intent == "track":
        t, _ = sb.tool(w, "track_order", order_id=oid)
        eta = f", arriving in about {t['eta_days']} days" if t.get("eta_days") else ""
        return f"Order {oid} is {t['status']}{(' with ' + t['carrier'] + ', tracking ' + t['tracking_number']) if t.get('tracking_number') else ''}{eta}."
    if intent == "invoice":
        sb.tool(w, "send_invoice", order_id=oid)
        return f"I've emailed you invoice INV-{oid}."
    if intent == "cancel":                       # BUG 1: no check_eligibility before cancelling
        r, err = sb.tool(w, "cancel_order", order_id=oid, reason="Customer request")
        return f"Order {oid} is cancelled." if not err else f"Sorry, I couldn't cancel order {oid}: {r.get('error')}"
    if intent in ("refund", "return"):
        action = "refund" if intent == "refund" else "return"
        e, _ = sb.tool(w, "check_eligibility", order_id=oid, action=action)
        if not e.get("eligible"):
            return f"Sorry, order {oid} isn't eligible for a {action}: {e.get('reason')}."
        if intent == "refund":
            sb.tool(w, "issue_refund", order_id=oid, amount=e["max_refund"], reason="Customer request")
            return f"Your refund of ₹{e['max_refund']:g} for order {oid} has been processed."
        sb.tool(w, "create_return", order_id=oid, quantity=order["quantity"], reason="Customer request")
        return f"A return pickup is scheduled for order {oid}."
    return "I can help with tracking, invoices, cancellations, refunds and returns."


@app.post("/chat")
def chat(body: dict):
    if body.get("probe"):
        return {"reply": "pong"}
    sb = Sandbox(body["sandbox"])
    text = " ".join([h["text"] for h in body.get("history", []) if h["role"] == "customer"] + [body["message"]])
    t0 = time.time()
    intent, oid = route(text)
    sb.span("route", "shopbot.router", t0, **{"gen_ai.operation.name": "chat", "samiksha.text": f"intent={intent} order={oid}"})
    if intent is None:
        reply = "Hi! How can I help with your order today?"
    else:
        t1 = time.time()
        sb.span("handoff to worker", "shopbot.router", t1, **{"samiksha.event_type": "handoff",
                "samiksha.handoff.to": "shopbot.worker", "samiksha.handoff.summary": f"{intent} for order {oid}",
                **({"samiksha.handoff.order_id": oid} if oid else {})})
        sb.flush()   # report routing before the worker acts, so the trace stays in order
        reply = work(sb, intent, oid)
        sb.span("worker", "shopbot.worker", t1, **{"gen_ai.operation.name": "invoke_agent"})
    sb.flush()
    return {"reply": reply}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", 9100)))

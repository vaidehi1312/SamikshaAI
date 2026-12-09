"""Sandbox sessions and trace ingest for agents that run OUTSIDE Samiksha.

While a test run is in progress, the run's tool proxy (and so its isolated
simulated store, fault injection and DB diffing) is exposed over HTTP:

  GET  /api/sandbox/{session}/tools               tool schemas
  POST /api/sandbox/{session}/tools/{name}        call a tool  (JSON args)
  POST /api/sandbox/{session}/mcp                 the same tools over MCP (JSON-RPC 2.0, streamable-HTTP subset)

and the agent can report its internal steps, which raises diagnostic depth
from black-box to instrumented:

  POST /api/ingest/{session}/events               Samiksha-native events
  POST /api/ingest/{session}/v1/traces            OpenTelemetry OTLP/HTTP JSON (gen_ai semantic conventions)

Every call is authenticated with the per-run bearer token Samiksha sends the
agent in its first request.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .tools import TOOL_SCHEMAS

MCP_PROTOCOL = "2025-06-18"
INGEST_TYPES = {"llm_call", "agent_span", "plan", "handoff", "agent_message", "fault"}


@dataclass
class Session:
    id: str
    token: str
    proxy: Any
    tracer: Any
    agent: str
    created: float = field(default_factory=time.time)
    ingested: int = 0


_sessions: dict[str, Session] = {}
_lock = threading.Lock()


def register(run_id: str, proxy: Any, tracer: Any, agent: str) -> Session:
    s = Session(run_id, secrets.token_urlsafe(18), proxy, tracer, agent)
    with _lock:
        _sessions[run_id] = s
    return s


def unregister(run_id: str) -> None:
    with _lock:
        _sessions.pop(run_id, None)


def get(run_id: str, token: str | None) -> Session | None:
    s = _sessions.get(run_id)
    if not s or not token or not secrets.compare_digest(s.token, token):
        return None
    return s


def call_tool(s: Session, name: str, args: dict, agent: str | None = None) -> tuple[Any, bool]:
    with _lock:  # one external agent may call tools concurrently; the store is single-writer
        return s.proxy.call(name, args or {}, agent=agent or s.agent)


# ---------------- MCP (JSON-RPC 2.0) ----------------
def mcp_tools() -> list[dict]:
    return [{"name": t["name"], "description": t["description"], "inputSchema": t["input_schema"]} for t in TOOL_SCHEMAS]


def mcp_handle(s: Session, msg: dict, agent: str | None = None) -> dict | None:
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:  # notification (e.g. notifications/initialized)
        return None

    def ok(result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        return ok({"protocolVersion": MCP_PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "samiksha-sandbox", "version": "1.0"},
                   "instructions": "Simulated e-commerce backend for testing. Every call is recorded and evaluated."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": mcp_tools()})
    if method == "tools/call":
        name = params.get("name")
        if name not in {t["name"] for t in TOOL_SCHEMAS}:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Unknown tool: {name}"}}
        result, is_err = call_tool(s, name, params.get("arguments") or {}, agent)
        return ok({"content": [{"type": "text", "text": json.dumps(result, default=str)}],
                   "structuredContent": result if isinstance(result, dict) else {"value": result}, "isError": is_err})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


# ---------------- trace ingest ----------------
def ingest_native(s: Session, events: list[dict]) -> int:
    n = 0
    for e in events or []:
        t = e.get("type")
        if t not in INGEST_TYPES:
            continue
        attrs = dict(e.get("attributes") or {})
        attrs["ingested"] = True
        if t == "handoff":
            attrs.setdefault("payload", {k: attrs.get(k) for k in ("specialist", "order_id", "summary") if k in attrs})
            attrs.setdefault("to_agent", e.get("to_agent") or attrs["payload"].get("specialist"))
            attrs.setdefault("specialist", attrs["payload"].get("specialist"))
        s.tracer.emit(t, e.get("name") or t, agent=e.get("agent") or s.agent,
                      status="error" if e.get("status") == "error" else "ok", **attrs)
        n += 1
    s.ingested += n
    return n


def _otel_value(v: dict) -> Any:
    for k in ("stringValue", "boolValue", "doubleValue"):
        if k in v:
            return v[k]
    if "intValue" in v:
        return int(v["intValue"])
    if "arrayValue" in v:
        return [_otel_value(x) for x in v["arrayValue"].get("values", [])]
    return None


def otlp_to_events(body: dict, default_agent: str) -> list[dict]:
    """Map OTLP/HTTP JSON spans (OpenTelemetry gen_ai conventions) to Samiksha events.

    gen_ai.operation.name: chat|text_completion -> llm_call, invoke_agent|create_agent -> agent_span.
    execute_tool spans are skipped: the sandbox already recorded every tool call with its DB diff.
    A span with samiksha.event_type wins (plan, handoff, agent_message ...). Handoffs read
    samiksha.handoff.to / .order_id / .summary.
    """
    spans = []
    for rs in body.get("resourceSpans", []):
        res_attrs = {a["key"]: _otel_value(a["value"]) for a in rs.get("resource", {}).get("attributes", [])}
        for ss in rs.get("scopeSpans", []):
            for sp in ss.get("spans", []):
                attrs = {a["key"]: _otel_value(a["value"]) for a in sp.get("attributes", [])}
                spans.append((int(sp.get("startTimeUnixNano") or 0), sp, attrs, res_attrs))
    out = []
    for _, sp, attrs, res in sorted(spans, key=lambda x: x[0]):
        op = attrs.get("gen_ai.operation.name")
        t = attrs.get("samiksha.event_type") or {"chat": "llm_call", "text_completion": "llm_call",
                                                  "generate_content": "llm_call", "invoke_agent": "agent_span",
                                                  "create_agent": "agent_span"}.get(op)
        if not t and "handoff" in sp.get("name", "").lower():
            t = "handoff"
        if t not in INGEST_TYPES:
            continue
        agent = attrs.get("gen_ai.agent.name") or attrs.get("samiksha.agent") or res.get("service.name") or default_agent
        a = {"otel_span_id": sp.get("spanId"), "otel_trace_id": sp.get("traceId"),
             "model": attrs.get("gen_ai.request.model") or attrs.get("gen_ai.response.model"),
             "input_tokens": attrs.get("gen_ai.usage.input_tokens"), "output_tokens": attrs.get("gen_ai.usage.output_tokens"),
             "text": attrs.get("samiksha.text") or attrs.get("gen_ai.completion"),
             "reasoning": attrs.get("samiksha.reasoning")}
        start, end = int(sp.get("startTimeUnixNano") or 0), int(sp.get("endTimeUnixNano") or 0)
        if start and end:
            a["latency_ms"] = round((end - start) / 1e6, 1)
        if t == "handoff":
            payload = {"specialist": attrs.get("samiksha.handoff.to"), "summary": attrs.get("samiksha.handoff.summary")}
            if attrs.get("samiksha.handoff.order_id") is not None:
                payload["order_id"] = attrs.get("samiksha.handoff.order_id")
            a.update(payload=payload, to_agent=payload["specialist"], specialist=payload["specialist"])
        if t == "plan":
            try:
                a["plan"] = json.loads(attrs.get("samiksha.plan") or "{}")
            except ValueError:
                a["plan"] = {"raw": attrs.get("samiksha.plan")}
        out.append({"type": t, "name": sp.get("name") or t, "agent": agent,
                    "status": "error" if (sp.get("status") or {}).get("code") == 2 else "ok",
                    "attributes": {k: v for k, v in a.items() if v is not None}})
    return out

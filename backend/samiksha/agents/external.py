"""External agent adapter: test any agent that runs as its own HTTP service.

Protocol (one POST per customer turn to the agent's endpoint):

    -> {"session_id": "...", "turn": 1, "message": "customer text",
        "history": [{"role": "customer"|"agent", "text": "..."}],
        "sandbox": {"tools_url": ".../api/sandbox/{sid}/tools", "mcp_url": ".../api/sandbox/{sid}/mcp",
                    "events_url": ".../api/ingest/{sid}/events", "otlp_url": ".../api/ingest/{sid}/v1/traces",
                    "token": "<bearer token>"},
        "tools": [<tool schemas, Anthropic format>]}
    <- {"reply": "agent text to the customer", "events": [optional Samiksha-native events]}

During the turn the agent calls the sandbox tools (plain HTTP or MCP) with
`Authorization: Bearer <token>` and, optionally, `X-Samiksha-Agent: <component>`
so multi-agent systems get per-component blame. It may report internal steps
via the events or OTLP endpoint. Everything else (simulated customer, faults,
DB diffs, evaluation, diagnosis) is identical to built-in agents.
"""
from __future__ import annotations

import os
import time

import httpx

from .. import sandbox
from ..tools import TOOL_SCHEMAS
from .base import AgentAdapter, RunContext


def public_base() -> str:
    return (os.environ.get("SAMIKSHA_PUBLIC_URL") or f"http://127.0.0.1:{os.environ.get('PORT', '8000')}").rstrip("/")


class ExternalHTTPAgent(AgentAdapter):
    orchestration = "http"
    client: httpx.Client | None = None  # tests may inject a client

    def run(self, ctx: RunContext) -> str:
        name = self.config["name"]
        endpoint = self.config.get("endpoint")
        if not endpoint:
            raise ValueError("External agent has no endpoint URL")
        sid = ctx.tracer.run_id
        sess = sandbox.register(sid, ctx.proxy, ctx.tracer, name)
        base = self.config.get("sandbox_base") or public_base()
        box = {"tools_url": f"{base}/api/sandbox/{sid}/tools", "mcp_url": f"{base}/api/sandbox/{sid}/mcp",
               "events_url": f"{base}/api/ingest/{sid}/events", "otlp_url": f"{base}/api/ingest/{sid}/v1/traces",
               "token": sess.token}
        headers = {"Content-Type": "application/json", **(self.config.get("headers") or {})}
        client = self.client or httpx.Client(timeout=float(self.config.get("timeout_s", 120)))
        history: list[dict] = []
        turn = 0
        try:
            message = ctx.user.opening()
            ctx.user_says(message)
            while True:
                turn += 1
                ctx.live.state(name, "thinking", "external agent")
                t0 = time.time()
                with ctx.tracer.span("agent_span", name, agent=name, orchestration="http", endpoint=endpoint,
                                     turn=turn) as ev:
                    r = client.post(endpoint, headers=headers, json={
                        "session_id": sid, "turn": turn, "message": message, "history": history,
                        "sandbox": box, "tools": TOOL_SCHEMAS if turn == 1 else []})
                    ev.attributes["http_status"] = r.status_code
                    ev.attributes["latency_ms"] = round((time.time() - t0) * 1000, 1)
                    if r.status_code >= 400:
                        ev.status = "error"
                        raise RuntimeError(f"Agent endpoint returned HTTP {r.status_code}: {r.text[:300]}")
                    body = r.json()
                if body.get("events"):
                    sandbox.ingest_native(sess, body["events"])
                reply = str(body.get("reply") or "")
                ctx.usage["llm_calls"] += int(body.get("llm_calls") or 0)
                ctx.usage["input_tokens"] += int(body.get("input_tokens") or 0)
                ctx.usage["output_tokens"] += int(body.get("output_tokens") or 0)
                history += [{"role": "customer", "text": message}, {"role": "agent", "text": reply}]
                ctx.agent_says(name, reply)
                nxt = ctx.user.reply(reply)
                if nxt is None:
                    return reply
                ctx.user_says(nxt)
                message = nxt
        finally:
            sandbox.unregister(sid)
            if self.client is None:
                client.close()

"""Samiksha AI API.  Run: uvicorn samiksha.main:app --reload  (from backend/)"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, live, metrics, runner
from .agents.presets import BUILTIN_AGENTS, FIXES
from .evaluator import TAXONOMY
from .llm import DEFAULT_MODEL, has_api_key, live_model, live_provider
from .scenarios import all_scenarios, get_scenario

app = FastAPI(title="Samiksha AI", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_WS_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class WorkspaceMiddleware:
    """Each browser sends an anonymous id (X-Workspace header, or ?ws= for EventSource and curl).
    It scopes everything the visitor creates, so people sharing one deployment never see each
    other's runs. No id = the shared default workspace (local use, CLI, tests)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        ws = dict(scope.get("headers") or []).get(b"x-workspace", b"").decode()
        if not ws:
            from urllib.parse import parse_qs
            ws = (parse_qs(scope.get("query_string", b"").decode()).get("ws") or [""])[0]
        token = db.WS.set(ws if _WS_RE.match(ws or "") else "")
        try:
            await self.app(scope, receive, send)
        finally:
            db.WS.reset(token)


app.add_middleware(WorkspaceMiddleware)


@app.on_event("startup")
def _startup() -> None:
    db.init()
    db.mark_interrupted_jobs()
    for a in BUILTIN_AGENTS:
        if not db.get_agent(a["id"]):
            db.put_agent({**a, "builtin": True, "lineage": a["id"]})
    # Hosted demo: start.sh runs the example external agent next to Samiksha; offer it to every visitor.
    if os.environ.get("SAMIKSHA_EXAMPLE_AGENT") and not db.get_agent("shopbot"):
        db.put_agent(AgentIn(id="shopbot", name="shopbot", orchestration="http",
                             endpoint=os.environ.get("SAMIKSHA_EXAMPLE_AGENT_URL", "http://127.0.0.1:9100/chat"),
                             description="Example external agent (router -> worker) running beside Samiksha. "
                                         "It has two hidden bugs for Samiksha to find.").model_dump()
                     | {"version": 1, "lineage": "shopbot", "builtin": True, "ws": ""})


# ---------- meta ----------
@app.get("/api/meta")
def meta():
    return {"has_api_key": has_api_key(), "provider": live_provider() or "mock",
            "default_provider": live_provider() or "mock",
            "model": live_model() if has_api_key() else None, "taxonomy": {k: {"category": v[0], "layer": v[1], "title": v[2]}
                                                 for k, v in TAXONOMY.items()},
            "fixes": {k: {"title": v["title"], "rule": v["rule"]} for k, v in FIXES.items()}}


# ---------- agents ----------
@app.get("/api/agents")
def list_agents():
    return db.get_agents()


class AgentIn(BaseModel):
    id: str
    name: str
    orchestration: str = "react"
    description: str = ""
    model: str = DEFAULT_MODEL
    effort: str = "medium"
    system_prompt: str = ""
    rules: list[str] = []
    profile: dict = {"flaws": {}, "verify": False, "retry_on_error": False}
    endpoint: Optional[str] = None       # orchestration "http": the external agent's URL
    headers: dict = {}                    # e.g. {"Authorization": "Bearer ..."} for the external agent
    sandbox_base: Optional[str] = None    # URL the external agent should use to reach Samiksha


@app.post("/api/agents")
def create_agent(a: AgentIn):
    if db.get_agent(a.id):
        raise HTTPException(409, "Agent id exists")
    from .agents.impl import ORCHESTRATIONS
    if a.orchestration not in ORCHESTRATIONS:
        raise HTTPException(400, f"orchestration must be one of {list(ORCHESTRATIONS)}")
    if a.orchestration == "http" and not (a.endpoint or "").startswith(("http://", "https://")):
        raise HTTPException(400, "External (http) agents need an endpoint URL starting with http:// or https://")
    d = a.model_dump() | {"version": 1, "lineage": a.id, "builtin": False}
    db.put_agent(d)
    return d


@app.post("/api/agents/{aid}/ping")
def ping_agent(aid: str):
    """Check that an external agent's endpoint is reachable (sends a harmless probe turn)."""
    import httpx
    a = db.get_agent(aid)
    if not a or a.get("orchestration") != "http":
        raise HTTPException(404, "External agent not found")
    t0 = time.time()
    try:
        r = httpx.post(a["endpoint"], headers=a.get("headers") or {}, timeout=15,
                       json={"session_id": "ping", "turn": 0, "message": "ping", "history": [], "probe": True,
                             "sandbox": None, "tools": []})
        return {"ok": r.status_code < 400, "status": r.status_code, "latency_ms": round((time.time() - t0) * 1000, 1),
                "body": r.text[:300]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}


@app.get("/api/agents/{aid}/history")
def agent_history(aid: str):
    """Performance of every version in an agent's lineage, from the jobs that ran it."""
    a = db.get_agent(aid)
    if not a:
        raise HTTPException(404)
    lineage = a.get("lineage", a["id"])
    versions = sorted([x for x in db.get_agents() if x.get("lineage", x["id"]) == lineage], key=lambda x: x.get("version", 1))
    jobs_ = [j for j in db.get_jobs() if j.get("status") == "done"]
    out = []
    for v in versions:
        rs = []
        for j in jobs_:  # newest first; use the most recent job that ran this version
            if v["id"] in j["agent_ids"]:
                rs = [r for r in db.get_runs(j["id"]) if r["agent_id"] == v["id"] and not r.get("replay_of")]
                if rs:
                    break
        m_ = metrics.agent_metrics(rs) if rs else None
        out.append({"id": v["id"], "version": v.get("version", 1), "fixes": v.get("fixes", []),
                    "parent_id": v.get("parent_id"), "metrics": m_})
    return {"lineage": lineage, "versions": out}


# ---------- scenarios ----------
@app.get("/api/scenarios")
def list_scenarios(variants: bool = True):
    return all_scenarios(variants)


class ScenarioIn(BaseModel):
    name: str
    intent: str                      # refund | cancel | refuse_refund | refuse_cancel
    order_id: int
    opening: str
    amount: Optional[float] = None
    description: str = ""
    persona: str = "cooperative"
    followups: list[str] = []
    faults: list[dict] = []
    order_overrides: dict = {}
    refusal_reason: str = ""
    generate_variants: bool = False


@app.post("/api/scenarios")
def create_scenario(s: ScenarioIn):
    from .scenarios import build_custom
    from .store import DEFAULT_ORDERS
    if s.intent not in ("refund", "cancel", "refuse_refund", "refuse_cancel"):
        raise HTTPException(400, "intent must be refund, cancel, refuse_refund or refuse_cancel")
    if not any(o["id"] == s.order_id for o in DEFAULT_ORDERS):
        raise HTTPException(400, f"Unknown order {s.order_id}")
    for f in s.faults:
        if f.get("tool") not in ("lookup_order", "check_eligibility", "issue_refund", "cancel_order") or \
                f.get("mode") not in ("error", "timeout", "silent_fail"):
            raise HTTPException(400, f"Bad fault {f}")
    sc = build_custom(s.model_dump())
    db.put_scenario(sc)
    return {"scenario": sc, "generated": [x["id"] for x in all_scenarios(True) if x.get("base_id") == sc["id"]]}


@app.get("/api/orders")
def orders():
    from .store import DEFAULT_ORDERS
    return DEFAULT_ORDERS


@app.get("/api/scenarios/{sid}")
def scenario(sid: str):
    s = get_scenario(sid)
    if not s:
        raise HTTPException(404)
    return s


# ---------- jobs / runs ----------
class JobIn(BaseModel):
    agent_ids: list[str]
    scenario_ids: list[str]
    trials: int = 3
    seed: int = 7
    provider: str = "auto"
    label: Optional[str] = None
    pace: str = "instant"


@app.post("/api/jobs")
def create_job(j: JobIn):
    if not j.agent_ids or not j.scenario_ids:
        raise HTTPException(400, "Pick at least one agent and one scenario")
    return runner.start_job(j.agent_ids, j.scenario_ids, max(1, min(j.trials, 10)), j.seed, j.provider, j.label,
                            pace=j.pace if j.pace in live.PACES else "instant")


# ---------- sandbox for external agents ----------
from fastapi import Header, Request  # noqa: E402
from fastapi.responses import JSONResponse, Response  # noqa: E402

from . import sandbox  # noqa: E402
from .intents import INTENTS, SPECIALISTS  # noqa: E402
from .tools import POLICIES, TOOL_SCHEMAS  # noqa: E402


def _session(sid: str, authorization: Optional[str]) -> "sandbox.Session":
    token = (authorization or "").removeprefix("Bearer ").strip()
    s = sandbox.get(sid, token)
    if not s:
        raise HTTPException(401, "Unknown sandbox session or bad token (sessions exist only while a run is in progress)")
    return s


@app.get("/api/sandbox/{sid}/tools")
def sandbox_tools(sid: str, authorization: Optional[str] = Header(None)):
    _session(sid, authorization)
    return {"tools": TOOL_SCHEMAS}


@app.post("/api/sandbox/{sid}/tools/{name}")
async def sandbox_call(sid: str, name: str, request: Request, authorization: Optional[str] = Header(None),
                       x_samiksha_agent: Optional[str] = Header(None)):
    s = _session(sid, authorization)
    body = await request.json() if (await request.body()) else {}
    args = body.get("args", body) if isinstance(body, dict) else {}
    agent = x_samiksha_agent or (body.get("agent") if isinstance(body, dict) and "args" in body else None)
    result, is_err = await asyncio.to_thread(sandbox.call_tool, s, name, args, agent)
    return {"result": result, "is_error": is_err}


@app.post("/api/sandbox/{sid}/mcp")
async def sandbox_mcp(sid: str, request: Request, authorization: Optional[str] = Header(None),
                      x_samiksha_agent: Optional[str] = Header(None)):
    s = _session(sid, authorization)
    msg = await request.json()
    if isinstance(msg, list):
        out = [r for r in [await asyncio.to_thread(sandbox.mcp_handle, s, m, x_samiksha_agent) for m in msg] if r]
        return JSONResponse(out) if out else Response(status_code=202)
    r = await asyncio.to_thread(sandbox.mcp_handle, s, msg, x_samiksha_agent)
    return JSONResponse(r) if r else Response(status_code=202)


@app.post("/api/ingest/{sid}/events")
async def ingest_events(sid: str, request: Request, authorization: Optional[str] = Header(None)):
    s = _session(sid, authorization)
    body = await request.json()
    events = body.get("events", body) if isinstance(body, dict) else body
    return {"ingested": sandbox.ingest_native(s, events)}


@app.post("/api/ingest/{sid}/v1/traces")
async def ingest_otlp(sid: str, request: Request, authorization: Optional[str] = Header(None)):
    s = _session(sid, authorization)
    events = sandbox.otlp_to_events(await request.json(), s.agent)
    return {"partialSuccess": {}, "ingested": sandbox.ingest_native(s, events)}


@app.get("/api/catalogue")
def catalogue():
    """Intents, specialists, tools and policies: what the sandbox supports."""
    from .agents.external import public_base
    return {"intents": list(INTENTS.values()), "specialists": SPECIALISTS, "tools": TOOL_SCHEMAS,
            "policies": POLICIES, "public_base": public_base()}


# ---------- live streaming ----------
class LiveRunIn(BaseModel):
    agent_id: str
    scenario_id: str
    provider: str = "auto"
    pace: str = "demo"
    trial: int = 0


@app.post("/api/live/runs")
def live_run(r: LiveRunIn):
    try:
        rid = runner.start_live_run(r.agent_id, r.scenario_id, r.provider,
                                    r.pace if r.pace in live.PACES else "demo", r.trial)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"run_id": rid}


@app.get("/api/live/{kind}/{oid}/stream")
async def live_stream(kind: str, oid: str, cursor: int = 0):
    """Server-Sent Events: replays the log from `cursor`, then follows it live."""
    if kind not in ("run", "job"):
        raise HTTPException(404)
    key = f"{kind}:{oid}"

    async def gen():
        pos, waited, last_beat = cursor, 0.0, time.time()
        while True:
            msgs, closed = live.read(key, pos)
            for msg in msgs:
                yield f"data: {json.dumps(msg, default=str)}\n\n"
            pos += len(msgs)
            if closed and not msgs:
                yield 'data: {"kind": "eof"}\n\n'
                return
            if not live.exists(key):
                waited += 0.1
                if waited > 5:
                    yield 'data: {"kind": "missing"}\n\n'
                    return
            if time.time() - last_beat > 10:
                last_beat = time.time()
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.08)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/workspace/reset")
def reset_workspace():
    """Delete everything this browser created (runs, suites, agents, versions, scenarios)."""
    ws = db.WS.get()
    if not ws:
        raise HTTPException(400, "No private workspace on this request")
    for j in db.get_jobs():
        if j.get("status") == "running":
            runner.stop_job(j["id"])
    db.reset_workspace(ws)
    return {"ok": True}


@app.get("/api/jobs")
def jobs():
    return db.get_jobs()


@app.post("/api/jobs/{jid}/stop")
def stop_job(jid: str):
    j = runner.stop_job(jid)
    if not j:
        raise HTTPException(404)
    return {"ok": True, "status": j.get("status")}


@app.post("/api/live/runs/{rid}/stop")
def stop_live_run(rid: str):
    runner.stop_run(rid)
    return {"ok": True}


@app.get("/api/jobs/{jid}")
def job(jid: str):
    j = db.get_job(jid)
    if not j:
        raise HTTPException(404)
    return j


@app.get("/api/runs")
def runs(job_id: Optional[str] = None):
    return db.get_runs(job_id)


@app.get("/api/runs/{rid}")
def run(rid: str):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404)
    return r


@app.post("/api/runs/{rid}/replay")
def replay(rid: str):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404)
    return runner.replay(r)


# ---------- analytics ----------
def _job_runs(job_id: Optional[str]):
    if not job_id:
        js = [j for j in db.get_jobs() if j.get("status") == "done" and not j.get("experiment_of")]
        if not js:
            return [], None
        job_id = js[0]["id"]
    return db.get_runs(job_id), job_id


@app.get("/api/compare")
def compare(job_id: Optional[str] = None):
    rs, jid = _job_runs(job_id)
    return {"job_id": jid, **metrics.compare(rs)}


@app.get("/api/accuracy")
def accuracy(job_id: Optional[str] = None):
    # Only mock runs carry planted flaws (ground truth), so default to the latest finished mock suite.
    if not job_id:
        js = [j for j in db.get_jobs() if j.get("status") == "done" and not j.get("experiment_of") and j.get("provider") == "mock"]
        job_id = js[0]["id"] if js else None
        if not job_id:
            return {"job_id": None, **metrics.diagnosis_accuracy([])}
    rs, jid = _job_runs(job_id)
    return {"job_id": jid, **metrics.diagnosis_accuracy(rs)}


@app.get("/api/overview")
def overview():
    rs = [r for r in db.get_runs() if not r.get("replay_of")]
    ms = [r["metrics"] for r in rs if r.get("metrics")]
    fails = [r for r in rs if not r["passed"]]
    from collections import Counter
    return {
        "runs": len(rs), "passed": len(rs) - len(fails),
        "success_rate": round((len(rs) - len(fails)) / len(rs), 4) if rs else None,
        "total_cost_usd": round(sum(m["cost_usd"] for m in ms), 4),
        "avg_latency_ms": round(sum(m["latency_ms"] for m in ms) / len(ms), 1) if ms else None,
        "failure_categories": dict(Counter((r.get("first_failure") or {}).get("category") for r in fails).most_common()),
        "failure_types": dict(Counter((r.get("first_failure") or {}).get("type") for r in fails).most_common()),
        "jobs": db.get_jobs()[:8], "agents": len(db.get_agents()),
        "scenarios": len(all_scenarios(True)), "recent_failures": [r for r in reversed(fails)][:8],
    }


# ---------- experiments: fix -> verify ----------
class ExperimentIn(BaseModel):
    agent_id: str
    fixes: list[str]
    job_id: Optional[str] = None
    trials: int = 3


@app.post("/api/experiments")
def experiment(e: ExperimentIn):
    base_job = db.get_job(e.job_id) if e.job_id else None
    bad = [f for f in e.fixes if f not in FIXES]
    if bad or not e.fixes:
        raise HTTPException(400, f"Unknown or empty fixes: {bad}")
    if not db.get_agent(e.agent_id):
        raise HTTPException(404, "agent")
    new_agent = runner.create_fixed_agent(e.agent_id, e.fixes)
    scen = base_job["scenario_ids"] if base_job else [s["id"] for s in all_scenarios(True)]
    trials = base_job["trials"] if base_job else e.trials
    seed = base_job["seed"] if base_job else 7
    provider = base_job["provider"] if base_job else "auto"
    meta = {"experiment_of": e.agent_id, "candidate": new_agent["id"], "base_job": e.job_id, "fixes": e.fixes}
    jobs_ = {"candidate": runner.start_job([new_agent["id"]], scen, trials, seed, provider,
                                           f"Experiment: {new_agent['description']}", meta)}
    if not base_job or e.agent_id not in base_job["agent_ids"]:
        jobs_["base"] = runner.start_job([e.agent_id], scen, trials, seed, provider, f"Baseline for experiment",
                                         {"experiment_of": e.agent_id, "role": "base"})
    return {"agent": new_agent, "jobs": jobs_, "base_job": e.job_id}


@app.get("/api/regression")
def regression(base_job: str, base_agent: str, cand_job: str, cand_agent: str):
    b = [r for r in db.get_runs(base_job) if r["agent_id"] == base_agent and not r.get("replay_of")]
    c = [r for r in db.get_runs(cand_job) if r["agent_id"] == cand_agent and not r.get("replay_of")]
    return metrics.regression(b, c)


# ---------- static frontend ----------
DIST = os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "dist")
if os.path.isdir(DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(DIST, "assets")), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        f = os.path.join(DIST, path)
        if path and os.path.isfile(f):
            return FileResponse(f)
        return FileResponse(os.path.join(DIST, "index.html"))

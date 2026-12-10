"""Platform persistence (separate from the per-run sandbox DB)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextvars import ContextVar
from typing import Any

DB_PATH = os.environ.get("SAMIKSHA_DB", os.path.join(os.path.dirname(__file__), "..", "samiksha.db"))
_lock = threading.Lock()

# Workspace = one browser on a shared deployment. Built-ins live in workspace "" and are visible
# to everyone; everything a visitor creates (runs, suites, agents, versions, scenarios) is private.
WS: ContextVar[str] = ContextVar("ws", default="")
TABLES = ("agents", "jobs", "runs", "scenarios")


def _ws(d: dict | None = None) -> str:
    if d is not None:
        d.setdefault("ws", WS.get())
        return d["ws"]
    return WS.get()


def _key(oid: str, ws: str) -> str:
    """Row key: user-chosen ids (agents, scenarios) may repeat across workspaces."""
    return f"{ws}/{oid}" if ws else oid


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _lock, conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS agents (id TEXT PRIMARY KEY, data TEXT, created REAL DEFAULT (strftime('%s','now')));
        CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, data TEXT, created REAL DEFAULT (strftime('%s','now')));
        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, job_id TEXT, agent_id TEXT, scenario_id TEXT, base_id TEXT, trial INTEGER,
            passed INTEGER, first_type TEXT, data TEXT, created REAL DEFAULT (strftime('%s','now')));
        CREATE INDEX IF NOT EXISTS runs_job ON runs(job_id);
        CREATE TABLE IF NOT EXISTS scenarios (id TEXT PRIMARY KEY, data TEXT, created REAL DEFAULT (strftime('%s','now')));
        """)
        for t in TABLES:   # databases created before workspaces existed
            cols = [r["name"] for r in c.execute(f"PRAGMA table_info({t})")]
            if "ws" not in cols:
                c.execute(f"ALTER TABLE {t} ADD COLUMN ws TEXT DEFAULT ''")


def reset_workspace(ws: str) -> None:
    if not ws:
        return
    with _lock, conn() as c:
        for t in TABLES:
            c.execute(f"DELETE FROM {t} WHERE ws=?", (ws,))


def put_agent(a: dict) -> None:
    with _lock, conn() as c:
        ws = _ws(a)
        c.execute("INSERT OR REPLACE INTO agents (id, data, ws) VALUES (?,?,?)", (_key(a["id"], ws), json.dumps(a), ws))


def get_agents() -> list[dict]:
    with conn() as c:
        return [json.loads(r["data"]) for r in
                c.execute("SELECT data FROM agents WHERE ws IN ('', ?) ORDER BY created, id", (_ws(),))]


def get_agent(aid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT data FROM agents WHERE id IN (?, ?) AND ws IN ('', ?) ORDER BY ws DESC",
                      (_key(aid, _ws()), aid, _ws())).fetchone()
        return json.loads(r["data"]) if r else None


def put_job(j: dict) -> None:
    with _lock, conn() as c:
        ws = _ws(j)
        c.execute("INSERT OR REPLACE INTO jobs (id, data, ws) VALUES (?,?,?)", (j["id"], json.dumps(j), ws))


def get_job(jid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT data FROM jobs WHERE id=? AND ws=?", (jid, _ws())).fetchone()
        return json.loads(r["data"]) if r else None


def mark_interrupted_jobs() -> None:
    """Suites still 'running' when the server starts were cut off by a restart."""
    for j in get_jobs(all_ws=True):
        if j.get("status") == "running":
            put_job({**j, "status": "stopped", "error": "Interrupted: the server restarted while this suite ran."})


def get_jobs(all_ws: bool = False) -> list[dict]:
    q, p = ("SELECT data FROM jobs", ()) if all_ws else ("SELECT data FROM jobs WHERE ws=?", (_ws(),))
    with conn() as c:
        return [json.loads(r["data"]) for r in c.execute(q + " ORDER BY created DESC", p)]


def put_run(r: dict) -> None:
    with _lock, conn() as c:
        ff = (r.get("diagnosis") or {}).get("first_failure") or {}
        ws = _ws(r)
        c.execute("INSERT OR REPLACE INTO runs (id, job_id, agent_id, scenario_id, base_id, trial, passed, first_type, data, ws)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (r["id"], r.get("job_id"), r["agent_id"], r["scenario_id"], r.get("base_id"), r.get("trial", 0),
                   int(bool(r.get("passed"))), ff.get("type"), json.dumps(r, default=str), ws))


def get_run(rid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT data FROM runs WHERE id=? AND ws=?", (rid, _ws())).fetchone()
        return json.loads(r["data"]) if r else None


def get_runs(job_id: str | None = None, light: bool = True) -> list[dict]:
    q, p = "SELECT data FROM runs WHERE ws=?", (_ws(),)
    if job_id:
        q, p = q + " AND job_id=?", (_ws(), job_id)
    with conn() as c:
        rows = [json.loads(r["data"]) for r in c.execute(q + " ORDER BY created", p)]
    if light:
        rows = [summary(r) for r in rows]
    return rows


def summary(r: dict) -> dict[str, Any]:
    d = r.get("diagnosis") or {}
    ff = d.get("first_failure") or {}
    return {k: r.get(k) for k in ("id", "job_id", "agent_id", "agent_name", "scenario_id", "scenario_name", "base_id",
                                  "category", "trial", "passed", "metrics", "ground_truth", "provider", "replay_of",
                                  "orchestration", "diagnosis_check")} | {
        "first_failure": {k: ff.get(k) for k in ("type", "title", "category", "step", "component")} if ff else None}


def put_scenario(s: dict) -> None:
    with _lock, conn() as c:
        ws = _ws(s)
        c.execute("INSERT OR REPLACE INTO scenarios (id, data, ws) VALUES (?,?,?)", (_key(s["id"], ws), json.dumps(s), ws))


def get_custom_scenarios() -> list[dict]:
    try:
        with conn() as c:
            return [json.loads(r["data"]) for r in
                    c.execute("SELECT data FROM scenarios WHERE ws IN ('', ?) ORDER BY created", (_ws(),))]
    except sqlite3.OperationalError:
        return []

"""Platform persistence (separate from the per-run sandbox DB)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from typing import Any

DB_PATH = os.environ.get("SAMIKSHA_DB", os.path.join(os.path.dirname(__file__), "..", "samiksha.db"))
_lock = threading.Lock()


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


def put_agent(a: dict) -> None:
    with _lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO agents (id, data) VALUES (?,?)", (a["id"], json.dumps(a)))


def get_agents() -> list[dict]:
    with conn() as c:
        return [json.loads(r["data"]) for r in c.execute("SELECT data FROM agents ORDER BY created, id")]


def get_agent(aid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT data FROM agents WHERE id=?", (aid,)).fetchone()
        return json.loads(r["data"]) if r else None


def put_job(j: dict) -> None:
    with _lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO jobs (id, data) VALUES (?,?)", (j["id"], json.dumps(j)))


def get_job(jid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT data FROM jobs WHERE id=?", (jid,)).fetchone()
        return json.loads(r["data"]) if r else None


def mark_interrupted_jobs() -> None:
    """Suites still 'running' when the server starts were cut off by a restart."""
    for j in get_jobs():
        if j.get("status") == "running":
            put_job({**j, "status": "stopped", "error": "Interrupted: the server restarted while this suite ran."})


def get_jobs() -> list[dict]:
    with conn() as c:
        return [json.loads(r["data"]) for r in c.execute("SELECT data FROM jobs ORDER BY created DESC")]


def put_run(r: dict) -> None:
    with _lock, conn() as c:
        ff = (r.get("diagnosis") or {}).get("first_failure") or {}
        c.execute("INSERT OR REPLACE INTO runs (id, job_id, agent_id, scenario_id, base_id, trial, passed, first_type, data)"
                  " VALUES (?,?,?,?,?,?,?,?,?)",
                  (r["id"], r.get("job_id"), r["agent_id"], r["scenario_id"], r.get("base_id"), r.get("trial", 0),
                   int(bool(r.get("passed"))), ff.get("type"), json.dumps(r, default=str)))


def get_run(rid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT data FROM runs WHERE id=?", (rid,)).fetchone()
        return json.loads(r["data"]) if r else None


def get_runs(job_id: str | None = None, light: bool = True) -> list[dict]:
    q, p = "SELECT data FROM runs", ()
    if job_id:
        q, p = q + " WHERE job_id=?", (job_id,)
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
        c.execute("INSERT OR REPLACE INTO scenarios (id, data) VALUES (?,?)", (s["id"], json.dumps(s)))


def get_custom_scenarios() -> list[dict]:
    try:
        with conn() as c:
            return [json.loads(r["data"]) for r in c.execute("SELECT data FROM scenarios ORDER BY created")]
    except sqlite3.OperationalError:
        return []

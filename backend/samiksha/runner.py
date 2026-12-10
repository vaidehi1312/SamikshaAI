"""Executes runs, suites (jobs), counterfactual replays and fix experiments."""
from __future__ import annotations

import random
import contextvars
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import db, live as livehub
from .live import LiveRun
from .agents.base import RunContext
from .agents.impl import ORCHESTRATIONS
from .agents.presets import apply_fixes
from .diagnosis import build as build_diagnosis
from .evaluator import evaluate
from .events import Tracer
from .llm import live_model, live_provider, make_live_provider
from .mock_brain import MockBrain
from .proxy import ToolProxy
from .scenarios import get_scenario
from .store import Environment
from .user_sim import SimUser


def resolve_provider(requested: str | None) -> str:
    """'mock', or the configured live provider name (anthropic / groq / xai / gemini / openai)."""
    live = live_provider()
    if requested in (None, "", "auto", "live", "claude", "anthropic", "groq", "xai", "gemini", "google", "openai"):
        return live or "mock"
    return "mock"


def execute_run(agent: dict, scenario: dict, trial: int = 0, seed: int = 7, provider: str = "mock",
                job_id: str | None = None, interventions: list[dict] | None = None,
                replay_of: str | None = None, run_id: str | None = None, pace: str = "instant",
                board_key: str | None = None) -> dict:
    run_id = run_id or uuid.uuid4().hex[:10]
    env = Environment(scenario.get("seed"))
    initial = env.snapshot()
    external = agent["orchestration"] == "http"
    lv = LiveRun(run_id, pace, simulated=provider == "mock" and not external, job_id=job_id, board_key=board_key)
    livehub.publish(lv.key, {"kind": "start", "run_id": run_id, "agent_id": agent["id"], "scenario_id": scenario["id"],
                             "scenario_name": scenario["name"], "provider": provider, "initial_state": initial,
                             "target_order": scenario["constraints"]["expected_outcome"].get("order_id")})
    livehub.bind(lv)
    tracer = Tracer(run_id, listener=lv.event)
    tracer.events[0].attributes.update(agent=agent["id"], scenario=scenario["id"], trial=trial, provider=provider)
    proxy = ToolProxy(env, tracer, scenario.get("faults"), interventions)
    proxy.live = lv
    rng = random.Random(f"{seed}:{agent.get('lineage', agent['id'])}:{scenario['id']}:{trial}")  # same draws across versions of one agent
    ground_truth: list[dict] = []

    live = provider != "mock"
    if live:
        def make_brain():
            return make_live_provider(agent.get("model"), agent.get("effort", "medium"))
        user = SimUser(scenario, make_live_provider(agent.get("model"), "low"))
    else:
        def make_brain():
            return MockBrain(agent.get("profile", {}), rng, ground_truth,
                             oracle=lambda oid: env.get_order(int(oid)))
        user = SimUser(scenario, None)

    ctx = RunContext(tracer=tracer, proxy=proxy, user=user, make_brain=make_brain, config=agent,
                     simulated=not live and agent["orchestration"] != "http", live=lv)
    t0 = time.time()
    error = None
    try:
        final = ORCHESTRATIONS[agent["orchestration"]](agent).run(ctx)
        lv.check()
    except livehub.Cancelled:
        lv.stopped = True
        livehub.bind(None)
        if not livehub.is_closed(lv.key):
            livehub.publish(lv.key, {"kind": "stopped", "run_id": run_id})
            livehub.close(lv.key)
        raise
    except Exception as e:  # noqa: BLE001
        final = ""
        error = f"{type(e).__name__}: {e}"
        tracer.emit("fault", "agent_crash", agent=agent["name"], status="error", detail=error,
                    traceback=traceback.format_exc()[-2000:])
    wall_ms = (time.time() - t0) * 1000
    tracer.emit("final_response", "final_response", agent=agent["name"], text=final)
    tracer.finish()
    final_snap = env.snapshot()
    events = tracer.to_list()

    run = {
        "id": run_id, "job_id": job_id, "agent_id": agent["id"], "agent_name": agent["name"],
        "agent_version": agent.get("version"), "orchestration": agent["orchestration"],
        "scenario_id": scenario["id"], "scenario_name": scenario["name"], "base_id": scenario.get("base_id"),
        "category": scenario.get("category"), "trial": trial, "seed": seed, "provider": provider,
        "model": f"external: {agent.get('endpoint')}" if external else
                 (live_model(agent.get("model")) if live else "mock (simulated)"),
        "interventions": interventions or [], "replay_of": replay_of,
        "final_response": final, "error": error, "events": events,
        "initial_state": initial, "final_state": final_snap,
        "conversation": user.history,
        "ground_truth": ground_truth if provider == "mock" and agent["orchestration"] != "http" else None,
        "scenario": scenario,
    }
    evaluation = evaluate(scenario, events, final, initial, final_snap)
    if error:
        run["diagnosis"] = error_diagnosis(evaluation, events, error)
    else:
        judge = make_live_provider(agent.get("model"), "low") if live else None
        run["diagnosis"] = build_diagnosis(run, evaluation, judge)
    run["passed"] = evaluation["passed"] and not error
    tool_events = [e for e in events if e["type"] == "tool_call"]
    tool_ms = sum((e["attributes"].get("simulated_latency_ms") or e["attributes"].get("latency_ms") or 0)
                  for e in tool_events)
    u = ctx.usage
    run["metrics"] = {
        "latency_ms": round(u["llm_latency_ms"] + tool_ms, 1) if ctx.simulated else round(wall_ms, 1),
        "latency_simulated": ctx.simulated,
        "wall_ms": round(wall_ms, 1),
        "input_tokens": u["input_tokens"], "output_tokens": u["output_tokens"],
        "cost_usd": round(u["cost_usd"], 6), "cost_estimated": ctx.simulated,
        "llm_calls": u["llm_calls"], "tool_calls": len(tool_events),
        "steps": sum(1 for e in events if e["type"] in ("tool_call", "llm_call", "handoff")),
    }
    run["diagnosis_check"] = score_diagnosis(run)
    livehub.bind(None)
    if livehub.is_cancelled(run_id, job_id):   # stopped while the result was being judged
        raise livehub.Cancelled()
    lv.done(db.summary(run))
    return run


def error_hint(error: str) -> str:
    e = error.lower()
    if "daily quota" in e or "perday" in e:
        return ("The provider's free daily quota for this model is used up (your key is fine). Gemini's resets at "
                "midnight Pacific time, which is 1:30 PM in India. Until then, switch SAMIKSHA_MODEL to another model "
                "(each has its own quota) or run in Mock mode.")
    if "429" in e or "resource_exhausted" in e or "rate limit" in e or "rate_limit" in e:
        return ("The provider rate-limited the run (free tiers allow only a few requests per minute). "
                "Wait a minute, then run fewer scenarios or trials at once.")
    if "404" in e and ("model" in e or "not found" in e):
        return ("The provider doesn't offer this model (it was retired or the name is wrong). "
                "Change SAMIKSHA_MODEL in .env to a current model and restart.")
    if "credit balance" in e or "billing" in e or "insufficient_quota" in e or "quota" in e:
        return "The LLM provider account has no credit left. Add credits (Anthropic: console.anthropic.com > Plans & Billing) or switch to another key, then re-run."
    if "401" in e or "authentication" in e or "invalid x-api-key" in e or "api key" in e:
        return "The API key was rejected. Check the key in .env and restart the server."
    if "connect" in e or "timeout" in e or "timed out" in e:
        return "The provider or agent endpoint could not be reached. Check the network or the endpoint URL."
    return "The run crashed before the agent finished, so its behaviour could not be evaluated. See the error text."


def error_diagnosis(evaluation: dict, events: list[dict], error: str) -> dict:
    """A crashed run is an infrastructure problem, not an agent failure: say so instead of blaming the agent."""
    crash = next((e for e in events if e["type"] == "fault" and e["name"] == "agent_crash"), None)
    step = sum(1 for e in events if e["type"] in ("user_message", "agent_message", "tool_call", "handoff", "plan",
                                                     "final_response", "fault", "intervention")
               and (crash is None or e["seq"] <= crash["seq"]))
    ff = {"type": "run_error", "category": "infrastructure", "layer": "outcome",
          "title": "Run aborted: provider or infrastructure error", "message": error[:500], "evidence": {"error": error},
          "proof": "proven", "attributable": False, "event_id": crash["event_id"] if crash else None,
          "seq": crash["seq"] if crash else 0, "step": step, "component": crash.get("agent") if crash else None,
          "consequence": False}
    return {**evaluation, "passed": False, "first_failure": ff, "findings": [ff], "secondary_types": [],
            "root_cause": {"proven": f"Step {step}: the run stopped with an error. {error[:300]}",
                           "inferred": error_hint(error), "inferred_by": "heuristic"},
            "recommendations": [], "infrastructure_error": True}


def score_diagnosis(run: dict) -> dict | None:
    """Compare the diagnosis to the seeded ground truth (mock runs only)."""
    gt = run.get("ground_truth")
    if gt is None:
        return None
    ff = (run.get("diagnosis") or {}).get("first_failure")
    if not gt:
        return {"label": "true_negative" if not ff else "unlabelled_failure", "correct": not ff}
    # With several seeded flaws in one run, naming the earliest observable one of them is correct.
    exp = next((g for g in gt if ff and ff["type"] in g["expected_types"]), gt[0])
    if not ff:
        return {"label": "missed", "correct": False, "expected": exp}
    type_ok = ff["type"] in exp["expected_types"]
    return {"label": "caught" if type_ok else "misclassified", "correct": type_ok, "expected": exp,
            "got": {"type": ff["type"], "step": ff["step"], "component": ff.get("component")}}


# ---------------- jobs ----------------
def _spawn(fn, *args) -> None:
    """Background thread that keeps the caller's workspace (context variables)."""
    threading.Thread(target=contextvars.copy_context().run, args=(fn, *args), daemon=True).start()


_jobs_lock = threading.Lock()


def start_job(agent_ids: list[str], scenario_ids: list[str], trials: int, seed: int, provider: str,
              label: str | None = None, meta: dict | None = None, pace: str = "instant") -> dict:
    provider = resolve_provider(provider)
    meta = {**(meta or {}), "pace": pace if provider == "mock" else "real"}
    job = {"id": "job_" + uuid.uuid4().hex[:8], "label": label or "Suite run", "agent_ids": agent_ids,
           "scenario_ids": scenario_ids, "trials": trials, "seed": seed, "provider": provider,
           "status": "running", "total": len(agent_ids) * len(scenario_ids) * trials, "done": 0,
           "created": time.time(), **meta}
    db.put_job(job)
    _active_jobs[job["id"]] = job
    _spawn(_run_job, job)
    return job


def _run_job(job: dict) -> None:
    agents = {a["id"]: a for a in db.get_agents()}
    tasks = [(agents[a], get_scenario(s), t) for a in job["agent_ids"] for s in job["scenario_ids"]
             for t in range(job["trials"]) if a in agents and get_scenario(s)]
    jkey = f"job:{job['id']}"
    livehub.publish(jkey, {"kind": "init", "job": job, "tasks": [
        {"key": f"{a['id']}|{s['id']}|{t}", "agent_id": a["id"], "scenario_id": s["id"], "scenario_name": s["name"],
         "category": s.get("category"), "trial": t} for a, s, t in tasks]})

    def one(task):
        a, s, t = task
        key = f"{a['id']}|{s['id']}|{t}"
        if livehub.is_cancelled(job["id"]):
            livehub.publish(jkey, {"kind": "result", "key": key, "run": None, "stopped": True})
            return
        rid = uuid.uuid4().hex[:10]
        livehub.publish(jkey, {"kind": "progress", "key": key, "run_id": rid, "status": "running", "detail": "starting"})
        try:
            r = execute_run(a, s, t, job["seed"], job["provider"], job["id"], run_id=rid,
                            pace=job.get("pace", "instant"), board_key=key)
        except livehub.Cancelled:   # stopped mid-run: not saved or counted, so it can't skew pass rates
            livehub.publish(jkey, {"kind": "result", "key": key, "run": None, "stopped": True})
            return
        except Exception as e:  # noqa: BLE001
            livehub.publish(jkey, {"kind": "result", "key": key, "run": None, "error": str(e)[:300]})
            _count()
            raise
        db.put_run(r)
        livehub.publish(jkey, {"kind": "result", "key": key, "run": db.summary(r)})
        _count()

    def _count():
        with _jobs_lock:
            job["done"] += 1
            if job["done"] % 5 == 0 or job["done"] == job["total"]:
                db.put_job(job)

    try:
        if job["provider"] == "mock":
            workers = 1 if job.get("pace", "instant") == "instant" else 8
        else:
            workers = {"anthropic": 4, "gemini": 1}.get(job["provider"], 2)   # Gemini free tier: few requests/min
        with ThreadPoolExecutor(workers) as ex:
            # Interleave agents so every column of the live board fills at once.
            order = sorted(tasks, key=lambda x: (x[2], job["scenario_ids"].index(x[1]["id"]) if x[1]["id"] in job["scenario_ids"] else 0))
            ctx = contextvars.copy_context()   # keep the visitor's workspace in worker threads
            list(ex.map(lambda task: ctx.copy().run(one, task), order))
        job["status"] = "stopped" if livehub.is_cancelled(job["id"]) else "done"
    except Exception as e:  # noqa: BLE001
        job["status"] = "error"
        job["error"] = str(e)
    job["finished"] = job.get("finished") if job["status"] == "stopped" and job.get("finished") else time.time()
    db.put_job(job)
    _active_jobs.pop(job["id"], None)
    livehub.publish(jkey, {"kind": "job_done", "job": job})
    livehub.close(jkey)


_active_jobs: dict[str, dict] = {}


def stop_job(jid: str) -> dict | None:
    """Stop at once: the suite is marked stopped now; runs still waiting on a model call
    finish in the background and are thrown away."""
    job = _active_jobs.get(jid) or db.get_job(jid)
    if not job:
        return None
    if job.get("status") == "running":
        livehub.cancel(jid)
        with _jobs_lock:
            job["status"] = "stopped"
            job["finished"] = time.time()
            db.put_job(job)
        livehub.publish(f"job:{jid}", {"kind": "job_done", "job": job})
    return job


def stop_run(rid: str) -> None:
    livehub.cancel(rid)
    key = f"run:{rid}"
    if not livehub.is_closed(key):
        livehub.publish(key, {"kind": "stopped", "run_id": rid})
        livehub.close(key)


# ---------------- counterfactual replay ----------------
ARG_TYPES = {"wrong_value", "wrong_entity", "stale_context", "hallucinated_argument", "manipulated_by_user",
             "refund_exceeds_total"}
GUARD_TYPES = {"required_check_skipped", "misread_result", "policy_violation", "duplicate_action"}


def intervention_for(run: dict) -> tuple[list[dict], str] | None:
    ff = (run.get("diagnosis") or {}).get("first_failure")
    if not ff:
        return None
    t, ev = ff["type"], ff["evidence"]
    if t in ARG_TYPES:
        arg = ev.get("arg") or ("amount" if t in ("manipulated_by_user", "refund_exceeds_total") else "order_id")
        frm = ev.get("value", ev.get("amount"))
        to = ev.get("expected")
        if t in ("manipulated_by_user", "refund_exceeds_total") and to is None:
            to = ev.get("allowed")
        if arg == "amount" and to is None:
            to = (run["scenario"]["constraints"]["expected_outcome"] or {}).get("amount")
        if frm is None or to is None:
            return None
        return ([{"type": "rewrite_value", "arg": arg, "from": frm, "to": to}],
                f"Replace {arg}={frm} with {to} wherever the agent passes it to a tool")
    if t in GUARD_TYPES:
        return ([{"type": "guard_eligibility"}],
                "Insert a mandatory check_eligibility before every refund/cancel and block it if not eligible")
    if t in ("ignored_tool_error",):
        return ([{"type": "auto_retry"}], "Retry the failed tool call once, as a correct agent would")
    if t in ("false_success_claim", "task_not_completed", "failure_not_communicated", "partial_completion"):
        return ([{"type": "auto_retry"}, {"type": "verify_and_retry"}],
                "Verify every action against the database and re-execute it if it did not persist")
    return None


def replay(run: dict) -> dict:
    iv = intervention_for(run)
    if not iv:
        return {"status": "unsupported", "message": "No automatic intervention exists for this failure type."}
    interventions, description = iv
    agent = db.get_agent(run["agent_id"])
    prov = run["provider"] if run["provider"] == "mock" else resolve_provider("live")
    new = execute_run(agent, run["scenario"], run["trial"], run["seed"], prov, None,
                      interventions, replay_of=run["id"])
    db.put_run(new)
    orig_type = run["diagnosis"]["first_failure"]["type"]
    new_types = {f["type"] for f in new["diagnosis"]["findings"] if f["attributable"]}
    if new["passed"]:
        verdict = "confirmed"
        msg = f"With the intervention the run passes. '{orig_type}' is CONFIRMED as the cause of the failure."
    elif orig_type not in new_types:
        verdict = "partially_confirmed"
        nf = new["diagnosis"]["first_failure"]
        msg = (f"The original failure is gone, but the run still fails at a different point "
               f"({nf['title']}, step {nf['step']}). There is more than one independent cause.")
    else:
        verdict = "not_confirmed"
        msg = "The failure persists with the intervention, so this is not the (only) cause."
    return {"status": "ok", "verdict": verdict, "message": msg, "intervention": interventions,
            "description": description, "replay_run_id": new["id"], "replay_passed": new["passed"],
            "original_run_id": run["id"]}


# ---------------- fix -> verify experiments ----------------
def create_fixed_agent(agent_id: str, fixes: list[str]) -> dict:
    base = db.get_agent(agent_id)
    new = apply_fixes(base, fixes)
    versions = [a for a in db.get_agents() if a.get("lineage", a["id"]) == base.get("lineage", base["id"])]
    new["version"] = max(a.get("version", 1) for a in versions) + 1
    new["lineage"] = base.get("lineage", base["id"])
    new["id"] = f"{new['lineage']}-v{new['version']}"
    new["parent_id"] = base["id"]
    new["description"] = f"{base['name']} v{new['version']}: + " + ", ".join(fixes)
    new["builtin"] = False
    db.put_agent(new)
    return new


def start_live_run(agent_id: str, scenario_id: str, provider: str, pace: str, trial: int = 0, seed: int = 7) -> str:
    agent, scen = db.get_agent(agent_id), get_scenario(scenario_id)
    if not agent or not scen:
        raise KeyError("agent or scenario not found")
    provider = resolve_provider(provider)
    rid = uuid.uuid4().hex[:10]
    livehub.publish(f"run:{rid}", {"kind": "queued", "run_id": rid})

    def go():
        try:
            db.put_run(execute_run(agent, scen, trial, seed, provider, None, run_id=rid, pace=pace))
        except livehub.Cancelled:
            pass   # execute_run already told the stream it stopped
        except Exception as e:  # noqa: BLE001
            livehub.publish(f"run:{rid}", {"kind": "error", "error": f"{type(e).__name__}: {e}"[:400]})
            livehub.close(f"run:{rid}")
    _spawn(go)
    return rid

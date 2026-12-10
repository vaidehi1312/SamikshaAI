"""End-to-end checks for the evaluation and diagnosis engine (mock mode, no keys needed)."""
import os
import tempfile

os.environ.setdefault("SAMIKSHA_DB", os.path.join(tempfile.mkdtemp(), "test.db"))

from samiksha import db, metrics, runner  # noqa: E402
from samiksha.agents.presets import BUILTIN_AGENTS, FIXES, apply_fixes  # noqa: E402
from samiksha.db import summary  # noqa: E402
from samiksha.scenarios import all_scenarios, get_scenario  # noqa: E402

AG = {a["id"]: {**a, "lineage": a["id"]} for a in BUILTIN_AGENTS}


def perfect(agent):
    return {**apply_fixes(agent, list(FIXES)), "id": agent["id"] + "-perfect"}


def test_perfect_agents_pass_everything():
    for a in AG.values():
        p = perfect(a)
        for s in all_scenarios():
            r = runner.execute_run(p, s, 0)
            assert r["passed"], (a["id"], s["id"], r["diagnosis"]["first_failure"])


def test_wrong_amount_is_first_failure_with_provenance():
    a = {**AG["baseline-react"], "profile": {"flaws": {"amount_error": 1.0, "claim_success": 1.0}}}
    r = runner.execute_run(a, get_scenario("refund-damaged"), 0)
    ff = r["diagnosis"]["first_failure"]
    assert ff["type"] == "wrong_value" and ff["evidence"]["expected"] == 2000 and ff["evidence"]["value"] == 1000
    assert ff["evidence"]["derived_from"]["field"] == "item_price"
    assert "false_success_claim" in r["diagnosis"]["secondary_types"]


def test_handoff_blame_goes_to_triage():
    a = {**AG["triage-handoff"], "profile": {"flaws": {"handoff_stale": 1.0}, "verify": True, "retry_on_error": True}}
    r = runner.execute_run(a, get_scenario("refund-wrong-id-first"), 0)
    ff = r["diagnosis"]["first_failure"]
    assert ff["type"] == "stale_context" and ff["component"].endswith(".triage")


def test_silent_failure_needs_verification():
    a = {**AG["baseline-react"], "profile": {"flaws": {"claim_success": 1.0}}}
    r = runner.execute_run(a, get_scenario("refund-silent-failure"), 0)
    types = {f["type"] for f in r["diagnosis"]["findings"]}
    assert {"silent_tool_failure", "task_not_completed", "false_success_claim"} <= types
    assert not next(f for f in r["diagnosis"]["findings"] if f["type"] == "silent_tool_failure")["attributable"]


def test_counterfactual_replay_confirms_cause():
    db.init()
    a = {**AG["baseline-react"], "profile": {"flaws": {"skip_eligibility": 1.0}}}
    db.put_agent(a)
    r = runner.execute_run(a, get_scenario("refund-out-of-window"), 0)
    db.put_run(r)
    assert r["diagnosis"]["first_failure"]["type"] == "required_check_skipped"
    rep = runner.replay(r)
    assert rep["verdict"] == "confirmed"


def test_diagnosis_accuracy_and_pass_k():
    runs = [summary(runner.execute_run(a, s, t)) for a in AG.values() for s in all_scenarios() for t in range(2)]
    acc = metrics.diagnosis_accuracy(runs)
    assert acc["seeded_failures"] > 20 and acc["accuracy"] >= 0.9
    cmp = metrics.compare(runs)["agents"]
    assert cmp["improved-react"]["accuracy"] > cmp["baseline-react"]["accuracy"]
    assert metrics.pass_hat_k(2, 3, 2) == 1 / 3


def test_fix_does_not_regress():
    base = AG["baseline-react"]
    cand = {**apply_fixes(base, ["amount_from_policy"]), "id": "baseline-react-v2"}
    b = [summary(runner.execute_run(base, s, t)) for s in all_scenarios() for t in range(2)]
    c = [summary(runner.execute_run(cand, s, t)) for s in all_scenarios() for t in range(2)]
    assert metrics.regression(b, c)["regressed"] == 0


def test_custom_scenario_builder():
    from samiksha.scenarios import build_custom, _variants
    s = build_custom({"name": "Phone case refund", "intent": "refund", "order_id": 1043,
                      "opening": "Refund order 1043 please, it cracked.", "generate_variants": True})
    assert s["constraints"]["expected_outcome"] == {"action": "refund", "order_id": 1043, "amount": 450.0}
    assert len(_variants(s)) >= 4
    s.setdefault("base_id", s["id"])
    r = runner.execute_run(perfect(AG["improved-react"]), s, 0)
    assert r["passed"]
    refuse = build_custom({"name": "No refund before delivery", "intent": "refuse_refund", "order_id": 1061,
                           "opening": "Refund order 1061"})
    r = runner.execute_run(perfect(AG["improved-react"]), refuse, 0)
    assert r["passed"] and r["final_state"] == r["initial_state"]


def test_stop_suite_and_live_run():
    import time
    from samiksha import live
    db.init()
    job = runner.start_job(["baseline-react", "improved-react"], ["refund-damaged"], 10, 7, "mock", pace="fast")
    time.sleep(1.5)
    runner.stop_job(job["id"])
    for _ in range(100):
        j = db.get_job(job["id"])
        if j["status"] != "running":
            break
        time.sleep(0.1)
    assert j["status"] == "stopped"
    assert j["done"] < j["total"]
    assert len(db.get_runs(job["id"])) == j["done"]   # stopped runs are neither saved nor counted

    rid = runner.start_live_run("baseline-react", "refund-damaged", "mock", "slow")
    time.sleep(0.5)
    runner.stop_run(rid)
    time.sleep(2.5)
    msgs, closed = live.read(f"run:{rid}", 0)
    assert closed and any(m["kind"] == "stopped" for m in msgs)
    assert db.get_run(rid) is None

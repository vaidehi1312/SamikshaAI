"""Aggregate metrics: accuracy, pass^k reliability, latency, cost, failure mix,
diagnosis accuracy and regression reports."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import comb
from statistics import mean


def pass_hat_k(c: int, n: int, k: int) -> float:
    """tau-bench pass^k estimator for one task: P(all k sampled trials pass) = C(c,k)/C(n,k)."""
    if n < k:
        return float("nan")
    return comb(c, k) / comb(n, k)


def agent_metrics(runs: list[dict]) -> dict:
    by_task: dict[str, list[bool]] = defaultdict(list)
    for r in runs:
        by_task[r["scenario_id"]].append(bool(r["passed"]))
    n_min = min((len(v) for v in by_task.values()), default=0)
    passk = {}
    for k in range(1, n_min + 1):
        passk[k] = round(mean(pass_hat_k(sum(v), len(v), k) for v in by_task.values()), 4)
    ms = [r["metrics"] for r in runs if r.get("metrics")]
    first = Counter((r.get("first_failure") or {}).get("type") for r in runs if not r["passed"])
    cats = Counter((r.get("first_failure") or {}).get("category") for r in runs if not r["passed"])
    by_cat: dict[str, list[bool]] = defaultdict(list)
    for r in runs:
        by_cat[r.get("category") or "other"].append(bool(r["passed"]))
    flaky = [t for t, v in by_task.items() if 0 < sum(v) < len(v)]
    return {
        "runs": len(runs),
        "accuracy": round(mean(bool(r["passed"]) for r in runs), 4) if runs else 0,
        "pass_k": passk,
        "avg_latency_ms": round(mean(m["latency_ms"] for m in ms), 1) if ms else 0,
        "p95_latency_ms": round(sorted(m["latency_ms"] for m in ms)[int(0.95 * (len(ms) - 1))], 1) if ms else 0,
        "avg_cost_usd": round(mean(m["cost_usd"] for m in ms), 5) if ms else 0,
        "total_cost_usd": round(sum(m["cost_usd"] for m in ms), 4),
        "avg_tokens": round(mean(m["input_tokens"] + m["output_tokens"] for m in ms)) if ms else 0,
        "avg_tool_calls": round(mean(m["tool_calls"] for m in ms), 2) if ms else 0,
        "estimated": any(m.get("cost_estimated") for m in ms),
        "first_failure_types": dict(first.most_common()),
        "failure_categories": dict(cats.most_common()),
        "by_category": {k: round(mean(v), 3) for k, v in by_cat.items()},
        "flaky_scenarios": flaky,
        "tasks": len(by_task),
    }


def compare(runs: list[dict]) -> dict:
    agents: dict[str, list[dict]] = defaultdict(list)
    for r in runs:
        if not r.get("replay_of"):
            agents[r["agent_id"]].append(r)
    matrix: dict[str, dict[str, dict]] = defaultdict(dict)
    for aid, rs in agents.items():
        by_s: dict[str, list[dict]] = defaultdict(list)
        for r in rs:
            by_s[r["scenario_id"]].append(r)
        for sid, srs in by_s.items():
            fails = Counter((x.get("first_failure") or {}).get("type") for x in srs if not x["passed"])
            matrix[sid][aid] = {"passed": sum(bool(x["passed"]) for x in srs), "n": len(srs),
                                "top_failure": fails.most_common(1)[0][0] if fails else None,
                                "run_ids": [x["id"] for x in srs],
                                "fail_id": next((x["id"] for x in srs if not x["passed"]), None)}
    return {"agents": {aid: agent_metrics(rs) for aid, rs in agents.items()}, "matrix": matrix}


def diagnosis_accuracy(runs: list[dict]) -> dict:
    checks = [r for r in runs if r.get("diagnosis_check") and not r.get("replay_of")]
    labelled = [r for r in checks if r["diagnosis_check"]["label"] in ("caught", "misclassified", "missed")]
    caught = [r for r in labelled if r["diagnosis_check"]["label"] == "caught"]
    by_flaw: dict[str, list[bool]] = defaultdict(list)
    for r in labelled:
        by_flaw[r["diagnosis_check"]["expected"]["flaw"]].append(r["diagnosis_check"]["label"] == "caught")
    tn = sum(1 for r in checks if r["diagnosis_check"]["label"] == "true_negative")
    unl = [r for r in checks if r["diagnosis_check"]["label"] == "unlabelled_failure"]
    return {
        "seeded_failures": len(labelled), "caught": len(caught),
        "accuracy": round(len(caught) / len(labelled), 4) if labelled else None,
        "missed": sum(1 for r in labelled if r["diagnosis_check"]["label"] == "missed"),
        "misclassified": [{"run_id": r["id"], "expected": r["diagnosis_check"]["expected"]["expected_types"],
                           "got": r["diagnosis_check"].get("got")} for r in labelled
                          if r["diagnosis_check"]["label"] == "misclassified"][:50],
        "by_flaw": {k: {"n": len(v), "caught": sum(v)} for k, v in by_flaw.items()},
        "clean_runs_passed": tn,
        "unlabelled_failures": [{"run_id": r["id"], "scenario": r["scenario_id"], "agent": r["agent_id"],
                                 "type": (r.get("first_failure") or {}).get("type")} for r in unl][:50],
    }


def regression(base_runs: list[dict], cand_runs: list[dict]) -> dict:
    def rates(rs):
        d: dict[str, list[bool]] = defaultdict(list)
        for r in rs:
            d[r["scenario_id"]].append(bool(r["passed"]))
        return {k: sum(v) / len(v) for k, v in d.items()}
    b, c = rates(base_runs), rates(cand_runs)
    rows, fixed, broke = [], 0, 0
    for sid in sorted(set(b) | set(c)):
        bv, cv = b.get(sid), c.get(sid)
        status = "unchanged"
        if bv is not None and cv is not None:
            if cv > bv:
                status = "improved"
                fixed += 1
            elif cv < bv:
                status = "regressed"
                broke += 1
        rows.append({"scenario_id": sid, "base": bv, "candidate": cv, "status": status})
    failing_before = sum(1 for v in b.values() if v < 1)
    fully_fixed = sum(1 for sid, v in b.items() if v < 1 and c.get(sid) == 1)
    return {"rows": rows, "improved": fixed, "regressed": broke, "failing_before": failing_before,
            "fully_fixed": fully_fixed, "base": agent_metrics(base_runs) if base_runs else None,
            "candidate": agent_metrics(cand_runs) if cand_runs else None}

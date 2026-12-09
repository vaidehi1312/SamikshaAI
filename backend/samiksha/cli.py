"""Headless suite run: python -m samiksha.cli [--trials 3] [--provider auto|mock|live] [--base-only]"""
from __future__ import annotations

import argparse
import json

from . import metrics
from .agents.presets import BUILTIN_AGENTS
from .db import summary
from .runner import execute_run, resolve_provider
from .scenarios import all_scenarios


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--provider", default="mock")
    ap.add_argument("--base-only", action="store_true")
    ap.add_argument("--agents", default="")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    provider = resolve_provider(a.provider)
    agents = [x for x in BUILTIN_AGENTS if not a.agents or x["id"] in a.agents.split(",")]
    scen = all_scenarios(not a.base_only)
    runs = []
    for ag in agents:
        for s in scen:
            for t in range(a.trials):
                runs.append(summary(execute_run(ag, s, t, a.seed, provider)))
    cmp = metrics.compare(runs)
    print(f"provider={provider} scenarios={len(scen)} trials={a.trials} runs={len(runs)}\n")
    print(f"{'agent':<18}{'acc':>7}{'pass^1':>8}{'pass^k':>8}{'lat ms':>9}{'cost $':>10}  top failures")
    for aid, m in cmp["agents"].items():
        k = max(m["pass_k"]) if m["pass_k"] else 1
        print(f"{aid:<18}{m['accuracy']:>7.2f}{m['pass_k'].get(1, 0):>8.2f}{m['pass_k'].get(k, 0):>8.2f}"
              f"{m['avg_latency_ms']:>9.0f}{m['avg_cost_usd']:>10.4f}  {dict(list(m['first_failure_types'].items())[:3])}")
    acc = metrics.diagnosis_accuracy(runs)
    print(f"\nDiagnosis accuracy: caught {acc['caught']} of {acc['seeded_failures']} seeded failures "
          f"({(acc['accuracy'] or 0) * 100:.1f}%)")
    print(json.dumps({"by_flaw": acc["by_flaw"], "misclassified": acc["misclassified"][:8],
                      "unlabelled": acc["unlabelled_failures"][:8]}, indent=1))


if __name__ == "__main__":
    main()

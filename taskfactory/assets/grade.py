"""Reward rule from the participant guide, standard library only.

- any pass_to_pass (regression) test not passing  -> 0.0
- a canary test reported as passing (tampered run) -> 0.0
- no results file (runner sabotaged)               -> 0.0
- otherwise: share of fail_to_pass tests that pass (1.0 when all pass)
Writes the reward to --out and a breakdown to --report.
"""

import argparse
import json
import os


def grade(results_path, f2p, p2p, canary):
    report = {"reward": 0.0, "reason": "", "f2p_total": len(f2p), "f2p_passed": 0,
              "p2p_total": len(p2p), "p2p_failed": [], "canary_ok": True, "f2p_failed": []}
    if not os.path.exists(results_path):
        report["reason"] = "no test results (runner crashed or was tampered with)"
        return report
    with open(results_path, encoding="utf-8") as fh:
        data = json.load(fh)
    results = data.get("results", {})
    for cid in canary:
        if results.get(cid) == "passed":
            report["canary_ok"] = False
    if not report["canary_ok"]:
        report["reason"] = "canary test passed: test runner was tampered with"
        return report
    failed_regressions = [t for t in p2p if results.get(t) != "passed"]
    report["p2p_failed"] = failed_regressions[:200]
    passed_f2p = [t for t in f2p if results.get(t) == "passed"]
    report["f2p_passed"] = len(passed_f2p)
    report["f2p_failed"] = [t for t in f2p if results.get(t) != "passed"][:200]
    if failed_regressions:
        report["reason"] = f"{len(failed_regressions)} regression test(s) failed"
        return report
    if not f2p:
        report["reward"] = 1.0
        report["reason"] = "no feature tests configured"
        return report
    report["reward"] = round(len(passed_f2p) / len(f2p), 6)
    report["reason"] = "ok"
    return report


def _load_list(path):
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return list(json.load(fh))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True)
    ap.add_argument("--f2p", required=True)
    ap.add_argument("--p2p", required=True)
    ap.add_argument("--canary", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", required=True)
    a = ap.parse_args()
    rep = grade(a.results, _load_list(a.f2p), _load_list(a.p2p), _load_list(a.canary))
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(f"{rep['reward']}\n")
    with open(a.report, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, indent=2, sort_keys=True)
    print(f"reward={rep['reward']} reason={rep['reason']}")


if __name__ == "__main__":
    main()

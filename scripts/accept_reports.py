"""Strict, reproducible acceptance of three consecutive audited SIMPLE runs."""
import argparse
from decimal import Decimal
import json
from pathlib import Path
from benchmark_report import SCENARIOS


def totals(folder):
    report = json.loads((folder / "summary.json").read_text())["response"]["summary"]
    values = {(r["currency"], r["scenario"], r["bucket"]): (Decimal(r["npv"]), Decimal(r["delta"]))
              for r in report["totals"]}
    if len(values) != len(report["totals"]) or {key[1] for key in values} != SCENARIOS:
        raise ValueError(f"{folder}: duplicate totals or missing scenarios")
    return values


def acceptance(folders, reference):
    expected = totals(reference)
    results, configs, runs = [], set(), set()
    end = 0
    for folder in folders:
        timing = json.loads((folder / "timing.json").read_text())
        audit = json.loads((folder / "analytics.json").read_text())
        summary = json.loads((folder / "summary.json").read_text())
        run = timing["run"]
        runs.add(run["run_id"])
        configs.add(timing["config_sha256"])
        data = totals(folder)
        if data.keys() != expected.keys():
            raise ValueError(f"{folder}: inconsistent dimensions")
        changed = [key for key in expected if data[key] != expected[key]]
        passed = (not changed and timing["dispatch_ns"] >= end and timing["profile"] == "million"
                  and timing["seconds"] <= 100 and timing["deals_per_second"] >= 15000
                  and timing["oom_killed"] == 0 and run["total_deals"] == 1500000
                  and run["native_s3"] and run["results_ready"] and run["state"] == "succeeded"
                  and run["report_revision"] == summary["response"]["revision"]
                  and audit["run_id"] == run["run_id"] == summary["run_id"]
                  and audit["rows"] == timing["rows"] == 21000000)
        results.append(dict(run_id=run["run_id"], seconds=timing["seconds"],
                            changed_totals=len(changed), passed=passed,
                            max_npv_diff=str(max(abs(data[k][0]-expected[k][0]) for k in expected))))
        end = timing["summary_ns"]
    return dict(passed=len(folders)==len(runs)==3 and len(configs)==1 and all(r["passed"] for r in results),
                results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("folders", type=Path, nargs=3)
    args = parser.parse_args()
    verdict = acceptance(args.folders, args.reference)
    print(json.dumps(verdict, indent=2))
    raise SystemExit(0 if verdict["passed"] else 1)

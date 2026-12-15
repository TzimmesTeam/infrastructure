"""Run NT-01..04, single-factor tuning or three consecutive measurements."""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from check_worker_flow import compose
from portfolio import REPORT_PROFILES


def cases(mode, workers, active, batch, group, rows, planes):
    base = dict(NT_WORKERS=workers, NT_THREADS=8//workers, NT_ACTIVE=active,
                NT_BATCH=batch, NT_GROUP=group, NT_ROWS=rows, NT_PLANES=planes)
    if mode == "scale":
        for i, count in enumerate([1, 2, 4, 8], 1):
            yield f"NT-{i:02}", dict(base, NT_WORKERS=count, NT_THREADS=8//count, NT_ACTIVE=1)
    elif mode == "tune":
        for key, values in dict(NT_BATCH=[2048, 4096, 8192, 16384],
                                NT_GROUP=[1024, 2048, 4096], NT_ROWS=[512, 1024, 2048, 4096],
                                NT_PLANES=[1, 2, 3, 5], NT_ACTIVE=[1, 2, 4]).items():
            for value in values:
                config = dict(base, **{key: value})
                if config["NT_ACTIVE"] <= config["NT_THREADS"] and config["NT_GROUP"] <= config["NT_BATCH"]:
                    yield f"{key}-{value}", config
    else:
        for i in range(3):
            yield f"repeat-{i+1}", base


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["scale", "tune", "repeat"])
    parser.add_argument("--workers", type=int, choices=[1, 2, 4, 8], default=1)
    parser.add_argument("--deals", type=int, default=1500000)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", choices=REPORT_PROFILES, default="million")
    parser.add_argument("--compact-storage", action="store_true")
    for option, default in dict(active=1, batch=8192, group=2048, rows=2048, planes=5).items():
        parser.add_argument("--"+option, type=int, default=default)
    args = parser.parse_args()
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith(("irrbb-", "zimnt-")):
        parser.error("requires isolated irrbb- or zimnt- Compose project")
    if "benchmark.yaml" not in os.getenv("ZIMMES_COMPOSE_FILE", ""):
        parser.error("include benchmark.yaml")
    if args.active > 8//args.workers or args.group > args.batch:
        parser.error("invalid thread or row group budget")
    failed = False
    reference = None
    previous = None
    for name, config in cases(args.mode, args.workers, args.active, args.batch, args.group, args.rows, args.planes):
        folder = args.output / name
        folder.mkdir(parents=True)
        (folder / "config.json").write_text(json.dumps(config, indent=2))
        os.environ.update({k: str(v) for k, v in config.items()})
        if config != previous:
            compose("up", "-d", "--wait", "--pull", "never", "--no-deps",
                    "control-plane", "cashflow", "data-prep", timeout=180)
            compose("restart", "report-ui", timeout=60)
            # A cancelled LocalStack long poll can hold the next notification
            # for the entire 300 s visibility timeout when Data Prep is replaced.
            if previous is None or config["NT_GROUP"] != previous["NT_GROUP"]:
                time.sleep(20)
            previous = config
        run = subprocess.run([sys.executable, str(Path(__file__).with_name("benchmark_report.py")),
                              "--deals", str(args.deals), "--output", str(folder), "--profile", args.profile,
                              *(["--compact-storage"] if args.compact_storage else [])])
        timing = next(folder.glob("timing-*/timing.json"), None)
        if not timing:
            raise RuntimeError(f"{name} incomplete")
        result = json.loads(timing.read_text())
        summary = json.loads((timing.parent / "summary.json").read_text())["response"]["summary"]
        totals = (summary["rows"], summary["totals"])
        if reference is None:
            reference = totals
        if reference != totals:
            raise ValueError(f"{name} changed financial totals")
        failed |= run.returncode != 0
        print(name, result["seconds"], flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())

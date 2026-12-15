"""Inject one failure during a disposable benchmark and compare its published summary."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import URLError

from check_worker_flow import compose, request


def inject(fault):
    if fault == "worker":
        worker = compose("ps", "-q", "cashflow", capture=True).split()[0]
        subprocess.run(["docker", "stop", "-t", "0", worker], check=True)
        return worker
    if fault in ("control-plane", "reporter"):
        compose("restart", "-t", "1", "control-plane", timeout=60)
        compose("restart", "report-ui", timeout=60)
    if fault in ("minio", "nats"):
        try:
            compose("stop", "-t", "0", fault)
            time.sleep(2)
        finally:
            compose("start", fault, timeout=60)
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fault", choices=["worker", "reporter", "control-plane", "nats", "minio", "redelivery"])
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith(("irrbb-fault", "zimnt-fault")):
        parser.error("requires a disposable irrbb-fault or zimnt-fault project")
    if args.fault == "redelivery" and os.getenv("WORKER_TEST_DROP_ACK") != "true":
        parser.error("set WORKER_TEST_DROP_ACK=true before starting the fault stack")
    expected = json.loads((args.reference / "summary.json").read_text())["response"]["summary"]
    folder = args.output / args.fault
    folder.mkdir(parents=True)
    command = [sys.executable, str(Path(__file__).with_name("benchmark_report.py")),
               "--deals", str(expected["deals"]), "--output", str(folder), "--timeout", "480"]
    root = "http://127.0.0.1:" + os.getenv("REPORT_UI_PORT", "28082") + "/v1/runs"
    worker = None
    fired = False
    with subprocess.Popen(command) as child:
        try:
            while child.poll() is None:
                time.sleep(.1)
                sample = next(folder.glob("timing-*/portfolio.yml"), None)
                if not sample or fired:
                    continue
                try:
                    run = request(root + "?snapshot_id=" + sample.parent.name)
                except (URLError, TimeoutError):
                    continue
                if run["snapshot_id"] != sample.parent.name:
                    raise RuntimeError("wrong project")
                if run["state"] == ("reporting" if args.fault == "reporter" else "running"):
                    worker = inject(args.fault)
                    fired = True
        finally:
            if worker:
                subprocess.run(["docker", "start", worker], check=True)
    if not fired or not (sample.parent / "timing.json").exists():
        raise RuntimeError("fault missed or benchmark incomplete")
    actual = json.loads((sample.parent / "summary.json").read_text())["response"]["summary"]
    if any(actual[k] != expected[k] for k in ("rows", "deals", "totals")):
        raise RuntimeError("report changed under fault")
    if args.fault == "redelivery":
        events = (sample.parent / "events.log").read_text()
        for _ in range(30):
            logs = compose("logs", "cashflow", capture=True)
            if any("test redelivered task " in line and line.split()[-1] in events for line in logs.splitlines()):
                break
            time.sleep(1)
        else:
            raise RuntimeError("no confirmed redelivery")
    print(args.fault, "summary verified")


if __name__ == "__main__":
    main()

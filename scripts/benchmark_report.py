"""Measure dispatch to complete same-origin summary, on the Compose host."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from check_worker_flow import compose, request
from portfolio import write_portfolio


SCENARIOS = {"base", "flattener", "parallel_down", "parallel_up", "short_down", "short_up", "steepener"}


def measure(run, reading, events, deals):
    response = reading["response"]
    summary = response["summary"]
    if not (run.get("native_s3") and run["state"] == "succeeded" and run["results_ready"]
            and run["run_id"] == reading["run_id"] == summary["run_id"]
            and response["revision"] and response["revision"] == run["report_revision"]
            and run["total_deals"] == summary["deals"] == deals
            and summary["rows"] > 0 and summary["rows"] % len(SCENARIOS) == 0
            and {row["scenario"] for row in summary["totals"]} == SCENARIOS):
        raise RuntimeError("incomplete S3 summary")
    starts, accepted, tasks = {}, {}, set()
    winners = set()
    dispatches = 0
    for line in events:
        match = re.search(r"(dispatch|accepted)_s3 run_id=(\S+) task_id=(\S+) batch_id=(\S+) mono_ns=(\d+)", line)
        if not match or match[2] != run["run_id"]:
            continue
        kind, _, task, batch, ns = match.groups()
        if kind == "dispatch":
            dispatches += 1
            tasks.add((batch, task))
            starts[batch] = min(int(ns), starts.get(batch, int(ns)))
        else:
            if batch in accepted:
                raise RuntimeError("duplicate acceptance")
            winners.add((batch, task))
            accepted[batch] = int(ns)
    end = reading["summary_ns"]
    if not winners <= tasks or not starts or len(starts) != run["total_batches"] or starts.keys() != accepted.keys():
        raise RuntimeError("incomplete batch timings")
    if any(not starts[b] < accepted[b] <= end for b in starts):
        raise RuntimeError("invalid monotonic timestamps")
    slowest = max(starts, key=lambda b: accepted[b] - starts[b])
    first = min(starts.values())
    elapsed = (end - first) / 1e9
    return dict(run=run, dispatch_ns=first, summary_ns=end, seconds=elapsed,
                rows=summary["rows"], dispatches=dispatches, retries=len(tasks)-len(starts),
                republishes=dispatches-len(tasks), slowest_batch=slowest,
                slowest_seconds=(accepted[slowest]-starts[slowest])/1e9,
                deals_per_second=deals/elapsed, within_100s=elapsed <= 100)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deals", type=int, default=1500000)
    parser.add_argument("--profile", choices=["million", "ordinary"], default="million")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--output", type=Path, default=Path("timings"))
    args = parser.parse_args()
    project = os.getenv("COMPOSE_PROJECT_NAME", "")
    if not project or project == "zimmes-baseline":
        parser.error("use an isolated Compose project")
    if args.deals > 100000 and (args.profile != "million" or shutil.disk_usage(".").free < 30 << 30):
        parser.error("large runs require compact inputs and 30 GiB free")
    ui = "http://127.0.0.1:" + os.getenv("REPORT_UI_PORT", "28082")
    snapshot = "timing-" + uuid4().hex
    output = args.output / snapshot
    images = compose("images", "--format", "json", capture=True)
    output.mkdir(parents=True)
    (output / "images.json").write_text(images)
    config_hash = hashlib.sha256(compose("config", capture=True).encode()).hexdigest()
    hardware = subprocess.check_output(["docker", "info", "--format",
        "{{.Architecture}} {{.NCPU}} CPUs {{.MemTotal}} bytes"], text=True).strip()
    containers = subprocess.check_output(["docker", "ps", "-q", "--filter",
        f"label=com.docker.compose.project={project}"], text=True).split()
    if not containers:
        raise RuntimeError("no benchmark containers")
    probe = Path(__file__).with_name("summary_probe.py").read_text()
    with tempfile.TemporaryDirectory() as folder, (output / "stats.jsonl").open("w") as log:
        config = Path(folder) / "portfolio.yml"
        write_portfolio(config, args.profile, snapshot, args.deals)
        config.chmod(0o644)
        shutil.copy(config, output)
        monitor = subprocess.Popen(["docker", "stats", "--format", "{{json .}}", *containers], stdout=log)
        try:
            compose("run", "--rm", "--no-deps", "--pull", "never", "-T",
                    "-v", f"{config}:/portfolio.yml:ro", "generator", "-config", "/portfolio.yml",
                    timeout=args.timeout)
            sample = compose("exec", "-T", "curves", "python", "-c", probe, snapshot,
                             str(args.timeout), capture=True, timeout=args.timeout + 10)
        finally:
            monitor.terminate()
            monitor.wait(timeout=10)
    # Docker stats emits terminal control sequences even with redirected JSON.
    stats = output / "stats.jsonl"
    clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", stats.read_text())
    stats.write_text("".join(line for line in clean.splitlines(True) if line.strip()))
    (output / "summary.json").write_text(sample)
    reading = json.loads(sample)
    run = request(ui + "/v1/runs/" + reading["run_id"])
    if run["snapshot_id"] != snapshot:
        raise RuntimeError("wrong UI project")
    logs = compose("logs", "--no-color", "control-plane", capture=True, timeout=120)
    events = [line for line in logs.splitlines() if "run_id=" + run["run_id"] in line]
    (output / "events.log").write_text("\n".join(events))
    result = measure(run, reading, events, args.deals)
    result.update(profile=args.profile, hardware=hardware, config_sha256=config_hash,
                  target_passed=args.deals == 1_500_000 and result["within_100s"])
    (output / "timing.json").write_text(json.dumps(result, indent=2))
    print(output, result["seconds"], "seconds")
    if not result["within_100s"]:
        raise SystemExit("100-second target missed")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.stderr or f"{error.cmd[0]} exited with code {error.returncode}") from error

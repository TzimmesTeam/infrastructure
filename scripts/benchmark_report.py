"""Measure dispatch to complete same-origin summary, on the Compose host."""
import argparse
from collections import Counter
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
from portfolio import REPORT_PROFILES, write_portfolio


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


def profile(events, logs, seconds):
    starts = {}
    for line in events:
        match = re.search(r"dispatch_s3 .*task_id=(\S+) .*mono_ns=(\d+)", line)
        if match:
            task, ns = match.groups()
            starts[task] = min(starts.get(task, int(ns)), int(ns))
    workers = Counter()
    totals = Counter()
    waits = []
    selected = []
    for line in logs.splitlines():
        task = re.search(r"task_id=(\S+)", line)
        if not task or task[1] not in starts:
            continue
        selected.append(line)
        start = re.search(r"start_ns=(\d+)", line)
        if start:
            waits.append((int(start[1]) - starts[task[1]]) / 1e6)
            workers[line.split()[0]] += 1
    for line in selected + events:
        for key, value in re.findall(r"(\w+_(?:us|bytes))=(\d+)", line):
            if key != "arrow_peak_bytes":
                totals[key] += int(value)
    return selected, dict(tasks_by_worker=workers, dispatch_to_worker_ms=waits,
                          stage_sums=totals, uploaded_bytes_per_second=totals["upload_bytes"]/seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deals", type=int, default=1500000)
    parser.add_argument("--profile", choices=REPORT_PROFILES, default="million")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--output", type=Path, default=Path("timings"))
    parser.add_argument("--compact-storage", action="store_true",
                        help="SIMPLE only, budget 2 KiB per deal plus 10 GiB of free space")
    args = parser.parse_args()
    project = os.getenv("COMPOSE_PROJECT_NAME", "")
    if not project or project == "zimmes-baseline":
        parser.error("use an isolated Compose project")
    required = 30 << 30
    if args.deals <= 0:
        parser.error("deals must be positive")
    if args.profile != "million":
        # Conservative planning from the 256-deal probes. A 40-year monthly
        # schedule can emit over 10,000 scenario rows per deal.
        per_deal = 2 << 20 if args.profile in {"heavy", "dense"} else 128 << 10
        required += per_deal * args.deals
    if args.compact_storage:
        if args.profile != "million" or args.deals > 1_500_000:
            parser.error("compact storage requires at most 1.5M short SIMPLE deals")
        required = (10 << 30) + 2048 * args.deals
    if args.deals > 100000 and shutil.disk_usage(".").free < required:
        parser.error(f"this profile requires {required / 2**30:.2f} GiB free")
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
    workers = compose("logs", "--no-color", "cashflow", capture=True, timeout=120)
    selected, metrics = profile(events, workers, result["seconds"])
    (output / "workers.log").write_text("\n".join(selected))
    result.update(metrics)
    result["oom_killed"] = subprocess.check_output(
        ["docker", "inspect", "--format", "{{.State.OOMKilled}}", *containers],
        text=True).split().count("true")
    result.update(profile=args.profile, hardware=hardware, config_sha256=config_hash,
                  target_passed=args.deals == 1_500_000 and result["within_100s"] and not result["oom_killed"])
    (output / "timing.json").write_text(json.dumps(result, indent=2))
    print(output, result["seconds"], "seconds")
    if result["oom_killed"]:
        raise SystemExit("OOM detected")
    if not result["within_100s"]:
        raise SystemExit("100-second target missed")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.stderr or f"{error.cmd[0]} exited with code {error.returncode}") from error

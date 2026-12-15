#!/usr/bin/env python3
"""Exercise Data Prep, JetStream, and the worker through the accepted PostgreSQL results."""

import argparse
import csv
import hashlib
import itertools
import json
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from portfolio import DEAL_COUNTS, REPORT_DATE, INFRA, write_portfolio

COMPOSE = ["docker", "compose"]
if os.getenv("ZIMMES_COMPOSE_FILE"):
    for path in os.environ["ZIMMES_COMPOSE_FILE"].split(os.pathsep):
        COMPOSE.extend(["-f", path])
else:
    COMPOSE.extend(["-f", str(INFRA / "devops/apps/compose.yaml")])


def request(url, data=None):
    body = json.dumps(data).encode() if data is not None else None
    with urlopen(Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=5) as response:
        response_data = response.read()
        return json.loads(response_data) if response_data else {}


def wait_for(check, deadline, label):
    last_error = None
    while time.monotonic() < deadline:
        try:
            result = check()
            if result is not None:
                return result
        except HTTPError as error:
            if error.code not in {404, 502, 503, 504}:
                raise
            last_error = error
        except URLError as error:
            last_error = error
        time.sleep(0.5)
    raise RuntimeError(f"timed out waiting for {label}" + (f": {last_error}" if last_error else ""))


def compose(*arguments, capture=False, timeout=30):
    return subprocess.run(
        [*COMPOSE, *arguments], check=True, timeout=timeout, text=True, capture_output=capture,
    ).stdout


def postgres_arguments(sql, role):
    return ["exec", "-T", "-e", f"PGPASSWORD={role}", "postgres", "psql", "-h", "127.0.0.1",
            "-XAt", "-v", "ON_ERROR_STOP=1", "-U", role, "-d", "control_plane", "-c", sql]


def postgres(sql, role="postgres", timeout=15):
    return compose(*postgres_arguments(sql, role), capture=True, timeout=timeout)


@contextmanager
def copy_result_rows(sql):
    with tempfile.TemporaryFile(mode="w+t", newline="") as file:
        subprocess.run(
            [*COMPOSE, *postgres_arguments(sql, "zimmes_reader")],
            stdout=file, timeout=180, check=True,
        )
        file.seek(0)
        yield csv.reader(file)


def read_database(run_id):
    sql = f"""
        SELECT jsonb_build_object(
            'run', r.body,
            'batches', COALESCE((SELECT jsonb_agg(b.body ORDER BY b.seq)
              FROM cp_batches b WHERE b.run_id = r.id), '[]'::jsonb),
            'tasks', COALESCE((SELECT jsonb_agg(jsonb_build_object('state', t.state, 'payload', t.payload)
              ORDER BY (t.payload->>'attempt')::int, t.id)
              FROM cp_tasks t WHERE t.run_id = r.id), '[]'::jsonb)
        ) FROM cp_runs r WHERE r.id = '{run_id}'::uuid;
    """
    return json.loads(postgres(sql))


def read_results(run_id):
    # Query as the application reader so the check also covers access grants.
    accepted = json.loads(postgres(f"""
        WITH cashflow AS MATERIALIZED (
            SELECT * FROM worker_results.accepted_cashflow
            WHERE run_id = '{run_id}'
        ), pv AS MATERIALIZED (
            SELECT * FROM worker_results.accepted_pv
            WHERE run_id = '{run_id}'
        ), complete_flows AS (
            SELECT 1 FROM pv GROUP BY deal_id, flow_seq, batch_id, task_id HAVING count(*) = 7
        )
        SELECT jsonb_build_object(
            'cashflow', (SELECT count(*) FROM cashflow),
            'pv', (SELECT count(*) FROM pv),
            'deals', (SELECT count(DISTINCT deal_id) FROM cashflow),
            'first_id', (SELECT min(deal_id) FROM cashflow), 'last_id', (SELECT max(deal_id) FROM cashflow),
            'accepted_batches', (SELECT count(DISTINCT batch_id) FROM cashflow),
            'accepted_tasks', (SELECT count(DISTINCT task_id) FROM cashflow),
            'incomplete_flows', (SELECT count(*) FROM cashflow) - (SELECT count(*) FROM complete_flows),
            'nonfinite_results', (SELECT count(*) FROM pv
                WHERE amount IN ('NaN', 'Infinity', '-Infinity')
                   OR pv_amount IN ('NaN', 'Infinity', '-Infinity'))
        );
    """, role="zimmes_reader", timeout=90))
    attempts = json.loads(postgres(f"""
        SELECT COALESCE(jsonb_agg(to_jsonb(c) ORDER BY batch_id, task_id), '[]'::jsonb)
        FROM worker_results.completed_attempts c WHERE run_id = '{run_id}';
    """))
    return accepted | {"committed_attempts": attempts}


def read_large_results(run_id):
    # PV's foreign key and scoped seven-value scenario key bound each flow to
    # seven rows. Counting both tables avoids sorting every scenario row.
    result = json.loads(postgres(f"""
        WITH cf AS (
            SELECT count(*) AS flows, count(DISTINCT deal_id) AS deals, min(deal_id) AS first_id, max(deal_id) AS last_id,
                   count(DISTINCT batch_id) AS batches, count(DISTINCT task_id) AS tasks,
                   count(*) FILTER (WHERE amount IN ('NaN', 'Infinity', '-Infinity')
                       OR balance_after IN ('NaN', 'Infinity', '-Infinity')) AS invalid
            FROM worker_results.accepted_cashflow WHERE run_id = '{run_id}'
        ), pv AS (
            SELECT count(*) AS rows,
                   count(*) FILTER (WHERE pv_amount IN ('NaN', 'Infinity', '-Infinity')) AS invalid
            FROM worker_results.pv p
            JOIN public.cp_accepted_attempts a USING (run_id, batch_id, task_id)
            WHERE p.run_id = '{run_id}'
        )
        SELECT jsonb_build_object(
            'cashflow', cf.flows, 'pv', pv.rows, 'deals', cf.deals, 'first_id', cf.first_id, 'last_id', cf.last_id,
            'accepted_batches', cf.batches, 'accepted_tasks', cf.tasks,
            'incomplete_flows', 7 * cf.flows - pv.rows,
            'nonfinite_results', cf.invalid + pv.invalid,
            'committed_attempts', (SELECT COALESCE(jsonb_agg(to_jsonb(c) ORDER BY batch_id, task_id),
                                                '[]'::jsonb)
                FROM worker_results.completed_attempts c WHERE c.run_id = '{run_id}')
        ) FROM cf CROSS JOIN pv;
    """, timeout=900))
    if result["pv"]:
        postgres(f"SELECT 1 FROM worker_results.accepted_pv WHERE run_id = '{run_id}' LIMIT 1",
                 role="zimmes_reader")
    return result


def check_permissions():
    privileges = json.loads(postgres("""
        SELECT jsonb_build_object(
            'worker_can_write_pointer', has_table_privilege('zimmes_worker', 'cp_accepted_attempts', 'INSERT,UPDATE,DELETE'),
            'worker_can_update_attempt', has_table_privilege('zimmes_worker', 'worker_results.cashflow', 'UPDATE,DELETE'),
            'reader_can_read_attempts', has_table_privilege('zimmes_reader', 'worker_results.completed_attempts', 'SELECT')
                OR has_table_privilege('zimmes_reader', 'worker_results.cashflow', 'SELECT')
                OR has_table_privilege('zimmes_reader', 'worker_results.pv', 'SELECT'),
            'control_plane_can_write_attempt', has_table_privilege('zimmes_control_plane',
                'worker_results.completed_attempts', 'INSERT,UPDATE,DELETE')
        );
    """))
    if any(privileges.values()):
        raise RuntimeError(f"database grants exceed contract permissions: {privileges}")


def baseline_parity(run_id, profile, engine):
    folder = INFRA / "docs/baseline"
    if engine == "v2.1":
        folder /= "v2.1"
    elif engine not in ("v2", "", None):
        raise ValueError(f"unknown reference engine {engine}")
    baseline = json.loads((folder / f"{profile}.json").read_text())
    cashflow_query = f"""
        COPY (SELECT deal_id, payment_date, flow_type, amount, balance_after, accrual_days
              FROM worker_results.accepted_cashflow WHERE run_id = '{run_id}'
              ORDER BY deal_id, flow_seq) TO STDOUT WITH (FORMAT CSV);
    """
    cashflow = hashlib.sha256()
    with copy_result_rows(cashflow_query) as rows:
        for deal, group in itertools.groupby(rows, key=lambda row: row[0]):
            flows = [{"date": date, "type": kind, "amount": float(amount),
                      "balance_after": float(balance), "days": int(days)}
                     for _, date, kind, amount, balance, days in group]
            digest = hashlib.sha256(json.dumps(flows, separators=(",", ":"), allow_nan=False).encode())
            cashflow.update(f"{deal} {digest.hexdigest()}\n".encode())
    pv_query = f"""
        COPY (SELECT deal_id, payment_date, flow_type, pv_amount, balance_after,
                     payment_date - DATE '{REPORT_DATE}', scenario_code
              FROM worker_results.accepted_pv WHERE run_id = '{run_id}'
              ORDER BY deal_id::text COLLATE "C", scenario_code COLLATE "C", flow_seq)
        TO STDOUT WITH (FORMAT CSV);
    """
    pv = hashlib.sha256()
    with copy_result_rows(pv_query) as rows:
        for deal, date, kind, result, balance, days, scenario in rows:
            pv.update(f"{deal};{date};{kind};{float(result):.8f};{float(balance):.8f};{days};{scenario}\n".encode())
    return {
        "cashflow": {"actual": cashflow.hexdigest(), "expected": baseline["cashflow"][0]["sha256"]},
        "pv": {"actual": pv.hexdigest(), "expected": baseline["pv"]["sha256"]},
    }


def check_registration_replay(control, run):
    same = request(f"{control}/v1/runs", {"snapshot_id": run["snapshot_id"]})
    if same["run_id"] != run["run_id"] or same["state"] != run["state"]:
        raise RuntimeError("repeated registration changed the completed run")


@contextmanager
def hold_writes(deadline):
    application = f"zimmes-check-{uuid4().hex[:12]}"
    session = subprocess.Popen(
        [*COMPOSE, "exec", "-T", "postgres", "psql", "-XqAt", "-U", "postgres", "-d", "control_plane",
         "-c", f"SET application_name = '{application}'; BEGIN; "
               "LOCK TABLE worker_results.cashflow IN SHARE MODE; SELECT pg_sleep(60); ROLLBACK;"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        def lock_acquired():
            return postgres(f"""
                SELECT 1 FROM pg_locks l JOIN pg_stat_activity a USING (pid)
                WHERE a.application_name = '{application}' AND l.granted
                    AND l.relation = 'worker_results.cashflow'::regclass
            """).strip() or None

        wait_for(lock_acquired, deadline, "SQL write lock")
        yield
    finally:
        postgres(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = '{application}'")
        session.wait(timeout=10)


def consumer_info():
    durable = "cashflow-v3"
    data = json.loads(compose("exec", "-T", "nats", "wget", "-qO-",
                              "http://127.0.0.1:8222/jsz?streams=true&consumers=true", capture=True))
    for account in data.get("account_details", []):
        for stream in account.get("stream_detail", []):
            for consumer in stream.get("consumer_detail", []):
                if consumer["name"] == durable:
                    return consumer
    return None


def check_backpressure(run_id, deadline):
    configured = compose("exec", "-T", "cashflow", "printenv", "WORKER_MAX_ACTIVE", capture=True).strip()
    threads = int(compose("exec", "-T", "cashflow", "printenv", "WORKER_THREADS", capture=True))
    limit = int(configured) if configured else min(2, threads)

    def blocked():
        consumer = consumer_info()
        if consumer is None:
            return None
        active = consumer["num_ack_pending"]
        if active > limit:
            raise RuntimeError(f"pull exceeded active task limit ({active} > {limit})")
        if active == limit and consumer["num_pending"] > 0:
            return consumer
        return None

    budget = int(compose("exec", "-T", "cashflow", "printenv", "WORKER_MEMORY_BYTES", capture=True))

    def sample(consumer):
        memory = {}
        status = compose("exec", "-T", "cashflow", "cat", "/proc/1/status", capture=True)
        for line in status.splitlines():
            field, _, value = line.partition(":")
            if field in {"VmRSS", "VmHWM"}:
                memory[field] = int(value.split()[0]) * 1024
        if memory["VmHWM"] > budget:
            raise RuntimeError(f"worker peak RSS exceeded budget: {memory} > {budget}")
        return {"consumer": consumer, "worker_memory_bytes": memory}

    before_pause = wait_for(blocked, deadline, "full worker and queued JetStream tasks")
    samples = [sample(before_pause)]
    delay = float(os.getenv("STALL_SECONDS", "2"))
    if not 0 < delay < 55:
        raise ValueError("STALL_SECONDS must be between 0 and 55 for the 60s lock")
    time.sleep(delay)
    after_pause = blocked()
    if after_pause is None or after_pause["num_redelivered"] != before_pause["num_redelivered"]:
        raise RuntimeError("worker fetched or redelivered tasks while database writes were blocked")
    if read_results(run_id)["cashflow"] != 0:
        raise RuntimeError("readers saw rows while the database write was blocked")
    return samples + [sample(after_pause)]


def restart_after_commit(run_id, deadline):
    def committed():
        results = read_results(run_id)
        if results["cashflow"]:
            raise RuntimeError("results were accepted before the worker could be stopped")
        return results["committed_attempts"] or None

    attempts = wait_for(committed, deadline, "committed attempt before publication")
    compose("kill", "-s", "SIGKILL", "cashflow")
    compose("start", "cashflow")
    return attempts


@contextmanager
def pause_worker(enabled):
    if enabled:
        compose("pause", "cashflow")
    try:
        yield
    finally:
        if enabled:
            compose("unpause", "cashflow")


def overwrite_input(control, run_id, deadline):
    def scheduled():
        run = request(f"{control}/v1/runs/{run_id}")
        return run if run["state"] == "running" else None

    run = wait_for(scheduled, deadline, "pinned source")
    if run.get("source_version_id") or not run.get("source_etag"):
        raise RuntimeError("this check requires an ETag-pinned bucket with versioning disabled")
    source = urlsplit(run["prepared_uri"])
    with tempfile.TemporaryDirectory(prefix="zimmes-replacement-") as directory:
        replacement = Path(directory) / "replacement.parquet"
        with replacement.open("wb") as file:
            file.truncate(run["source_size_bytes"])
        replacement.chmod(0o644)
        compose(
            "run", "--rm", "--no-deps", "-T", "-v", f"{replacement}:/replacement.parquet:ro",
            "--entrypoint", "/bin/sh", "bucket-init", "-ec",
            'mc alias set baseline http://minio:9000 minioadmin minioadmin >/dev/null; '
            'mc cp /replacement.parquet "$1" >/dev/null',
            "replace-source", f"baseline/{source.netloc}{unquote(source.path)}",
        )


def check_curated_ids(run, generated):
    """The coverage profile quarantines unsupported inputs, leaving gaps in the IDs."""
    source = urlsplit(run["prepared_uri"])
    raw = subprocess.check_output([
        *COMPOSE, "run", "--rm", "--no-deps", "-T", "--entrypoint", "/bin/sh",
        "bucket-init", "-ec",
        'mc alias set baseline http://minio:9000 minioadmin minioadmin >/dev/null; mc cat "$1"',
        "read-source", f"baseline/{source.netloc}{unquote(source.path)}",
    ], timeout=90)
    ids = json.loads(subprocess.check_output([
        *COMPOSE, "exec", "-T", "curves", "python", "-c",
        "import sys,io,json,pyarrow.parquet as pq; "
        "t=pq.read_table(io.BytesIO(sys.stdin.buffer.read()),columns=['deal_id'],use_threads=False); "
        "print(json.dumps(t.column(0).to_pylist()))",
    ], input=raw, timeout=90))
    if not ids or len(ids) != len(set(ids)) or not all(1 <= i <= generated for i in ids):
        raise RuntimeError("invalid prepared deal IDs")
    if run["results_ready"]:
        visible = postgres(f"SELECT DISTINCT deal_id FROM worker_results.accepted_cashflow "
                           f"WHERE run_id='{UUID(run['run_id'])}'", role="zimmes_reader", timeout=90)
        if set(map(int, visible.split())) != set(ids):
            raise RuntimeError("accepted deal IDs differ from prepared input")
    return len(ids)


def check_row_group_tasks(db, minimum_batches, late=False):
    tasks = [entry["payload"] for entry in db["tasks"]]
    batches = db["batches"]
    if len(batches) < minimum_batches:
        raise RuntimeError(f"expected at least {minimum_batches} batches, got {len(batches)}")
    if len(tasks) != len(batches) + int(late):
        raise RuntimeError("found unexpected retries")
    next_group = 0
    for batch in batches:
        if batch["first_row_group"] != next_group or batch["row_group_count"] < 1:
            raise RuntimeError("batches do not cover contiguous row groups")
        next_group += batch["row_group_count"]
    for task in tasks:
        if task["first_row_group"] < 0 or task["row_group_count"] < 1 or task["deal_count"] < 1:
            raise RuntimeError("invalid row group task")
        if not (task.get("source_version_id") or task.get("source_etag")):
            raise RuntimeError("task did not pin the source")
        if not (task.get("curves_version_id") or task.get("curves_etag")):
            raise RuntimeError("task did not pin the curves")


def check_accepted(results, deals, batches, late=False, contiguous=True):
    if results["deals"] != deals or results["accepted_batches"] != len(batches):
        raise RuntimeError("accepted views do not cover the expected deals and batches")
    if results["accepted_tasks"] != len(batches) or results["incomplete_flows"] or results["nonfinite_results"]:
        raise RuntimeError("accepted views contain incomplete or invalid results")
    attempts = results["committed_attempts"]
    if contiguous and (results["first_id"] != 1 or results["last_id"] != deals):
        raise RuntimeError("accepted deal IDs differ from the generated range")
    if late:
        visible = {b["task_id"] for b in batches}
        if len(attempts) != len(batches) + 1:
            raise RuntimeError("expected exactly one superseded commit")
        attempts = [a for a in attempts if a["task_id"] in visible]
    if {a["task_id"] for a in attempts} != {b["task_id"] for b in batches} or len(attempts) != len(batches):
        raise RuntimeError("commits do not correspond to the accepted batch attempts")
    for count, total in (("deal_count", deals), ("cashflow_count", results["cashflow"]), ("pv_count", results["pv"])):
        if sum(a[count] for a in attempts) != total:
            raise RuntimeError(f"commit markers disagree with accepted result count ({count})")


def run_flow(args):
    control = f"http://127.0.0.1:{os.getenv('BASELINE_CP_PORT', '18081')}"
    prep = f"http://127.0.0.1:{os.getenv('BASELINE_PREP_PORT', '18080')}"
    deadline = time.monotonic() + args.timeout
    if args.via_ui:
        control = "http://127.0.0.1:" + os.getenv("REPORT_UI_PORT", "28082")
    else:
        wait_for(lambda: request(f"{control}/readyz"), deadline, "Control Plane")
    wait_for(lambda: request(f"{prep}/health/ready"), deadline, "Data Prep")

    snapshot = f"{args.case}-{args.profile}-{uuid4().hex[:12]}"
    query = urlencode({"snapshot_id": snapshot})
    registered_id = None
    if args.case == "preregister":
        registered = request(f"{control}/v1/runs", {"snapshot_id": snapshot, "report_dttm": REPORT_DATE})
        registered_id = registered["run_id"]
        time.sleep(3)
        waiting = request(f"{control}/v1/runs/{registered_id}")
        if waiting["state"] != "waiting" or waiting.get("planning_attempts", 0):
            raise RuntimeError(f"preregistration did not wait for the source: {waiting}")
    pressure = None
    early_attempts = []
    stall = hold_writes(deadline) if args.case == "slow-db" else nullcontext()
    with tempfile.TemporaryDirectory(prefix="zimmes-portfolio-") as directory, stall, pause_worker(args.case == "stale-source"):
        config = Path(directory) / "portfolio.yml"
        deals = write_portfolio(config, args.profile, snapshot, args.deals)
        config.chmod(0o644)
        started = time.monotonic()
        deadline = started + args.timeout
        compose("run", "--rm", "--no-deps", "--pull", os.getenv("PULL_POLICY", "missing"),
                "-T", "-v", f"{config}:/portfolio.yml:ro",
                "generator", "-config", "/portfolio.yml", timeout=max(1, deadline - time.monotonic()))
        run = wait_for(lambda: request(f"{control}/v1/runs?{query}"), deadline, "prepared callback")
        run_id = str(UUID(run["run_id"]))
        if registered_id is not None and run_id != registered_id:
            raise RuntimeError("prepared callback changed the registered run id")
        if run["report_dttm"] != REPORT_DATE:
            raise RuntimeError(f"report date {run['report_dttm']} differs from generated portfolio {REPORT_DATE}")
        if args.case == "stale-source":
            overwrite_input(control, run_id, deadline)
        if args.case == "slow-db":
            pressure = check_backpressure(run_id, deadline)
        if args.case == "late":
            # Only expire a committed, still unacknowledged task in this generated run.
            def expire_one():
                sql = f"""
                    UPDATE cp_tasks SET lease_until=clock_timestamp()-interval '1 second'
                    WHERE id=(SELECT c.task_id FROM worker_results.completed_attempts c
                    JOIN cp_tasks t ON t.id=c.task_id WHERE c.run_id='{run_id}'
                    AND t.state='sent' AND t.processed_deals=c.deal_count LIMIT 1)
                    RETURNING id;
                """
                return True if "UPDATE 1" in postgres(sql) else None
            wait_for(expire_one, deadline, "commit during test publication pause")
        if args.case == "replay":
            early_attempts = restart_after_commit(run_id, deadline)

    previous_poll = started
    poll_window = None

    def finished():
        nonlocal previous_poll, poll_window
        before = time.monotonic()
        current = request(f"{control}/v1/runs/{run_id}")
        if current["state"] in {"succeeded", "failed", "canceled"}:
            poll_window = time.monotonic() - previous_poll
            return current
        previous_poll = before
        return None

    run = wait_for(finished, deadline, "terminal run state")
    elapsed = time.monotonic() - started
    recovery = None
    if args.case in {"task-ack", "result-ack"}:
        if run["state"] != "succeeded":
            raise RuntimeError(f"run failed before ACK verification: {run}")
        worker = args.case == "task-ack"
        service = "cashflow" if worker else "control-plane"
        label = "task" if worker else "result"

        def redelivered():
            logs = compose("logs", "--no-color", "--since", run["created_at"], service, capture=True)
            dropped = {line.split()[-1] for line in logs.splitlines() if f"test dropped {label} ACK" in line}
            repeated = {line.split()[-1] for line in logs.splitlines() if f"test redelivered {label}" in line}
            return dropped & repeated or None

        wait_for(redelivered, deadline, f"lost {label} ACK and broker redelivery")
        recovery = time.monotonic() - started - elapsed
    batches = request(f"{control}/v1/runs/{run_id}/batches")
    db = read_database(run_id)
    if run.get("native_s3") and run["results_ready"]:
        if args.reference:
            raise RuntimeError("legacy SQL digests require a PostgreSQL run; use check_report.py for S3")
        summary = request(f"{control}/v1/runs/{run_id}/summary")
        if summary["revision"] != run["report_revision"] or summary["summary"]["deals"] != deals:
            raise RuntimeError("report coverage or revision mismatch")
        if len(batches) != run["total_batches"] or not all(batch.get("manifest") for batch in batches):
            raise RuntimeError("missing accepted manifest")
        winners = postgres(f"SELECT count(*) FROM cp_accepted_attempts WHERE run_id='{run_id}'")
        if int(winners) != len(batches):
            raise RuntimeError("duplicate or missing accepted attempts")
        destination = args.output / snapshot
        destination.mkdir(parents=True)
        (destination / "run.json").write_text(json.dumps({"run": run, "summary": summary,
            "elapsed_seconds": elapsed, "batches": batches}, indent=2))
        if args.via_ui:
            from check_analytics import audit

            def imported():
                current = request(f"{control}/v1/runs/{run_id}/summary")
                if current["revision"] != summary["revision"]:
                    raise ValueError("report revision changed during ClickHouse import")
                if current["import_status"] != "active":
                    return None
                return postgres(f"SELECT generation FROM cp_report_imports WHERE run_id='{run_id}' AND status='active'").strip() or None

            generation = wait_for(imported, deadline, "ClickHouse import")
            audit(generation, summary["summary"])
            print("ClickHouse verified:", generation)
        print(run_id, "S3 report ready:", summary["summary"]["rows"], "rows")
        return
    results = read_large_results(run_id) if deals >= 100_000 else read_results(run_id)
    generated = deals
    coverage = args.profile == "coverage" and args.case != "stale-source"
    if coverage:
        deals = check_curated_ids(run, generated)
    parity = None
    if args.reference and run["results_ready"]:
        parity = baseline_parity(run_id, args.profile, run.get("engine_version"))
    destination = args.output / snapshot
    destination.mkdir(parents=True)
    (destination / "run.json").write_text(json.dumps({
        "elapsed_seconds": elapsed,
        "observation_window_seconds": poll_window,
        "ready_seconds": elapsed if run["results_ready"] else None,
        "ack_recovery_seconds": recovery,
        "accepted_deals_per_second": results["deals"] / elapsed if run["results_ready"] else None,
        "generated_deals": generated,
        "quarantined_deals": generated - deals,
        "run": run,
        "batches": batches,
        "postgres": db,
        "accepted_results": results,
        "baseline_parity": parity,
        "worker_consumer_while_blocked": pressure,
        "attempts_committed_before_worker_restart": early_attempts,
    }, indent=2) + "\n")
    with (destination / "compose.log").open("w") as log:
        subprocess.run([*COMPOSE, "logs", "--no-color", "--since", run["created_at"],
                        "event-bridge", "data-prep", "control-plane",
                        "cashflow"],
                       stdout=log, stderr=subprocess.STDOUT, check=True, timeout=30)

    if not run["prepared"] or run["total_deals"] != deals or not batches or not db["tasks"]:
        raise RuntimeError(f"baseline failed before dispatching all deals; see {destination}")
    if sum(batch["deal_count"] for batch in batches) != deals or len(batches) != run["total_batches"]:
        raise RuntimeError(f"batch totals disagree with the snapshot; see {destination}")
    if {b["batch_id"] for b in batches} != {b["batch_id"] for b in db["batches"]}:
        raise RuntimeError(f"HTTP and SQL disagree on batch IDs; see {destination}")
    if run["state"] != db["run"]["state"] or run["results_ready"] != db["run"].get("results_ready", False):
        raise RuntimeError(f"HTTP and SQL disagree on run status; see {destination}")
    check_permissions()
    check_row_group_tasks(db, args.min_batches, args.case == "late")
    if args.case != "stale-source":
        if run["state"] != "succeeded" or not run["results_ready"]:
            raise RuntimeError(f"worker did not produce accepted results; see {destination}")
        check_accepted(results, deals, batches, args.case == "late", contiguous=not coverage)
        check_registration_replay(control, run)
        if any(attempt not in results["committed_attempts"] for attempt in early_attempts):
            raise RuntimeError("worker rewrote an already committed attempt")
        if parity is not None and any(result["actual"] != result["expected"] for result in parity.values()):
            raise RuntimeError(f"financial digest differs from the baseline; see {destination}")
    else:
        if run["state"] != "failed" or run["results_ready"] or results["cashflow"] or results["committed_attempts"]:
            raise RuntimeError(f"expected a failed run and no committed results; see {destination}")
        if args.case == "stale-source":
            error = run.get("error", "")
            if "revision differs" not in error and "unavailable (412)" not in error:
                raise RuntimeError(f"worker did not reject the changed revision; see {destination}")
    print(f"{run_id}  state={run['state']}  results_ready={run['results_ready']}  deals={deals}  "
          f"batches={len(batches)}  cashflow={results['cashflow']}  pv={results['pv']}")
    print(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=["happy", "late", "preregister", "slow-db", "stale-source", "replay", "task-ack", "result-ack"],
                        default="happy")
    parser.add_argument("--profile", choices=DEAL_COUNTS, default="ordinary")
    parser.add_argument("--deals", type=int)
    parser.add_argument("--min-batches", type=int, default=3)
    parser.add_argument("--via-ui", action="store_true", help="verify S3 and ClickHouse through the report UI")
    parser.add_argument("--reference", action="store_true", help="compare result hashes with the versioned portfolio")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--output", type=Path, default=Path("baseline-out"))
    args = parser.parse_args()
    if args.via_ui and (args.case != "happy" or args.reference):
        parser.error("--via-ui requires the happy path without SQL reference")
    if args.profile == "coverage" and args.case == "stale-source":
        parser.error("coverage needs a readable prepared snapshot")
    if args.reference:
        if args.case == "stale-source":
            parser.error("--reference requires a case with accepted results")
        if REPORT_DATE != "2026-11-28":
            parser.error("--reference requires the original valuation date")
        if args.profile not in {"ordinary", "heavy"} or args.deals not in {None, DEAL_COUNTS[args.profile]}:
            parser.error("--reference requires an unchanged ordinary or heavy portfolio")
    run_flow(args)

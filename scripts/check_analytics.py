"""Audit an isolated benchmark using the same nginx endpoint as small_ui."""
import argparse
import csv
import io
import json
import os
import time
import zipfile
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import UUID, uuid4

from check_worker_flow import compose, postgres, request


def query(sql):
    return compose("exec", "-T", "clickhouse", "sh", "-c",
                   'exec clickhouse-client --user reporter --password "$CLICKHOUSE_PASSWORD" --query "$1"',
                   "audit", sql, capture=True, timeout=600).strip()


def audit(generation, summary):
    source = f"FROM default.report_payments WHERE generation='{UUID(generation)}'"
    rows, deals = map(int, query(f"SELECT count(),uniqExact(deal) {source}").split())
    if (rows, deals) != (summary["rows"], summary["deals"]):
        raise ValueError("coverage mismatch")
    duplicates = query(f"""SELECT count() FROM (SELECT deal,sequence {source}
        GROUP BY deal,sequence HAVING count()!=7 OR uniqExact(scenario)!=7
        SETTINGS max_bytes_before_external_group_by=300000000)""")
    if int(duplicates):
        raise ValueError("duplicate or incomplete scenario set")
    groups = query(f"""SELECT currency,scenario,bucket,sum(toDecimal128(pv,8))
        {source} AND pv!='' GROUP BY currency,scenario,bucket""")
    actual = {}
    for line in groups.splitlines():
        currency, scenario, bucket, amount = line.split()
        for key in [(currency, scenario, bucket), (currency, scenario, "all")]:
            actual[key] = actual.get(key, Decimal(0)) + Decimal(amount)
    if len(actual) != len(summary["totals"]):
        raise ValueError("group count mismatch")
    for row in summary["totals"]:
        c, s, b = row["currency"], row["scenario"], row["bucket"]
        value = actual[c, s, b]
        if value != Decimal(row["npv"]) or value - actual[c, "base", b] != Decimal(row["delta"]):
            raise ValueError(f"financial mismatch {c} {s} {b}")


def check(folder, faults=False):
    sample = json.loads((folder / "summary.json").read_text())
    run = str(UUID(sample["run_id"]))
    root = "http://127.0.0.1:" + os.getenv("REPORT_UI_PORT", "28082") + "/v1/runs/" + run
    report = sample["response"]
    summary = report["summary"]
    metrics = {"rows": summary["rows"], "run_id": run}
    if not os.getenv("COMPOSE_PROJECT_NAME", "").startswith(("irrbb-", "zimnt-")):
        raise ValueError("requires isolated irrbb- or zimnt- project")
    if request(root)["snapshot_id"] != folder.name or not folder.name.startswith("timing-"):
        raise ValueError("wrong benchmark")
    revision = report["revision"]
    where = f"run_id='{run}' AND schema_version=1 AND status='active'"

    def active(previous=None):
        started = time.monotonic()
        while time.monotonic() - started < 1800:
            current = request(root + "/summary")
            if current["revision"] != revision or current["summary"] != summary:
                raise ValueError("published summary changed")
            if current["import_status"] == "failed":
                raise RuntimeError("import failed")
            if current["import_status"] == "active":
                generation = postgres(f"SELECT generation FROM cp_report_imports WHERE {where}").strip()
                if generation and generation != previous:
                    audit(generation, summary)
                    return generation
            time.sleep(1)
        raise TimeoutError(run)

    generation = active()
    filters = dict(revision=revision, scenario="base", limit=2)
    url = root + "/details?" + urlencode(filters)
    start = time.monotonic()
    page = request(url)
    second = request(url + "&" + urlencode(dict(cursor=page["next"])))
    if not page["next"] or not second["rows"] or any(row["scenario"] != "base" for row in page["rows"] + second["rows"]):
        raise ValueError("bad pagination")
    if any(row in page["rows"] for row in second["rows"]):
        raise ValueError("overlapping pages")
    metrics["two_pages_s"] = time.monotonic() - start
    for fmt in ("csv", "xlsx"):
        start = time.monotonic()
        with urlopen(root + "/export?" + urlencode(dict(revision=revision, deal=page["rows"][0]["deal"], format=fmt)), timeout=1800) as response:
            payload = response.read()
        metrics[fmt + "_s"] = time.monotonic() - start
        if fmt == "csv":
            rows = list(csv.DictReader(io.StringIO(payload.decode())))
            if not rows or any(row["deal"] != page["rows"][0]["deal"] for row in rows):
                raise ValueError("invalid CSV")
        else:
            with zipfile.ZipFile(io.BytesIO(payload)) as book:
                if book.testzip() or "xl/worksheets/sheet1.xml" not in book.namelist():
                    raise ValueError("invalid workbook")
    if faults:
        try:
            compose("stop", "clickhouse", timeout=90)
            if request(url) != page or request(root + "/summary")["summary"] != summary:
                raise RuntimeError("S3 fallback failed")
        finally:
            compose("up", "-d", "--wait", "--no-deps", "clickhouse", timeout=150)
        # Simulate lost data without deleting any existing generation.
        missing = str(uuid4())
        postgres(f"UPDATE cp_report_imports SET generation='{missing}' WHERE {where} AND generation='{UUID(generation)}'")
        if request(url) != page:
            raise RuntimeError("missing generation fallback failed")
        rebuilt = active(missing)
        if rebuilt == generation or request(url) != page:
            raise RuntimeError("rebuild failed")
        metrics["recovered"] = True
    (folder / "analytics.json").write_text(json.dumps(metrics, indent=2))
    print(metrics)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--faults", action="store_true")
    args = parser.parse_args()
    check(args.folder, args.faults)

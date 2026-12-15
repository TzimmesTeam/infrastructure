"""Measure streaming CSV and a filtered XLSX without caching a full report in RAM."""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import UUID
import zipfile


def measure(folder):
    report = json.loads((folder / "summary.json").read_text())
    root = "http://127.0.0.1:" + os.getenv("REPORT_UI_PORT", "28082") + "/v1/runs/" + str(UUID(report["run_id"]))
    revision = report["response"]["revision"]
    result = {"run_id": report["run_id"]}
    with urlopen(root+"/summary", timeout=10) as response:
        current = json.load(response)
    if current["revision"] != revision or current["import_status"] != "active":
        raise RuntimeError("expected an active import of this revision")
    start = time.monotonic()
    with urlopen(root+"/export?"+urlencode(dict(revision=revision, format="csv")), timeout=1800) as response:
        reader = csv.reader(io.TextIOWrapper(response, newline=""))
        header = next(reader)
        if header[0] != "deal" or header[-1] != "pv":
            raise ValueError("unexpected CSV")
        count = 0
        filtered = 0
        for row in reader:
            if len(row) != len(header):
                raise ValueError("truncated CSV")
            count += 1
            if count == 1:
                date = row[2]
            if row[2] == date and row[8] == "base":
                filtered += 1
    if count != current["summary"]["rows"]:
        raise ValueError("CSV coverage")
    result.update(csv_rows=count, csv_seconds=time.monotonic()-start)
    params = dict(revision=revision, format="xlsx", date=date, scenario="base")
    start = time.monotonic()
    with tempfile.TemporaryFile() as tmp:
        with urlopen(root+"/export?"+urlencode(params), timeout=1800) as response:
            while chunk := response.read(1 << 20):
                tmp.write(chunk)
        result.update(xlsx_seconds=time.monotonic()-start, xlsx_date=date, xlsx_scenario="base")
        with zipfile.ZipFile(tmp) as book:
            sheets = [n for n in book.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
            rows = sum(book.read(n).count(b"</row>")-1 for n in sheets)
        if rows != filtered or not filtered:
            raise ValueError(f"XLSX coverage: {rows} vs {filtered}")
        result.update(xlsx_rows=rows)
    (folder/"export.json").write_text(json.dumps(result, indent=2))
    print(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    measure(parser.parse_args().folder)

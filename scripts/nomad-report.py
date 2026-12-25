"""Measure the private API from generation to a verified summary, excluding browser time."""
import json
import sys
import time
from urllib.request import Request, urlopen

BASE = "http://127.0.0.1:61945"


def request(path, data=None):
    req = Request(BASE + path, data=data, headers={"Origin": BASE, "Content-Type": "application/json"})
    with urlopen(req, timeout=120) as response:
        return response.status, json.load(response)


def run(count):
    start = time.monotonic()
    _, generated = request("/dashboard/generate", json.dumps({"profile": "million", "deals": count}).encode())
    snapshot = generated["snapshot"]
    print("generated", snapshot, round(time.monotonic() - start, 3), flush=True)
    run_id = None
    while time.monotonic() - start < 600:
        if not run_id:
            _, info = request("/dashboard/runs?snapshot=" + snapshot)
            if info["runs"]:
                run_id, actual = info["runs"][0][:2]
                assert actual == snapshot
                print("registered", run_id, round(time.monotonic() - start, 3), flush=True)
        if run_id:
            status, report = request("/v1/runs/" + run_id + "/summary")
            if status == 200:
                summary = report["summary"]
                assert summary["run_id"] == run_id and summary["deals"] == count and summary["totals"]
                print("summary", round(time.monotonic() - start, 3), summary["rows"], report["revision"], report["import_status"], flush=True)
                first = time.monotonic()
                _, page = request("/v1/runs/" + run_id + "/details?limit=50")
                assert page["revision"] == report["revision"] and page["rows"]
                print("first page", round(time.monotonic() - first, 3))
                return
            if report.get("state") in {"failed", "cancelled"}:
                raise RuntimeError(report["state"])
        time.sleep(0.25)
    raise TimeoutError(snapshot)


if __name__ == "__main__":
    run(int(sys.argv[1]))

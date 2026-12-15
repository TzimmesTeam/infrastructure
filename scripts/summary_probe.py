"""Run inside the Compose project, sharing CLOCK_MONOTONIC with control-plane."""
import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


def probe(snapshot, timeout):
    root = "http://report-ui:8080/v1/runs"
    url = root + "?snapshot_id=" + snapshot
    deadline = time.monotonic() + timeout
    run = None
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=5) as response:
                body = response.read()
                end = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
                data = json.loads(body)
                if run is None:
                    if data["snapshot_id"] != snapshot or not data.get("native_s3"):
                        raise RuntimeError("expected native S3 run for " + snapshot)
                    run = data["run_id"]
                    url = root + "/" + run + "/summary"
                    continue
                if response.status == 200 and "summary" in data:
                    return dict(run_id=run, summary_ns=end, response=data)
        except HTTPError as error:
            if error.code not in {404, 502, 503, 504}:
                raise RuntimeError(error.read().decode()) from error
        except (URLError, TimeoutError):
            pass
        time.sleep(0.1)
    raise TimeoutError(url)


if __name__ == "__main__":
    print(json.dumps(probe(sys.argv[1], int(sys.argv[2]))))

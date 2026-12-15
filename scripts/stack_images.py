"""Build only missing application images from verified Git revisions."""
import json
import sys
import subprocess
import tempfile
from pathlib import Path

CONTROL = "6a0efa1bb0d729e0c1212215db30ac751b85a61f"
WORKER = "tzummes_team_calculation_worker"
PV = "tzummes_team_pv_worker"
PV_REVISION = "f7ad758e1968e35d7423f7434554fe388f51f33b"
# Compose service -> source repo, commit, Docker context below checkout, extra flags.
SOURCES = {
    "control-plane": ("control-plane", CONTROL, ".", []),
    "curves": ("control-plane", CONTROL, "tools/curves_mock", []),
    "data-prep": ("data-prep", "fa4e0dcccce5bd25eea3e9f20847b0e37ac6c549", ".",
                  ["--build-arg", "MAIN_PACKAGE=./cmd/prep"]),
    "event-bridge": ("data-prep", "e8e5d8a1d36c70508cf2c18b34c0e64c2dd557c0", ".",
                     ["-f", "deploy/event-bridge/Dockerfile"]),
    "generator": ("deals-generator", "f500b39062bdb030d86c0a5c9b4ac7b1993a801b", ".", []),
    "report-ui": ("small_ui", "d022a18a9902ff75b35f86e2b6a99a8534e3f99fa201b83aa463f1a89841b0be", ".", []),
    "cashflow": (WORKER, "c80f781686890e181d963f92b89bfe3a2e6f58bd", "..",
                 ["-f", WORKER + "/Dockerfile"]),
}


def checkout(folder, repo, revision):
    target = folder / repo
    def git(*args):
        return subprocess.check_output(["git", "-C", target, *args], text=True).strip()
    target.mkdir()
    git("init", "-q", "--object-format=" + ("sha256" if len(revision) == 64 else "sha1"))
    git("fetch", "--quiet", "--depth=1", f"https://github.com/TzimmesTeam/{repo}.git", revision)
    if git("rev-parse", "FETCH_HEAD") != revision:
        raise RuntimeError(f"Unexpected revision for {repo}")
    git("checkout", "-q", "--detach", revision)
    return target


def prepare():
    config = subprocess.check_output(["docker", "compose", "--profile", "tools",
                                      "config", "--format", "json"])
    services = json.loads(config)["services"]
    for service, (repo, revision, context, flags) in SOURCES.items():
        image = services[service]["image"]
        if subprocess.run(["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0:
            continue
        if not image.endswith(":" + revision[:7]):
            raise RuntimeError(f"Missing custom image {image}")
        with tempfile.TemporaryDirectory(prefix="zimmes-") as tmp:
            folder = Path(tmp)
            source = checkout(folder, repo, revision)
            if repo == WORKER:
                checkout(folder, PV, PV_REVISION)
            subprocess.run(["docker", "build", "-t", image, *flags, "."],
                           cwd=(source / context).resolve(), check=True)


def trace_sources():
    """Fetch the exact worker used for replay, once per revision."""
    revision = SOURCES["cashflow"][1]
    root = Path("dist") / "trace" / revision
    target = root / WORKER
    if not (target / "tools/deal_trace.cpp").is_file():
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            source = checkout(Path(tmp), WORKER, revision)
            source.rename(target)
    return root


if __name__ == "__main__":
    if sys.argv[1:] == ["--trace-sources"]:
        print(trace_sources())
    else:
        prepare()

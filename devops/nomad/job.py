"""Render private Nomad jobs from the existing native Compose service definitions."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APPS = HERE.parent / "apps"
NETWORK = "ft-private"
REGISTRY = "ghcr.io/tzimmesteam/"
PREP = "8f4e1cf92292e6c9ce827582284aaa5bae921cae"
IMAGES = {
    "control-plane": REGISTRY + "control-plane:addf8920acddc59593a26602bf9e4484dab566c7",
    "data-prep": REGISTRY + "data-prep:" + PREP,
    "event-bridge": REGISTRY + "data-prep-event-bridge:" + PREP,
    "cashflow": REGISTRY + "tzummes_team_calculation_worker:c941388df7bd315ef64d953ccb2bd55302d07845",
    "dashboard": REGISTRY + "dashboard:c967a3d98be9449245a7c48dcc73e84a520e4aa3",
}
JOBS = {
    "store": {"postgres": 1536, "clickhouse": 4096, "nats": 1024,
              "localstack": 1536, "event-bridge": 256, "minio": 3072},
    "init": {"migrate": 256, "bucket-init": 256},
    "app": {"control-plane": 3072, "data-prep": 4096, "cashflow": 3072},
    "web": {"dashboard": 2048, "gateway": 128},
    "edge": {"edge": 128},
}


def render(stage):
    services = json.loads(subprocess.check_output(
        ["docker", "compose", "-f", "compose.yaml", "-f", "native.yaml",
         "--profile", "analytics", "config", "--format", "json"], cwd=APPS,
        env={**os.environ, "NATIVE_WORKER_IMAGE": IMAGES["cashflow"]}))["services"]
    services["dashboard"] = {"image": IMAGES["dashboard"],
                             "environment": {"BASELINE_REPORT_DATE": os.environ.get("REPORT_DATE", "2026-12-24")}}
    services["gateway"] = {"image": "nginx:1.28-alpine"}
    services["edge"] = services["gateway"]
    job = {"ID": "ft-" + stage, "Datacenters": ["dc1"], "TaskGroups": [],
           "Type": "batch" if stage == "init" else "service",
           "Constraints": [{"LTarget": "${meta.fintech_role}", "Operand": "=", "RTarget": "server"}]}
    workers = int(os.getenv("WORKERS", "3"))
    if workers < 1:
        raise ValueError("WORKERS must be positive")
    for name, memory in JOBS[stage].items():
        src = services[name]
        env = src.get("environment", {})
        config = {"image": IMAGES.get(name, src["image"]), "hostname": name, "network_mode": NETWORK,
                  "force_pull": False}
        if src.get("command"):
            config["args"] = [arg.replace("$$", "$") for arg in src["command"]]
        if src.get("entrypoint"):
            config["entrypoint"] = src["entrypoint"]
        mounts = []
        for v in src.get("volumes", []):
            source = v["source"] if v["type"] == "bind" else "/var/lib/fintech-data/ft-" + v["source"]
            mounts.append(source + ":" + v["target"] + (":ro" if v.get("read_only") else ""))
        cpu, count = (100 if stage == "init" else 500), 1
        secret = ""
        if name == "dashboard":
            secret = "REPORT_CH_PASSWORD={{ .ch | print | trimSpace }}"
        if name == "clickhouse":
            cpu = 1800
            env.pop("CLICKHOUSE_PASSWORD", None)
            secret = "CLICKHOUSE_PASSWORD={{ .ch | print | trimSpace }}"
        if name == "control-plane":
            cpu, count = 1000, int(os.getenv("PLANES", "5"))
            env.update(CURVES_BASE_URL="https://curves-dev.faberge-eggs.ru",
                       RUN_WORKER_SLOTS=str(workers),
                       RUN_BATCH_SIZE=os.getenv("BATCH", "32768"), RUN_MAX_ATTEMPTS="3", RUN_SCAN_INTERVAL="250ms",
                       REPORT_CH_URL="http://clickhouse:8123", GOMAXPROCS="3")
            env.pop("REPORT_CH_PASSWORD", None)
            secret = "REPORT_CH_PASSWORD={{ .ch | print | trimSpace }}\nCURVES_API_KEY={{ .curve | print | trimSpace }}"
        if name == "data-prep":
            cpu = 1400
            env.update(CONFIG_PATH="/config/local.yml", PREP_ROW_GROUP_ROWS=os.getenv("GROUP_ROWS", "4096"), GOMAXPROCS="3")
        if name == "cashflow":
            cpu, count = 4000, workers
            env.update(WORKER_THREADS="2", OMP_THREAD_LIMIT="2", WORKER_MAX_ACTIVE="1",
                       WORKER_BATCH_ROWS=os.getenv("WORKER_ROWS", "4096"), WORKER_MEMORY_BYTES="1073741824")
            config["cpu_hard_limit"] = True
        if name == "edge":
            cpu = 100
            config.pop("hostname")
            config["network_mode"] = "host"
            env["FT_EDGE_REV"] = hashlib.sha256((HERE / "edge.conf").read_bytes()).hexdigest()
            mounts.extend([str(HERE / "edge.conf") + ":/etc/nginx/conf.d/default.conf:ro",
                           "/etc/fintech-edge:/etc/fintech-edge:ro"])
        if name == "gateway":
            env["FT_GATEWAY_REV"] = hashlib.sha256((HERE / "gateway.conf").read_bytes()).hexdigest()
            mounts.append(str(HERE / "gateway.conf") + ":/etc/nginx/conf.d/default.conf:ro")
            config["ports"] = ["api"]
        if mounts:
            config["volumes"] = mounts
        task = {"Name": name, "Driver": "docker", "Env": env, "Config": config,
                "Resources": {"CPU": cpu, "MemoryMB": memory}}
        if secret:
            task["Templates"] = [{"DestPath": "secrets/runtime.env", "Envvars": True,
                "EmbeddedTmpl": '{{ with nomadVar "nomad/jobs/' + job["ID"] + '" }}\n' +
                                secret + '\n{{ end }}'}]
        group = {"Name": name, "Count": count, "Tasks": [task]}
        if name == "gateway":
            group["Networks"] = [{"Mode": "host", "ReservedPorts": [
                {"Label": "api", "Value": 61945, "To": 8080, "HostNetwork": "private"}]}]
        job["TaskGroups"].append(group)
    return job


if __name__ == "__main__":
    if sys.argv[1] == "pull":
        for image in IMAGES.values():
            subprocess.run(["docker", "pull", image], check=True)
    else:
        json.dump(render(sys.argv[1]), sys.stdout)

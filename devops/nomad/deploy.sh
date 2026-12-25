#!/usr/bin/env bash
# Private single-node installation. Run as the Docker operator on the remote host.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export PATH="$HOME/FinTech/tools:$PATH"
export NOMAD_ADDR=http://127.0.0.1:4646
tools=$HOME/FinTech/tools
umask 077
case "${1:-}" in
  install)
    mkdir -p "$tools"
    if [[ ! -x "$tools/nomad" ]]; then
      docker pull hashicorp/nomad:1.10.5
      id=$(docker create hashicorp/nomad:1.10.5)
      docker cp "$id:/bin/nomad" "$tools/nomad"
      docker rm "$id"
    fi
    nomad version | grep -Fx 'Nomad v1.10.5'
    sudo install -m755 "$tools/nomad" /usr/local/bin/fintech-nomad
    sudo install -m644 "$here/server.hcl" /etc/fintech-nomad.hcl
    sudo install -m644 "$here/fintech-nomad.service" /etc/systemd/system/
    sudo install -d -m700 /var/lib/fintech-data
    docker network inspect ft-private >/dev/null 2>&1 || docker network create ft-private
    sudo systemctl daemon-reload
    sudo systemctl enable --now fintech-nomad
    for i in {1..30}; do
      if curl -fsS "$NOMAD_ADDR/v1/status/leader" | grep -q 4647; then break; fi
      sleep 1
    done
    if [[ ! -s "$tools/nomad.token" ]]; then
      nomad acl bootstrap -json | python3 -c 'import json,sys; print(json.load(sys.stdin)["SecretID"])' > "$tools/nomad.token"
    fi
    exit 0 ;;
  pull) exec python3 "$here/job.py" pull ;;
  up|down|status|secrets|store|init|app|web|edge) ;;
  *) echo "Usage: $0 install|up|down|pull|status|secrets|store|init|app|web|edge" >&2; exit 2 ;;
esac
export NOMAD_TOKEN
NOMAD_TOKEN=$(cat "$tools/nomad.token")
test -n "$NOMAD_TOKEN"

secrets() {
    local existing job
    existing=$(nomad var list -out=json nomad/jobs/ft | python3 -c 'import json,sys
for var in json.load(sys.stdin) or []:
    print(var["Path"])')
    for job in store web app; do
        if grep -Fxq "nomad/jobs/ft-$job" <<<"$existing"; then continue; fi
        test -s "$tools/curve.key" || { echo "Missing $tools/curve.key" >&2; return 1; }
        if [[ ! -e "$tools/ch.key" && -z $existing ]]; then openssl rand -hex 24 > "$tools/ch.key"; fi
        test -s "$tools/ch.key"
        local args=(ch=@"$tools/ch.key")
        if [[ $job == app ]]; then args+=(curve=@"$tools/curve.key"); fi
        nomad var put -out=none "nomad/jobs/ft-$job" "${args[@]}"
    done
}

stop_job() {
    local jobs
    jobs=$(nomad job status -json | python3 -c 'import json,sys
for job in json.load(sys.stdin):
    print(job["Summary"]["JobID"])')
    if grep -Fxq "ft-$1" <<<"$jobs"; then
        nomad job stop -yes "ft-$1"
        for i in {1..60}; do
            if nomad job allocs -json "ft-$1" | python3 -c 'import json,sys
sys.exit(any(a["ClientStatus"] in ("running","pending","unknown") for a in json.load(sys.stdin) or []))'; then
                return
            fi
            sleep 1
        done
        echo "ft-$1 did not stop" >&2
        return 1
    fi
}

submit() {
    python3 "$here/job.py" "$1" | nomad job run -json -
}

wait_store() {
    local db sqs
    for i in {1..90}; do
        db=$(docker ps -q --filter network=ft-private --filter name=^/postgres-)
        sqs=$(docker ps -q --filter network=ft-private --filter name=^/localstack-)
        if [[ -n $db && -n $sqs ]] &&
            docker exec "$db" pg_isready -h 127.0.0.1 -U postgres -d control_plane >/dev/null &&
            docker exec "$sqs" awslocal sqs get-queue-url --queue-name data-prep-raw-events >/dev/null 2>&1; then
            return
        fi
        sleep 2
    done
    echo "PostgreSQL or SQS not ready" >&2
    return 1
}

init_jobs() {
    stop_job init
    submit init
    local version
    version=$(nomad job inspect ft-init | python3 -c 'import json,sys; print(json.load(sys.stdin)["Job"]["Version"])')
    for i in {1..90}; do
        if nomad job allocs -json ft-init | python3 -c 'import json,sys
done = {a["TaskGroup"] for a in json.load(sys.stdin)
        if a["JobVersion"] == int(sys.argv[1]) and a["DesiredStatus"] == "run" and a["ClientStatus"] == "complete"}
sys.exit(done != {"bucket-init", "migrate"})' "$version"; then
            return
        fi
        sleep 2
    done
    echo "ft-init failed or timed out" >&2
    return 1
}

case "$1" in
  up)
    test -s "$here/edge.conf" || { echo "Configure $here/edge.conf from edge.conf.example" >&2; exit 1; }
    docker network inspect ft-private >/dev/null 2>&1 || docker network create ft-private
    for stage in store init app web edge; do
        python3 "$here/job.py" "$stage" | nomad job validate -json -
    done
    python3 "$here/job.py" pull
    secrets
    submit store
    wait_store
    init_jobs
    submit app
    submit web
    submit edge
    curl -fsS --retry 30 --retry-all-errors --retry-delay 2 --max-time 10 \
        http://127.0.0.1:61945/dashboard/runs -o /dev/null
    nomad status ;;
  down)
    for stage in edge web app init store; do stop_job "$stage"; done ;;
  status) nomad status ;;
  secrets) secrets ;;
  init) wait_store; init_jobs ;;
  *) submit "$1" ;;
esac

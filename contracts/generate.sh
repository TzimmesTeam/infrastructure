#!/bin/sh
set -eu
cd "$(dirname "$0")"
case "${1:-}" in
  "") dest=../.. ;;
  --check) dest=$(mktemp -d); trap 'rm -rf "$dest"' EXIT ;;
  *) echo "usage: $0 [--check]" >&2; exit 2 ;;
esac

generate_go() {
  repo=$1
  schema=$2
  package=$3
  module="github.com/TzimmesTeam/$repo"
  grep -Fqx "module $module" "../../$repo/go.mod"
  target="$dest/$repo"
  mkdir -p "$target/contracts/$(dirname "$schema")"
  install -m 644 "$schema" "$target/contracts/$schema"
  opts="module=$module,M$schema=$module/internal/$package"
  if [ "$package" = snapshotv1 ]; then
    protoc --go_out="$target" --go_opt="$opts" --go-grpc_out="$target" --go-grpc_opt="$opts" "$schema"
  else
    protoc --go_out="$target" --go_opt="$opts" "$schema"
  fi
  if [ "$dest" != ../.. ]; then
    diff -ru "$target/internal/$package" "../../$repo/internal/$package"
    cmp "$schema" "../../$repo/contracts/$schema"
  fi
}

snapshot=zimmes/snapshots/v1/snapshot.proto
cashflow=zimmes/cashflow/v3/cashflow.proto
generate_go control-plane "$snapshot" snapshotv1
generate_go data-prep "$snapshot" snapshotv1
generate_go control-plane "$cashflow" cashflowv3
worker=../../tzummes_team_calculation_worker
test -f "$worker/CMakeLists.txt"
if [ "$dest" = ../.. ]; then
  mkdir -p "$worker/contracts"
  install -m 644 "$cashflow" "$worker/contracts/cashflow.proto"
else
  cmp "$cashflow" "$worker/contracts/cashflow.proto"
fi

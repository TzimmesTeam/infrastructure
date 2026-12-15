#!/bin/sh
set -eu

sql=$(mktemp)
trap 'rm -f "$sql"' EXIT

cat >"$sql" <<'SQL'
SELECT pg_advisory_lock(250168934);

CREATE TABLE IF NOT EXISTS public.zimmes_schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Adopt the historical database initialized through docker-entrypoint-initdb.d.
-- Migration 0003's constraint proves that 0001 through 0003 ran in order.
INSERT INTO public.zimmes_schema_migrations (version)
SELECT v FROM (VALUES
    ('control-plane/0001_simple_state_machine.sql'),
    ('control-plane/0002_finish_on_pv.sql'),
    ('control-plane/0003_single_cashflow_worker.sql')
) AS historical(v)
WHERE EXISTS (
    SELECT FROM pg_constraint
    WHERE conrelid = to_regclass('public.cp_runs')
      AND conname = 'cp_runs_running_curves_check'
)
ON CONFLICT DO NOTHING;
SQL

append_migration() {
    component=$1
    file=$2
    version="$component/${file##*/}"

    cat >>"$sql" <<SQL
SELECT NOT EXISTS (SELECT FROM public.zimmes_schema_migrations WHERE version = '$version') AS apply_migration
\gset
\if :apply_migration
BEGIN;
SQL
    # Historical migrations wrap their own transactions. The ledger row must
    # commit with the corresponding DDL, so use the runner's transaction.
    sed '1{/^BEGIN;$/d;}; ${/^COMMIT;$/d;}' "$file" >>"$sql"
    cat >>"$sql" <<SQL

INSERT INTO public.zimmes_schema_migrations (version) VALUES ('$version');
COMMIT;
\endif
SQL
}

for migration in /migrations/control-plane/*.sql; do
    append_migration control-plane "$migration"
done
for migration in /migrations/worker/*.sql; do
    append_migration worker "$migration"
done

cat >>"$sql" <<'SQL'
BEGIN;
DO $roles$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'zimmes_control_plane') THEN
        CREATE ROLE zimmes_control_plane LOGIN PASSWORD 'zimmes_control_plane';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'zimmes_worker') THEN
        CREATE ROLE zimmes_worker LOGIN PASSWORD 'zimmes_worker';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'zimmes_reader') THEN
        CREATE ROLE zimmes_reader LOGIN PASSWORD 'zimmes_reader';
    END IF;
END;
$roles$;

GRANT SELECT, INSERT, UPDATE, DELETE ON public.cp_runs, public.cp_batches, public.cp_tasks TO zimmes_control_plane;
GRANT SELECT, INSERT ON public.cp_accepted_attempts TO zimmes_control_plane;
GRANT SELECT, INSERT, UPDATE ON public.cp_reports TO zimmes_control_plane;
GRANT SELECT, INSERT, UPDATE ON public.cp_report_imports TO zimmes_control_plane;
GRANT SELECT ON worker_results.accepted_pv TO zimmes_control_plane;

GRANT USAGE ON SCHEMA worker_results TO zimmes_control_plane, zimmes_worker, zimmes_reader;
GRANT SELECT ON worker_results.completed_attempts TO zimmes_control_plane;
GRANT SELECT, INSERT ON worker_results.completed_attempts, worker_results.cashflow, worker_results.pv TO zimmes_worker;
GRANT SELECT ON worker_results.accepted_cashflow, worker_results.accepted_pv TO zimmes_reader;
GRANT SELECT ON public.cp_runs, public.cp_tasks, public.cp_batches, public.cp_reports, public.cp_report_imports, public.cp_accepted_attempts, public.zimmes_schema_migrations, worker_results.completed_attempts, worker_results.cashflow, worker_results.pv TO zimmes_reader;
COMMIT;
SQL

psql -X --set=ON_ERROR_STOP=1 --file="$sql"

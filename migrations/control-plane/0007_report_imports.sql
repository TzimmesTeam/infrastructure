CREATE TABLE cp_report_imports (
    run_id UUID NOT NULL REFERENCES cp_reports(run_id),
    revision TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    generation UUID,
    owner UUID,
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_until timestamptz NOT NULL DEFAULT now(),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','active','failed')),
    PRIMARY KEY (run_id,revision,schema_version),
    CHECK (status <> 'active' OR generation IS NOT NULL)
);

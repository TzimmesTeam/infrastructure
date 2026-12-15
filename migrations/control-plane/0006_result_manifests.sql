ALTER TABLE cp_runs DROP CONSTRAINT cp_runs_state_check;
ALTER TABLE cp_runs ADD CONSTRAINT cp_runs_state_check CHECK
  (body->>'state' IN ('waiting','preparing','running','reporting','succeeded','failed','canceled'));

CREATE TABLE cp_reports (
    run_id UUID PRIMARY KEY REFERENCES cp_runs(id),
    owner UUID,
    lease_until timestamptz NOT NULL DEFAULT now(),
    attempts integer NOT NULL DEFAULT 0,
    manifest jsonb,
    revision text,
    CHECK ((manifest IS NULL) = (revision IS NULL))
);

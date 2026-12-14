BEGIN;

CREATE TABLE IF NOT EXISTS cp_accepted_attempts (
    run_id UUID NOT NULL,
    batch_id UUID NOT NULL,
    task_id UUID NOT NULL REFERENCES cp_tasks(id),
    PRIMARY KEY (run_id, batch_id),
    FOREIGN KEY (run_id, batch_id) REFERENCES cp_batches(run_id, id)
);

COMMIT;

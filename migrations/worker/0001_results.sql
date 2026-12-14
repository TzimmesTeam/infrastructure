CREATE SCHEMA worker_results;
REVOKE ALL ON SCHEMA worker_results FROM PUBLIC;

CREATE TABLE worker_results.completed_attempts (
    run_id UUID NOT NULL,
    batch_id UUID NOT NULL,
    task_id UUID NOT NULL,
    deal_count BIGINT NOT NULL CHECK (deal_count > 0),
    cashflow_count BIGINT NOT NULL CHECK (cashflow_count >= deal_count),
    pv_count BIGINT NOT NULL CHECK (pv_count = cashflow_count * 7),
    committed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, batch_id, task_id),
    UNIQUE (task_id)
);

CREATE TABLE worker_results.cashflow (
    run_id UUID NOT NULL,
    batch_id UUID NOT NULL,
    task_id UUID NOT NULL,
    deal_id BIGINT NOT NULL,
    flow_seq BIGINT NOT NULL CHECK (flow_seq >= 0),
    payment_date DATE NOT NULL,
    flow_type TEXT NOT NULL,
    amount DOUBLE PRECISION NOT NULL,
    balance_after DOUBLE PRECISION NOT NULL,
    accrual_days INTEGER NOT NULL,
    PRIMARY KEY (run_id, batch_id, task_id, deal_id, flow_seq)
);

CREATE TABLE worker_results.pv (
    run_id UUID NOT NULL,
    batch_id UUID NOT NULL,
    task_id UUID NOT NULL,
    deal_id BIGINT NOT NULL,
    flow_seq BIGINT NOT NULL,
    scenario_code TEXT NOT NULL CHECK (scenario_code IN
        ('base', 'parallel_up', 'parallel_down', 'steepener', 'flattener', 'short_up', 'short_down')),
    pv_amount DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (run_id, batch_id, task_id, deal_id, flow_seq, scenario_code),
    FOREIGN KEY (run_id, batch_id, task_id, deal_id, flow_seq)
        REFERENCES worker_results.cashflow
);

CREATE VIEW worker_results.accepted_cashflow AS
SELECT c.* FROM worker_results.cashflow c
JOIN public.cp_accepted_attempts a USING (run_id, batch_id, task_id);

CREATE VIEW worker_results.accepted_pv AS
SELECT c.*, p.scenario_code, p.pv_amount
FROM worker_results.pv p
JOIN worker_results.accepted_cashflow c USING (run_id, batch_id, task_id, deal_id, flow_seq);

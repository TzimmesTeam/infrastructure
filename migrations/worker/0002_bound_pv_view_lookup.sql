-- Read all scenarios for each accepted flow through one full-key PV lookup.
-- Keep it correlated even before PostgreSQL has sampled statistics for a new run.
CREATE OR REPLACE VIEW worker_results.accepted_pv AS
SELECT c.*, p.scenario_code, p.pv_amount
FROM worker_results.accepted_cashflow c
CROSS JOIN LATERAL (
    SELECT row.scenario_code, row.pv_amount
    FROM worker_results.pv row
    WHERE row.run_id = c.run_id
      AND row.batch_id = c.batch_id
      AND row.task_id = c.task_id
      AND row.deal_id = c.deal_id
      AND row.flow_seq = c.flow_seq
    OFFSET 0
) p;

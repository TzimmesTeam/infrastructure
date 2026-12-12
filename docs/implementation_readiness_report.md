# Zimmes implementation review — 12 December 2026

**Decision.** The local v2 calculation path works on the tested portfolios. Release readiness remains open for recovery and persistence. Prioritize avoidable work per output row and repeated scans inside each deal. Preserve financial formulas, event ordering, precision, and accepted-attempt semantics.

Scope covers the working trees against [the implementation plan](../../design_draft.md#L196), stages 0 and 2–6. Observability is excluded by request. The runtime includes Go preparation and orchestration plus native C++ Cashflow and PV. The legacy console path has different data structures.

## Evidence and cost model

[Saved measurements](../../heavy-million-8-benchmark-out/summary.json) for seed 20261209 show 1 million heavy deals, 706,136,863 flows and 4,942,958,041 PV rows. Four to eight physical E-cores reduced elapsed time from 158.27 to 106.49 s, a 1.49× speedup and 74.3% doubling efficiency. Peak RSS was 439 MiB. This run used tmpfs and discarded verified batches. The [short million](million-benchmark.md) produced 14 million PV rows in 158.12 s end to end. Heavy produces 353× as many rows. Its database elapsed time is unknown.

| Eight-core stage | Accumulated slot seconds | Share of 8 × elapsed |
|---|---:|---:|
| Cashflow rounding and Arrow assembly | 295.615 | 34.7% |
| Cashflow calculation | 278.504 | 32.7% |
| PV calculation and Arrow assembly | 187.698 | 22.0% |
| Parquet open and decode | 22.305 | 2.6% |
| Checksums | 6.367 | 0.7% |
| Unattributed including slot idle time | 61.398 | 7.2% |

[Timing definitions](heavy-million-8-cores.md). These are overlapping slot times. Each stage includes several operations. Individual optimization gains require separate measurements.

## Ranked changes to test

1. **Major · Eliminate repeated rate and schedule scans.** For one deal with K rate steps and A accrual subintervals, finding the next step and looking up the current rate from the beginning costs up to O(AK). Keep independent forward cursors for interest, principal and subsidy, giving O(A + K) per monotone stream. Retain the same subinterval boundaries and addition order. For P prepayments and annuity resets over M scheduled dates, two full counts cost O(PM). Start with lower_bound for dates ≥ t and upper_bound for dates > x, giving O(P log M) on sorted dates. Two monotone cursors can reach O(P + M). Test same-day reset, interest, principal and maturity together. [Accrual](../../tzummes_team_calculation_worker/src/calc.cpp#L92) · [Counts](../../tzummes_team_calculation_worker/src/calc.cpp#L467)

2. **Major · Reduce Cashflow conversion cost.** Each flow converts amount and balance to fixed six-place text and parses both back. That implies 1,412,273,726 round trips on heavy. First reserve all seven builders from actual flow counts and reserve string bytes. Measure formatting separately from allocation. Test a numeric fast path only with a proven equivalence guard and the original fallback. Simple scaling and rounding can change ties. Compare exact double bits for half cases, negative zero, large values and generated flows. Keep the historical PV precision step. [Conversion](../../tzummes_team_calculation_worker/src/service/cashflow_arrow.cpp#L133) · [Builders](../../tzummes_team_calculation_worker/src/service/cashflow_arrow.cpp#L293)

3. **Major · Stream PV blocks to the sink.** For F flows and S scenarios, the adapter concatenates seven input columns S times and repeats scenario strings. SQL reads only ID, sequence, scenario and PV. The repeated numeric columns alone occupy 36 bytes per output row, about 178 GB of cumulative logical payload on heavy, excluding strings and offsets. This is neither peak RSS nor measured DRAM traffic. Use a scenario callback with a borrowed Cashflow slice and a bounded PV value buffer. Let COPY read IDs and sequences from that slice. Keep the full adapter for callers requiring its schema. Extra PV storage falls from O(FS) to O(block size) plus O(F) common inputs per batch. Preserve transaction boundaries, counts and scenario order. [Adapter](../../tzummes_team_pv_worker/src/worker/arrow_adapter.cpp#L275) · [Sink](../../tzummes_team_calculation_worker/src/service/result_store.cpp#L180)

4. **Major · Reuse curve factors by payment date.** Each interior lookup uses binary search among K curve nodes, up to O(FS log K). For D distinct dates, build a bounded day-index table per pinned curve revision, report date and scenario. Expected work with hashed date indexing becomes O(DS log K + FS). Reuse the existing long-double interpolation. Bypass caching for sparse dates or low reuse. Measure D/F, cache size and lookup time first. SIMD currently processes values after factor lookup. [Factor](../../tzummes_team_pv_worker/src/curves/prepared_curve.h#L29) · [Loop](../../tzummes_team_pv_worker/src/worker/arrow_adapter.cpp#L277)

5. **Major · Budget the actual output.** The detailed SQL contract requires Ω(FS) writes. Benchmark COPY, indexes, WAL and commit time on increasing heavy samples before estimating capacity. Compare partitioning and bounded transaction sizes while preserving atomic visibility. A totals-only mode would change the product contract and requires a separate decision. [Result contract](../../design_draft.md#L119)

## Performance validation

Use identical Parquet hashes and CPU affinity for repeated 1/2/4/8-core runs. Measure fixed size and fixed deals per core separately. Report median and spread, rows/s, peak RSS, per-slot finish times and SQL bytes per row. With 58 groups across eight slots, compare scheduling by estimated flow count with the current assignment. Cap batches by expanded flows and bytes. Measure bandwidth against a local streaming baseline and collect cache misses and instructions before attributing scaling to memory. Roofline classification requires measured operations and transferred bytes. The current timings cannot establish saturation or a NUMA penalty. Rate and curve startup took 3.48 ms, giving little scope for faster YaFF loading in this workload.

## Checks and release gaps

Earlier local review runs rebuilt native targets with BUILD_WORKER_SERVICE=ON and PV_BUILD_ARROW=ON. Cashflow passed eight checks and PV passed five. Two timing benchmarks were disabled. Tests cover Arrow validation, task pinning, YaFF parity and fallback, historical versus scalar/SIMD PV, decimal cases and sliced arrays. A Compose reference run using existing images matched both financial hashes for 256 deals, 17,879 flows and 125,153 PV rows. Run ID 9384e098-7243-50a5-82c5-f1a19cdd11b6. The saved million timings above are historical. Temporary Go and isolated Compose logs were unavailable at final review, so their final status is unverified.

- **Major — CI coverage.** Default CMake jobs leave native and PV Arrow options off. Enable both and fail on empty test discovery. Go race/shuffle jobs need a PostgreSQL service and TEST_POSTGRES_DSN for repository tests. Generator fixture tests require the integration tag. [Cashflow](../../tzummes_team_calculation_worker/CMakeLists.txt#L49) · [PV](../../tzummes_team_pv_worker/CMakeLists.txt#L77) · [PostgreSQL](../../control-plane/internal/repository/postgres/storage_test.go#L30)
- **Blocker for versioned storage.** SQS redelivery repeats preparation before callback. A new VersionID for the same key can conflict with the already accepted revision. Persist the RAW identity to curated revision mapping. Replay after a lost callback response and assert successful message deletion. [SQS](../../data-prep/internal/transport/sqs/transport.go#L123) · [Conflict](../../control-plane/internal/service/runs.go#L137)
- **Major — recovery.** JetStream progress does not extend the Control Plane lease. Unlimited deliveries can outlive an attempt. Bound stale work and test a database stall beyond the lease with an RSS assertion. The existing replay case kills the worker before publication. Also lose ACKs after publication and after acceptance, then verify one visible result. [Worker](../../tzummes_team_calculation_worker/src/service/main.cpp#L148) · [Scenarios](../scripts/check_worker_flow.py#L249)
- **Major — rollout.** Verify SELECT access to completed_attempts at startup. The supplied legacy scenario expects failure because legacy S3 output links are rejected. Demonstrate completion of queued work during rollback before relying on the switch. [Schema](../../control-plane/internal/repository/postgres/storage.go#L40) · [Legacy](../scripts/check_worker_flow.py#L447) · [Existing integration evidence](integration.md)

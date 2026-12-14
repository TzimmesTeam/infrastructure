# Goldfish Annotated Review Report

**Target:** [design_draft.md](../../design_draft.md) (full file, excluding observability by request)

**Status: resolved**

The user chose implementation fixes. Items 2–6 were addressed in code. Items 1 and 7 remain contested as design deviations. The original findings below describe the pre-fix state. RAW reprocessing on versioned storage remains a separate risk.

## Verification on 12 December 2026

- Built the native worker and Control Plane from the working tree. Nine Cashflow and five PV CTest checks passed. Two timing benchmarks were disabled. Control Plane race tests passed against PostgreSQL 16, including isolation of leases between runs.
- In an isolated Compose project, three ID tasks queued before switching to v2 and three v2 tasks queued before rollback completed after their respective switches. Both directions matched the ordinary 256-deal reference with 17,879 Cashflow and 125,153 PV rows. The legacy adapter expects consecutive IDs in source order and scans the source per batch.
- Blocking COPY for 13 seconds with an eight-second lease left four tasks queued and zero redeliveries at both samples. Peak RSS sampled during the stall was 46.55 MiB against 512 MiB. Six batches completed with 512 deals, 35,507 Cashflow and 248,549 PV rows. Run c4ec6a08-0322-5092-a62d-bd08953d048d.
- Fault injection confirmed task redelivery for 8dfefadb-0c34-51a2-8b9e-ca828fb9752a and event redelivery for stream sequence 40. Both 32-deal runs retained one accepted attempt and 17,969 PV rows each.
- The memory checks cover emitted flows, bounded Arrow allocations and sampled process usage. Native scratch allocations and allocator overhead still affect RSS. Remote GitHub Actions execution was not verified. See [integration instructions](integration.md).

## Prioritized Findings & AI Suggestions

### 1. SQS replay on versioned storage [Implementation Readiness] - Severity: Blocker

- **Affected Scope:** [Lines 72-83](../../design_draft.md#L72-L83) (Data Prep)
- **Discrepancy Description:** SQS redelivery repeats preparation before callback.
- **Rationale:** A new VersionID for the same key can conflict with the already accepted revision.
- ***AI Suggestion:*** CONTEST
- ***Justification:*** The design explicitly defers RAW reprocessing. The risk remains a blocker for versioned SQS recovery. Identical callback replay and changed revisions have different semantics. See data-prep/internal/transport/sqs/transport.go:127–151 and control-plane/internal/service/runs.go:137–150.
- ***Proposed Edit:***
  - Location: Data Prep, 72-83
  - Change: Keep current callback semantics. Track RAW identity to revision persistence separately.

### 2. Legacy completion [Implementation Readiness] - Severity: Major

- **Affected Scope:** [Lines 322-322](../../design_draft.md#L322-L322) (Rollout)
- **Discrepancy Description:** The supplied legacy scenario expects failure because legacy S3 output links are rejected.
- **Rationale:** Demonstrate completion of queued work during rollback before relying on the switch.
- ***AI Suggestion:*** PROPOSE FIX
- ***Justification:*** control-plane/internal/service/transitions.go:30 rejects output_links. infrastructure/scripts/check_worker_flow.py:447–461 treats failure as expected. The supplied profile cannot demonstrate successful drain.
- ***Proposed Edit:***
  - Location: Rollout, 322-322
  - Change: Перед переключением оставить одну задачу v1 в очереди, запустить совместимую пару сервисов и проверить успешное завершение v1 и уже начатого v2. Сценарий legacy считать отрицательной проверкой.

### 3. Memory accounting [Implementation Readiness] - Severity: Major

- **Affected Scope:** [Lines 283-288](../../design_draft.md#L283-L288) (Backpressure)
- **Discrepancy Description:** The flow budget is applied after individual flow vectors are built.
- **Rationale:** Arrow pool limits cover a subset of retained memory.
- ***AI Suggestion:*** PROPOSE FIX
- ***Justification:*** tzummes_team_calculation_worker/src/service/pipeline.cpp:43–81 caps Arrow and adapts blocks. cashflow_arrow.cpp:257–276 materializes native vectors before checking their size. A single oversized deal can exceed the estimate. No process OOM was observed.
- ***Proposed Edit:***
  - Location: Backpressure, 283-288
  - Change: Учитывать память векторов Cashflow до расширения буферов. Проверить одну сверхлимитную сделку и несколько параллельных блоков. При превышении лимита завершать попытку без частичного коммита.

### 4. Long database stall [Implementation Readiness] - Severity: Major

- **Affected Scope:** [Lines 283-288](../../design_draft.md#L283-L288) (Backpressure)
- **Discrepancy Description:** JetStream progress does not extend the Control Plane lease.
- **Rationale:** Unlimited deliveries can outlive an attempt.
- ***AI Suggestion:*** PROPOSE FIX
- ***Justification:*** main.cpp:93,154 in the native service renews broker progress and sets unlimited delivery. control-plane/internal/service/transitions.go:35–36 expires attempts independently. infrastructure/scripts/check_worker_flow.py:249–282 samples RSS two seconds apart without a budget assertion. A retry storm is unverified.
- ***Proposed Edit:***
  - Location: Backpressure, 283-288
  - Change: Удерживать блокировку дольше RUN_LEASE_TTL, проверить верхние границы RSS, чтения S3 и повторных доставок, затем снять блокировку и проверить завершение очереди и уникальность результатов.

### 5. Lost acknowledgements [Implementation Readiness] - Severity: Major

- **Affected Scope:** [Lines 246-248](../../design_draft.md#L246-L248) (Result publication)
- **Discrepancy Description:** The existing replay case kills the worker before publication.
- **Rationale:** Also lose ACKs after publication and after acceptance, then verify one visible result.
- ***AI Suggestion:*** PROPOSE FIX
- ***Justification:*** infrastructure/scripts/check_worker_flow.py:285–295 exercises the commit-to-publication window. Both later ACK windows require distinct fault injection.
- ***Proposed Edit:***
  - Location: Result publication, 246-248
  - Change: Раздельно потерять ACK задачи после публикации события и ACK события после коммита Control Plane. В обоих случаях подтвердить повторную доставку и ровно одну видимую попытку.

### 6. Default CI coverage [Implementation Readiness] - Severity: Major

- **Affected Scope:** [Lines 270-277](../../design_draft.md#L270-L277) (Native build)
- **Discrepancy Description:** Default CMake jobs leave native and PV Arrow options off.
- **Rationale:** Go race/shuffle jobs need a PostgreSQL service and TEST_POSTGRES_DSN for repository tests.
- ***AI Suggestion:*** PROPOSE FIX
- ***Justification:*** Cashflow CMakeLists.txt:49 and PV CMakeLists.txt:77–79 default to optional targets. control-plane/internal/repository/postgres/storage_test.go:30 skips without a DSN. This is a regression coverage gap. Local native runs exist.
- ***Proposed Edit:***
  - Location: Native build, 270-277
  - Change: В CI включить BUILD_WORKER_SERVICE=ON и PV_BUILD_ARROW=ON в соответствующих сборках, проверять наличие целевых тестов и запускать интеграционные тесты Control Plane с TEST_POSTGRES_DSN.

### 7. Performance proposals [Implementation Readiness] - Severity: Major

- **Affected Scope:** [Lines 103-117](../../design_draft.md#L103-L117) (Arrow schema)
- **Discrepancy Description:** The adapter concatenates seven input columns S times and repeats scenario strings.
- **Rationale:** SQL reads only ID, sequence, scenario and PV.
- ***AI Suggestion:*** CONTEST
- ***Justification:*** tzummes_team_pv_worker/src/worker/arrow_adapter.cpp:290–315 emits the specified schema. result_store.cpp:183–190 uses a subset. Streaming, cursor scans, faster rounding and date memoization are optional optimizations. Redis is conditional under line 295.
- ***Proposed Edit:***
  - Location: Arrow schema, 103-117
  - Change: Keep the public schema and rounding rules. Benchmark any internal fast path separately.

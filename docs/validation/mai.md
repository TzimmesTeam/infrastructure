# MAI: diagnostic only

Run `make reference-diagnostic` from infrastructure with sibling data-prep and the original
MAI-check.csv in the workspace root. SHA-256 pins are in tests/reference/manifest.json.
The supplied MAI CSV is byte-identical to data-prep/deals.csv. It contains 55 deals,
not 60. The report date is 2022-08-31. Do not copy restricted data to Git or CI logs.

MAI-check.csv is a previous replay, not an expected schedule. It contains a single
value per event (amount, reset rate or bucket balance), comma decimal, six displayed
places. Its occurrence numbers distinguish repeated events but the comparison order
cannot establish the original order. Of 3,069 reference rows, 324 were marked exact,
503 matched to cents, 2,127 differed and 115 were missing. Another 33 were extra.
All 42 reference prepayments are absent. All 42 refer to records whose behavior_model_cd
is blank in the supplied CSV. This does not identify a valid prepayment policy.

Deal 1: the source day count is ACT/ACT; 11 versus 12 days to 2022-09-11
changes both interest and principal. Do not add a day globally. Confirm the accrual
anchor, calendar, rounding, original CBKEY1M observations and projections, deal 5 ANN
rule, model parameters and original schedule order before approving revisions.
Keep source_principal_payment for audit; the legacy columns remain normalized.

## Release comparison

On the restricted runner provide REFERENCE_DIR with the approved inputs and ACTUAL_DIR
with fresh exports from one run. Run `make reference-release`. A null digest blocks
comparison; update pins only after independent review. CSV files are UTF-8 with
semicolon separators. mai-events.csv needs deal_id, date, event_type and all reference
columns, including amounts, rates, balances, sequence and bucket ends. Export in source
order, with decimals at the agreed precision. The comparison pairs occurrences, checks
order, distinguishes blank from zero and prints counts, not portfolio values.
excel-values.csv uses scenario and bucket keys. The comparator does not generate
worker outputs, certify curve provenance or recalculate Excel formulas.

## Isolated server replay, 2026-12-15

The original Compose project was not stopped. The disposable runs used
COMPOSE_PROJECT_NAME=irrbbj9aohi and irrbbj9aohiclean, ports 28080/28081, local
images and a Linux amd64 Data Prep binary mounted at /app. Evidence under
`~/irrbb.J9AOhi`: images.json, first, second, third, fourth, clean, clean-repeat,
recovery. The first pair used the original image, the second the modified binary
and the last the modified binary with fresh volumes. All six successful checks:
256 generated deals, three batches, 17,879 cash flows and 125,153 PV rows.

- CF SHA-256: 792ffe8bddf8574b3d905b4e3a21063e0c9c6c671f8fa8149afe68fc9ef722b5
- PV SHA-256: 41ad7aacf334ba69e28aa6f2d0c618e77869e54f1e4c7b875955e4a0be399b31

To repeat in a new disposable checkout, build from data-prep with
`CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -o ../infrastructure/prep ./cmd/prep`.
Transfer only deployment files and the executable. From infrastructure on Linux:

~~~sh
export COMPOSE_PROJECT_NAME=irrbbcheck$(date +%s)
export BASELINE_CP_PORT=28081 BASELINE_PREP_PORT=28080 PULL_POLICY=never
printf 'services:\n  data-prep:\n    volumes:\n      - %s/prep:/app:ro\n' "$PWD" |
  docker compose -f devops/apps/compose.yaml -f - up --no-build -d --wait --wait-timeout 180
make check OUTPUT=run-one && make check OUTPUT=run-two
docker compose -f devops/apps/compose.yaml down
~~~

Compare local image IDs with the recorded inventory before running. Tags alone are
not immutable. A check during container replacement lost its callback connection;
the two fresh runs started after readiness. Worker restart after commit passed on
the original stack. Lost task and result ACK tests passed on 32 deals with the
fault flags in docs/integration.md; without injection the ACK test timed out.
These are PostgreSQL checks, not S3 publication tests. New C++ domain APIs were
unit-tested locally, not deployed. No 1.5M timing or Phase 2 qualification.

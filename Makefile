.DEFAULT_GOAL := up
.PHONY: reference-test reference-diagnostic reference-release
reference-test:
	python3 -m unittest discover -s tests

reference-diagnostic: reference-test
	python3 scripts/compare_reference.py --diagnostic "../MAI-check.csv" --portfolio "../data-prep/deals.csv"

reference-release: reference-test
	@test -n "$(REFERENCE_DIR)" && test -n "$(ACTUAL_DIR)" || { echo "Set REFERENCE_DIR and ACTUAL_DIR"; exit 1; }
	python3 scripts/compare_reference.py --release "$(REFERENCE_DIR)" --actual "$(ACTUAL_DIR)"
COMPOSE := docker compose
OUTPUT ?= baseline-out
REPORT_UI_PORT ?= 28082
BASELINE_PREP_PORT ?= 18080
UI_URL := http://127.0.0.1:$(REPORT_UI_PORT)
PREP_URL := http://127.0.0.1:$(BASELINE_PREP_PORT)

.PHONY: up down ps logs health check pull config package images

config:
	$(COMPOSE) --profile tools config --quiet

images: config
	python3 scripts/stack_images.py

pull: images
	$(COMPOSE) pull postgres nats localstack minio bucket-init clickhouse

up: images
	@python3 scripts/stack_password.py
	$(COMPOSE) up --no-build --detach --wait --wait-timeout 180
	@$(MAKE) --no-print-directory health
	@printf 'small_ui  %s/\n' "$(UI_URL)"

down:
	$(COMPOSE) down

ps:
	$(COMPOSE) ps --all

logs:
	$(COMPOSE) logs --follow --tail 100

health: config
	@for url in $(UI_URL)/ $(PREP_URL)/health/ready; do \
		curl -fsS --retry 30 --retry-all-errors --retry-delay 1 --max-time 3 --retry-max-time 60 "$$url" -o /dev/null || exit 1; \
	done
	@$(COMPOSE) exec -T clickhouse sh -c 'clickhouse-client --user reporter --password "$$CLICKHOUSE_PASSWORD" -q "SELECT 1 FROM default.report_payments LIMIT 0"'

check: health
	ZIMMES_COMPOSE_FILE="$(CURDIR)/docker-compose.yml" PULL_POLICY=never python3 scripts/check_worker_flow.py --via-ui --output "$(OUTPUT)"

package: config
	mkdir -p dist
	tar -czf dist/zimmes-infrastructure.tar.gz contracts Makefile README.md docker-compose.yml devops/apps/*.yaml devops/apps/*.sh devops/apps/portfolio.yml devops/apps/market/curve.json devops/apps/market/rates.json migrations/*/*.sql \
		scripts/*.py docs/baseline/*.json docs/baseline/v2.1/*.json docs/integration.md docs/verification-v2.1.md

.PHONY: contracts contracts-lint contracts-check
contracts:
	./contracts/generate.sh

contracts-lint:
	cd contracts && buf format --exit-code -d && buf lint && buf build -o /dev/null

contracts-check: contracts-lint
	./contracts/generate.sh --check

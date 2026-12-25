.DEFAULT_GOAL := up
.PHONY: reference-test reference-diagnostic reference-release
reference-test:
	python3 -m unittest discover -s tests

reference-diagnostic: reference-test
	python3 scripts/compare_reference.py --diagnostic "../MAI-check.csv" --portfolio "../data-prep/deals.csv"

reference-release: reference-test
	@test -n "$(REFERENCE_DIR)" && test -n "$(ACTUAL_DIR)" || { echo "Set REFERENCE_DIR and ACTUAL_DIR"; exit 1; }
	python3 scripts/compare_reference.py --release "$(REFERENCE_DIR)" --actual "$(ACTUAL_DIR)"
COMPOSE := docker compose -f devops/apps/compose.yaml
BASELINE_CP_PORT ?= 18081
BASELINE_PREP_PORT ?= 18080
OUTPUT ?= baseline-out
PULL_POLICY ?= always
CP_URL := http://127.0.0.1:$(BASELINE_CP_PORT)
PREP_URL := http://127.0.0.1:$(BASELINE_PREP_PORT)

.PHONY: up down ps pull nomad-install compose-up compose-down compose-ps compose-pull logs check config package

nomad-install:
	bash devops/nomad/deploy.sh install

up down pull:
	bash devops/nomad/deploy.sh $@

ps:
	bash devops/nomad/deploy.sh status

config:
	$(COMPOSE) --profile tools config --quiet

compose-pull:
	$(COMPOSE) --profile tools pull

compose-up: config
	$(COMPOSE) up --no-build --detach --wait --wait-timeout 180
	@for url in $(CP_URL)/readyz $(PREP_URL)/health/ready; do \
		curl -fsS --retry 30 --retry-all-errors --retry-delay 1 --max-time 3 --retry-max-time 60 "$$url" -o /dev/null || exit 1; \
	done
	@printf 'Control Plane  %s/readyz\nData Prep      %s/health/ready\n' "$(CP_URL)" "$(PREP_URL)"

compose-down:
	$(COMPOSE) down

compose-ps:
	$(COMPOSE) ps --all

logs:
	$(COMPOSE) logs --follow --tail 100

check: config
ifneq ($(PULL_POLICY),never)
	$(COMPOSE) --profile tools pull --policy $(PULL_POLICY) generator
endif
	PULL_POLICY=never python3 scripts/check_worker_flow.py --reference --output "$(OUTPUT)"

package: config
	mkdir -p dist
	tar -czf dist/zimmes-infrastructure.tar.gz contracts Makefile README.md devops/nomad/deploy.sh devops/nomad/job.py devops/nomad/server.hcl devops/nomad/fintech-nomad.service devops/nomad/edge.conf.example devops/nomad/gateway.conf devops/apps/native.yaml devops/apps/compose.yaml devops/apps/control-plane.yaml devops/apps/data-prep.yaml \
		devops/apps/portfolio.yml devops/apps/init-sqs.sh devops/apps/migrate.sh migrations/*/*.sql \
		scripts/check_worker_flow.py scripts/portfolio.py docs/baseline/*.json docs/baseline/v2.1/*.json docs/integration.md docs/verification-v2.1.md

.PHONY: contracts contracts-lint contracts-check
contracts:
	./contracts/generate.sh

contracts-lint:
	cd contracts && buf format --exit-code -d && buf lint && buf build -o /dev/null

contracts-check: contracts-lint
	./contracts/generate.sh --check

CONFIG ?= baseline
CONCURRENCY ?= 4
export CONFIG
DC = docker compose
RUN = $(DC) run --rm -T --no-deps runner
.PHONY: up health seed test eval load down clean traces release-check demo local-model
.env:
	python3 tools/env.py
up: .env
	$(DC) build app
	$(DC) up -d --no-build db domain app traces
health:
	$(RUN) python -m tools.run health
seed:
	$(RUN) python -m nimbus.search
test: up seed
	$(RUN) sh -c 'python -m unittest discover -v >reports/results/tests.txt 2>&1; code=$$?; cat reports/results/tests.txt; exit $$code'
eval: up seed
	$(RUN) python -m tools.run eval
	python3 -m tools.score --config $(CONFIG)
load: up seed
	$(RUN) python -m tools.run load --concurrency $(CONCURRENCY)
down:
	$(DC) down
clean:
	$(DC) down --volumes
local-model:
	sh tools/local-model.sh
demo: up seed
	$(RUN) python -m tools.run demo
release-check: test
	$(RUN) python -m tools.run gate
dev: up seed
	$(RUN) python -m tools.run dev
.PHONY: compare
compare: up seed
	$(RUN) env CONFIG=baseline python -m tools.run eval
	$(RUN) env CONFIG=candidate python -m tools.run eval

.PHONY: grade load-all
grade:
	python3 -m tools.score
load-all: up seed
	$(RUN) python -m tools.run load --concurrency 1
	$(RUN) python -m tools.run load --concurrency 4
	$(RUN) python -m tools.run load --concurrency 8
.PHONY: clean-check
clean-check:
	sh tools/clean-check.sh
.PHONY: transfer
transfer: CONFIG = candidate
transfer: up seed
	$(RUN) python -m tools.transfer

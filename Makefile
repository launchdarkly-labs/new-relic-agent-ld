SHELL := /bin/bash
PY := .venv/bin/python
ENV := set -a; [ -f .env ] && source .env; set +a;

.PHONY: up down setup test lint round spike-local spike-nrql spike-schedule spike-matrix soak venv

venv:            ## create the local virtualenv with pinned deps
	uv venv --python 3.12 .venv
	uv pip install --python $(PY) -r shop/requirements.txt -r swarm/requirements.txt pytest==8.4.1 ruff==0.12.7

up:              ## start redis, shop, swarm with Compose
	docker compose up --build -d

down:            ## stop everything
	docker compose down

setup:           ## create the flag and rule, confirm context kinds and metrics
	$(ENV) $(PY) scripts/setup_ld.py

test:            ## unit tests
	$(PY) -m pytest -q

lint:            ## ruff format + check
	$(PY) -m ruff format . && $(PY) -m ruff check .

# make round FAILURE=latency SEVERITY=2 STEPS=10:60,25:60,50:60
FAILURE ?= latency
SEVERITY ?= 2
STEPS ?= 10:60,25:60,50:60
round:           ## run one guarded release round from the command line
	$(ENV) REDIS_URL=redis://localhost:6379/0 $(PY) scripts/spike_round.py --failure $(FAILURE) --severity $(SEVERITY) --steps $(STEPS)

spike-local:     ## offline proof of hook behaviour (no credentials needed)
	$(PY) scripts/spike_local_hook.py

spike-nrql:      ## NerdGraph queries for attribute names and cost
	$(ENV) $(PY) scripts/spike_nrql.py

spike-schedule:  ## find the shortest step duration the release API accepts
	$(ENV) $(PY) scripts/spike_schedule.py

spike-matrix:    ## every failure mode and severity, one round each
	$(ENV) REDIS_URL=redis://localhost:6379/0 $(PY) scripts/spike_matrix.py

soak:            ## four-hour soak test (Milestone 6)
	@echo "soak test arrives in Milestone 6"; exit 1

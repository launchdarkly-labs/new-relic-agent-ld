SHELL := /bin/bash
PY := .venv/bin/python
ENV := set -a; [ -f .env ] && source .env; set +a;

.PHONY: up down setup test lint failure failure-show failure-clear caddy-validate round round-abort replay replay-stop leaderboard-clear ten-rounds sim-phones spike-round spike-local spike-nrql spike-schedule spike-matrix soak venv

venv:            ## create the local virtualenv with pinned deps
	uv venv --python 3.12 .venv
	uv pip install --python $(PY) -r shop/requirements.txt -r swarm/requirements.txt -r stage/requirements.txt pytest==8.4.1 pytest-asyncio ruff==0.12.7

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

# make failure FAILURE=latency SEVERITY=2   (then start a guarded rollout in the LaunchDarkly UI)
failure:         ## set the failure mode the new version applies
	$(ENV) REDIS_URL=redis://localhost:6379/0 $(PY) scripts/failure.py set $(FAILURE) $(SEVERITY)

failure-show:    ## show the current failure mode
	$(ENV) REDIS_URL=redis://localhost:6379/0 $(PY) scripts/failure.py show

failure-clear:   ## clear the failure mode
	$(ENV) REDIS_URL=redis://localhost:6379/0 $(PY) scripts/failure.py clear

caddy-validate:  ## check the Caddyfile
	docker run --rm -v $(PWD)/caddy/Caddyfile:/etc/caddy/Caddyfile:ro caddy:2.11.9-alpine caddy validate --config /etc/caddy/Caddyfile

# make round FAILURE=latency SEVERITY=2
FAILURE ?= latency
SEVERITY ?= 2
round:           ## run one full round through stage and follow it on the wall
	docker compose exec -T stage python -m stage.cli round --failure $(FAILURE) --severity $(SEVERITY)

round-abort:     ## operator stop for the running round
	docker compose exec -T stage python -m stage.cli abort

replay:          ## play the newest recorded round on the wall, with the Recorded run badge
	docker compose exec -T stage python -m stage.cli replay

replay-stop:     ## stop the replay and return the wall to live
	docker compose exec -T stage python -m stage.cli replay-stop

leaderboard-clear: ## remove every leaderboard entry
	docker compose exec -T stage python -m stage.cli clear-leaderboard

ten-rounds:      ## ten rounds back to back through the console path, checking cleanup after each
	$(ENV) $(PY) scripts/ten_rounds.py

PHONES ?= 50
sim-phones:      ## simulated phones join over HTTPS and play through one round
	$(ENV) $(PY) scripts/sim_phones.py --phones $(PHONES)

# make spike-round FAILURE=latency SEVERITY=2 STEPS=10:60,25:60,50:60
STEPS ?= 10:60,25:60,50:60
spike-round:     ## Milestone 0 script: one release straight through the REST API, no stage
	$(ENV) REDIS_URL=redis://localhost:6379/0 $(PY) scripts/spike_round.py --failure $(FAILURE) --severity $(SEVERITY) --steps $(STEPS)

spike-local:     ## offline proof of hook behaviour (no credentials needed)
	$(PY) scripts/spike_local_hook.py

spike-nrql:      ## NerdGraph queries for attribute names and cost
	$(ENV) $(PY) scripts/spike_nrql.py

spike-schedule:  ## find the shortest step duration the release API accepts
	$(ENV) $(PY) scripts/spike_schedule.py

spike-matrix:    ## every failure mode and severity, one round each
	$(ENV) REDIS_URL=redis://localhost:6379/0 $(PY) scripts/spike_matrix.py

# make soak            four hours
# make soak HOURS=0.25 a quick run
HOURS ?= 4
soak:            ## rounds back to back for HOURS, with phones and stage restarts mid-round
	$(ENV) $(PY) scripts/soak.py --hours $(HOURS)

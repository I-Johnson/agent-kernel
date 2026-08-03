.DEFAULT_GOAL := help
COMPOSE := docker compose
RUN := $(COMPOSE) run --rm engine

.PHONY: help build up down nuke migrate test lint fmt typecheck check ci shell psql logs kill-engine

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

build: ## Build the engine image
	$(COMPOSE) build

up: ## Start postgres and wait for it to be healthy
	$(COMPOSE) up -d postgres
	@echo "postgres is up on localhost:5433"

down: ## Stop everything, keep data
	$(COMPOSE) down

nuke: ## Stop everything and drop the database volume
	$(COMPOSE) down -v

migrate: ## Apply migrations/*.sql to $$DATABASE_URL (idempotent)
	$(RUN) python -m agent_kernel.store.migrate

test: ## Run the test suite in-container
	$(RUN) pytest

lint: ## ruff check
	$(RUN) ruff check .

fmt: ## ruff format + fix
	$(RUN) ruff format .
	$(RUN) ruff check --fix .

typecheck: ## mypy --strict
	$(RUN) mypy

check: lint typecheck test ## Everything CI runs

ci: build check ## Full cold-start verification

shell: ## Interactive shell in the engine container
	$(RUN) bash

psql: ## psql into the dev database
	$(COMPOSE) exec postgres psql -U kernel -d agent_kernel

logs: ## Tail all logs
	$(COMPOSE) logs -f

kill-engine: ## SIGKILL the engine container (crash-recovery demo)
	docker kill --signal=KILL $$($(COMPOSE) ps -q engine)

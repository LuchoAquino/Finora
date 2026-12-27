# Project shortcuts. `make help` lists the commands.
.PHONY: help install up down migrate bot webhook-off prod-setup prod-migrate import-notion check eval-photos test lint

help:  ## List the commands
	@grep -E "^[a-z-]+:.*##" $(MAKEFILE_LIST) | awk -F ":.*## " '{printf "  make %-14s %s\n", $$1, $$2}'

install:  ## Install the dependencies (uv)
	uv sync

up:  ## Start the local Postgres (Docker)
	docker compose up -d --wait

down:  ## Stop the local Postgres (the data is kept)
	docker compose down

migrate:  ## Apply the pending schema migrations (Alembic)
	uv run alembic upgrade head

bot:  ## Start the bot on your PC (polling). Ctrl+C to stop
	uv run python -m finora.bot

webhook-off:  ## Disconnect production to use the bot on your PC (to go back, restart the service on Render)
	uv run python -m finora.bot --webhook-off

prod-setup:  ## Set up production once: secrets/prod.env, tables in Neon and a copy of your data
	uv run python scripts/prod_setup.py

prod-migrate:  ## Apply the pending migrations to Neon (before pushing a change that needs them)
	FINORA_ENV_FILE=secrets/prod.env uv run alembic upgrade head

import-notion:  ## Import data/private/notion_expenses.csv (USER_ID=<id> if there are several ALLOWED_USER_IDS)
	uv run python -m finora.importers.notion $(if $(USER_ID),--user $(USER_ID))

check:  ## Check the external services configured in .env
	uv run python scripts/check_services.py

eval-photos:  ## Measure photo reading against data/private/samples/expected.json (uses Groq quota)
	uv run python scripts/eval_photos.py

test:  ## Tests
	uv run pytest -q

lint:  ## Check style and common mistakes (ruff)
	uv run ruff check . && uv run ruff format --check .

# Atajos del proyecto. `make help` lista los comandos.
.PHONY: help install up down migrate bot import-notion check eval-photos test lint

help:  ## Lista los comandos
	@grep -E "^[a-z-]+:.*##" $(MAKEFILE_LIST) | awk -F ":.*## " '{printf "  make %-14s %s\n", $$1, $$2}'

install:  ## Instala las dependencias (uv)
	uv sync

up:  ## Arranca Postgres local (Docker)
	docker compose up -d --wait

down:  ## Para Postgres local (los datos se conservan)
	docker compose down

migrate:  ## Aplica las migraciones pendientes del esquema (Alembic)
	uv run alembic upgrade head

bot:  ## Arranca el bot en tu PC (polling). Ctrl+C para parar
	uv run python -m finora.bot

import-notion:  ## Importa data/private/notion_expenses.csv (USER_ID=<id> si hay varios ALLOWED_USER_IDS)
	uv run python -m finora.importers.notion $(if $(USER_ID),--user $(USER_ID))

check:  ## Verifica los servicios externos configurados en .env
	uv run python scripts/check_services.py



eval-photos:  ## Mide la lectura de fotos contra data/private/samples/expected.json (gasta cuota de Groq)
	uv run python scripts/eval_photos.py


test:  ## Tests
	uv run pytest -q

lint:  ## Revisa estilo y errores comunes (ruff)
	uv run ruff check . && uv run ruff format --check .

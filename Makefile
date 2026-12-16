.PHONY: setup migrate seed run test clean help

VENV ?= .venv
ifeq ($(OS),Windows_NT)
VENV_PYTHON := $(VENV)/Scripts/python.exe
VENV_PIP := $(VENV)/Scripts/python.exe -m pip
else
VENV_PYTHON := $(VENV)/bin/python
VENV_PIP := $(VENV)/bin/pip
endif

PYTHON ?= python

help: ## Show available commands
	@echo "Available targets:"
	@echo "  make setup    Create .venv and install dependencies"
	@echo "  make migrate  Apply SQL migrations"
	@echo "  make seed     Load seed data"
	@echo "  make run      Start the API server"
	@echo "  make test     Run automated pytest suite (public tests run separately)"
	@echo "  make clean    Remove __pycache__ and .pytest_cache"

setup: $(VENV_PYTHON) ## Create .venv and install dependencies
	$(VENV_PIP) install --upgrade pip
	$(VENV_PIP) install -r requirements.txt
	@echo "Setup complete. Activate the venv, copy .env.example to .env, then set DATABASE_URL."

$(VENV_PYTHON):
	$(PYTHON) -m venv $(VENV)

migrate: ## Apply SQL migrations
	$(VENV_PYTHON) -m app.db.migrate

seed: ## Load seed data
	$(VENV_PYTHON) -m seed.load_seed

run: ## Start the API server
	$(VENV_PYTHON) -m uvicorn app.main:app --reload

test: ## Run automated pytest suite (public contract tests run separately against a running service)
	$(VENV_PYTHON) -m pytest -q --ignore=tests/public

clean: ## Remove local caches
	find . -type d -name "__pycache__" -exec rm -rf {} +
	find . -type d -name ".pytest_cache" -exec rm -rf {} +

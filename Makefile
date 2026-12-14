# SchoolSync: fill in every target. On a machine with only Python 3.11+ and PostgreSQL 16,
#   make setup migrate seed run   starts the service, and   make test   runs all your tests.
# Settings come from the environment (see .env.example). Keep these targets; add more if you like.

.PHONY: setup migrate seed run test

# Use the virtualenv Python for the current OS.
ifeq ($(OS),Windows_NT)
VENV_PYTHON := .venv/Scripts/python
else
VENV_PYTHON := .venv/bin/python
endif

setup:    ## create a virtual environment and install dependencies
	python -m venv .venv
	$(VENV_PYTHON) -m pip install --upgrade pip
	$(VENV_PYTHON) -m pip install -r requirements-dev.txt

migrate:  ## create every table your service needs, on an empty database
	$(VENV_PYTHON) -m app.db.migrate

seed:     ## load the raw rows (hint: python seed/load_seed.py)
	$(VENV_PYTHON) seed/load_seed.py

run:      ## start the API on http://localhost:8000
	$(VENV_PYTHON) -m uvicorn app.main:app --host 0.0.0.0 --port 8000

test:     ## run your unit and database tests, then tests/public against the running service
	$(VENV_PYTHON) -m pytest -q

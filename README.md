# SchoolSync (Zenalyst Take-Home)

SchoolSync is a backend service for ingesting messy school CSV exports, proposing/reviewing schema mappings, building versioned clean tables, and validating candidate joins. It is implemented as a small FastAPI + PostgreSQL 16 service.

## What is implemented

- Tenant-scoped API (`X-Api-Key` header) with RFC 9457 problem responses.
- Schema suggestion evaluation and approval flow (`/suggestions`, `/approve`).
- Immutable dataset schema versions and version listing/detail endpoints.
- Asynchronous clean-table builds with job status, typed clean rows, rejected values, and rebuild replacement (no duplicate publication).
- Join validation over published clean builds (`/joins/check`) using dataset column meanings.
- Structured JSON request logging (`request_id`, `tenant_id`, method/path/status/duration).
- SQL migrations in `app/db/migrations/` (applied via `make migrate`).

Bonus activate/rollback endpoints are **not implemented** in this stage (deferred until core review/approval).

## Architecture (high level)

- `app/api/`: FastAPI routes, auth/deps, error mapping, middleware.
- `app/domain/`: pure/transactional business logic (suggestion checks, schema diff, build transform/publish, join analysis).
- `app/db/`: DB connection + migration runner.
- `tests/unit`, `tests/db`, `tests/test_api_phase*.py`: automated tests. `tests/public` is assignment-provided contract tests (unchanged).

Key design choices:
- **Tenant isolation**: tenant is resolved from API key middleware and all DB reads/writes are filtered by `tenant_id`.
- **Parameterized SQL only**: no dynamic SQL identifiers/values from request payloads; join keys are looked up as JSON data values (`values_json ->> key`) not SQL identifiers.
- **Build publication safety**: rows/rejections are staged by `job_id`; a completed build is published by swapping `build_publications` in one DB transaction. Readers resolve the published job id, so in-progress builds do not expose partial rows.
- **Join semantics**: empty keys (`NULL`/JSON null/empty string) never match and are excluded from denominators/uniqueness; match rate is left non-empty matched / left non-empty; unsafe when double-counts or match rate < 0.95.

## Requirements

- Python 3.11+ (project developed/tested in this workspace with Python 3.14.2; see limitations).
- PostgreSQL 16 running locally.
- Dependencies from `requirements.txt` (FastAPI/uvicorn/psycopg/pytest/python-dotenv).

## Environment

Copy `.env.example` to `.env` and set values:

```env
DATABASE_URL=postgresql://USER:PASSWORD@localhost:5432/schoolsync
TEST_DATABASE_URL=postgresql://USER:PASSWORD@localhost:5432/schoolsync_test
BASE_URL=http://127.0.0.1:8000
```

`seed/tenants.json` maps API keys to tenant ids (used by app and public tests).

## Setup / run (Windows PowerShell)

```powershell
python -m venv .venv
. .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env  # then edit DATABASE_URL/TEST_DATABASE_URL
make migrate
make seed
make run
```

## Setup / run (POSIX)

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env  # then edit DATABASE_URL/TEST_DATABASE_URL
make migrate
make seed
make run
```

`make` targets are thin wrappers: `make migrate` runs `python -m app.db.migrate`, `make seed` runs `python -m seed.load_seed`, `make run` starts uvicorn, `make test` runs the automated pytest suite (`tests/`).

## API workflow (example)

Use a tenant key from `seed/tenants.json`:

```bash
# create suggestion
curl -X POST http://127.0.0.1:8000/v1/tenants/green_valley/suggestions \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: <tenant-key>" \
  -d '{"dataset":"students","columns":[...]}'

# start build
curl -X POST http://127.0.0.1:8000/v1/tenants/green_valley/datasets/students/builds \
  -H "Content-Type: application/json" -H "X-Api-Key: <tenant-key>" \
  -d '{"version":1}'

# poll job / read rows / check join
curl -H "X-Api-Key: <tenant-key>" http://127.0.0.1:8000/v1/tenants/green_valley/jobs/<job_id>
curl -H "X-Api-Key: <tenant-key>" "http://127.0.0.1:8000/v1/tenants/green_valley/datasets/students/rows?version=1&limit=50"
curl -X POST http://127.0.0.1:8000/v1/tenants/green_valley/joins/check \
  -H "Content-Type: application/json" -H "X-Api-Key: <tenant-key>" \
  -d '{"left":{"dataset":"exam_marks","column":"student_id"},"right":{"dataset":"students","column":"student_id"}}'
```

## Testing

Automated suite (uses `TEST_DATABASE_URL` / `DATABASE_URL` for DB tests):

```bash
pytest -q --ignore=tests/public
# or
make test
```

`make test` runs the automated pytest suite and **excludes** `tests/public`.

Public contract tests (assignment-provided, unchanged) are run separately. They require:
- the API service running (`make run`) and reachable at `BASE_URL` (default `http://localhost:8000`),
- `DATABASE_URL` pointing to the same PostgreSQL database the running service uses,
- tenant API keys from `seed/tenants.json`,
- the correct seeded state for the selected term.

Run them as a two-cycle process on isolated DBs (term 2 seed is destructive to term 1 contract assumptions):
1. Fresh DB: `make migrate && make seed` (term 1), start service against that DB, then run `pytest -q tests/public -m "not term2"`.
2. Fresh DB: `make migrate && make seed` then `python -m seed.load_seed --term 2`, start service against that DB, then run `pytest -q tests/public -m "not term1"`.

Do not run public tests against an incorrectly configured/unseeded DB and interpret failures as product defects.

Performance build test is opt-in:

```bash
ZENALYST_RUN_PERFORMANCE=1 DATABASE_URL=<seeded-db> pytest -q tests/test_performance_phase6.py
```

## Known limitations

- Bonus activation/rollback endpoints are not implemented yet.
- Python 3.11+ compatibility was not re-verified on a Python 3.11 runtime in this workspace (local venv used Python 3.14.2). Dependencies are standard and code is 3.11-compatible by style, but this should be verified on 3.11+.
- Suggestion evaluation and build transformation load raw rows into Python memory; acceptable for assignment scale but would need streaming/chunking for much larger datasets.
- Join analysis uses set-based SQL but can be sensitive to planner/stats on fresh builds; a transaction-local planner guard is used to avoid a catastrophic nested-loop plan observed during Stage 2 investigation (see ADR).
- Background build worker is in-process (`ThreadPoolExecutor`); a crashed worker can leave a job `running` (no automatic stale-job reaper). Active-job uniqueness prevents duplicate active builds.

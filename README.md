# SchoolSync (Zenalyst Take-Home)

SchoolSync is a backend service for ingesting messy school CSV exports, proposing/reviewing schema mappings, building versioned clean tables, and validating candidate joins. It is implemented as a small FastAPI + PostgreSQL 16 service.

## What is implemented

- Tenant-scoped API (`X-Api-Key` header) with RFC 9457 problem responses.
- Schema suggestion evaluation and approval flow (`/suggestions`, `/approve`).
- Immutable dataset schema versions and version listing/detail endpoints.
- Asynchronous clean-table builds with job status, typed clean rows, rejected values, and rebuild replacement (no duplicate publication).
- Join validation over published clean builds (`/joins/check`) using dataset column meanings.
- Structured JSON request logging (`request_id`, `tenant_id`, method/path/status/duration).
- SQL migrations in `app/db/migrations/` (applied via `python -m app.db.migrate` / `make migrate`).
- Bonus activation/rollback endpoints: `POST /v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/activate` and `.../rollback` (see "Bonus: activation / rollback" below).

## Architecture (high level)

- `app/api/`: FastAPI routes, auth/deps, error mapping, middleware.
- `app/domain/`: pure/transactional business logic (suggestion checks, schema diff, build transform/publish, join analysis).
- `app/db/`: DB connection + migration runner.
- `tests/unit`, `tests/db`, `tests/test_api_phase*.py`: automated tests. `tests/public` is assignment-provided contract tests (unchanged).

Key design choices:
- **Tenant isolation**: tenant is resolved from API key middleware and all DB reads/writes are filtered by `tenant_id`.
- **Parameterized SQL only**: no dynamic SQL identifiers/values from request payloads; join keys are looked up as JSON data values (`values_json ->> key`) not SQL identifiers.
- **Build publication safety**: rows/rejections are staged by `job_id`; a completed build is published by swapping `build_publications` in one DB transaction. Readers resolve the published job id, so in-progress builds do not expose partial rows.
- **Activation safety (bonus)**: activation builds the candidate version in a background worker while the request waits, validates it against the current active version, then switches the active-version pointer atomically. Readers stay on the old active version until the switch commits. Rollback restores the previously active completed version from activation history (stack) without rebuilding or deleting historical build artifacts.
- **Join semantics**: empty keys (`NULL`/JSON null/empty string) never match and are excluded from denominators/uniqueness; match rate is left non-empty matched / left non-empty; unsafe when double-counts or match rate < 0.95.

## Requirements

- Python 3.11+ (project developed/tested in this workspace with Python 3.14.2; Python 3.11+ was not verified locally).
- PostgreSQL 16 running locally.
- Dependencies from `requirements.txt` (FastAPI/uvicorn/psycopg/pytest/python-dotenv).
- GNU Make is optional; it was unavailable on the development Windows machine, so the equivalent underlying commands below were verified instead.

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
python -m app.db.migrate
python -m seed.load_seed
python -m uvicorn app.main:app --reload
```

Once running, open `http://localhost:8000/` — it redirects to the Swagger UI at `/docs`. Use the **Authorize** button with a key from `seed/tenants.json` for tenant-scoped calls. The machine-readable schema is served at `/openapi.json`, and `/health` is the unauthenticated readiness check. The authoritative contract file remains `openapi.yaml`; the generated docs are a convenience for exploration and do not add API paths.

If GNU Make is installed, `make migrate`, `make seed`, `make run`, and `make test` are equivalent thin wrappers for the commands in this README.

## Setup / run (POSIX)

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env  # then edit DATABASE_URL/TEST_DATABASE_URL
python -m app.db.migrate
python -m seed.load_seed
python -m uvicorn app.main:app --reload
```

`make migrate` runs `python -m app.db.migrate`, `make seed` runs `python -m seed.load_seed`, `make run` starts uvicorn, and `make test` runs exactly `pytest -q --ignore=tests/public` (the automated suite only; public contract tests are excluded).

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

# activate / rollback (bonus)
curl -X POST http://127.0.0.1:8000/v1/tenants/green_valley/datasets/students/versions/2/activate \
  -H "X-Api-Key: <tenant-key>"
curl -X POST http://127.0.0.1:8000/v1/tenants/green_valley/datasets/students/versions/2/rollback \
  -H "X-Api-Key: <tenant-key>"
```

## Bonus: activation / rollback

Implemented endpoints (OpenAPI contract unchanged):

- `POST /v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/activate`
- `POST /v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/rollback`

Behavior:
- Activation builds the target version if needed in a background worker thread while the HTTP request waits; it does not do the full rebuild in the request path and does not modify the active pointer during the build.
- If the version is already active, activation returns `200` as a no-op.
- Before switching, activation validates the candidate against the current active version in a locked transaction:
  - row identity is `(source_file, source_row)`;
  - every row loaded by the active version must also be loaded by the candidate (missing or rejected => `409`);
  - for numeric columns (`integer`/`decimal`) present in both schemas by the same meaning, totals are compared per declared ID group (`part_of_id`) using PostgreSQL `NUMERIC` sums and non-null counts (nulls excluded from sums, but null-vs-zero/non-null-count changes are refused).
- On success, the active-version pointer is switched atomically; readers continue to see the old active version until the switch commits.
- Default reads (`GET /rows` without `version`, and join sides without `version`) use the active version when present; before first activation they use the latest published version. Explicit-version reads are unchanged.
- Rollback is allowed only for the currently active version and only when a previously active completed version exists in activation history; it restores that previous version and consumes one history entry (stack behavior). It does not rebuild and does not delete historical build rows/jobs/publications.
- Errors use existing problem types/statuses (`404` missing dataset/version, `409` not built/build in progress/build failed/validation conflict/rollback conflict). No new endpoints and no `202` activation response.

## Testing

Automated suite (uses `TEST_DATABASE_URL` / `DATABASE_URL` for DB tests):

```bash
pytest -q --ignore=tests/public
# or
make test
```

`make test` runs exactly `pytest -q --ignore=tests/public`. It does **not** run all tests under `tests/`; the assignment-provided `tests/public` contract suite is intentionally excluded.

Public contract tests (assignment-provided, unchanged) are run separately. They require:
- the API service running (`python -m uvicorn app.main:app` / `make run`) and reachable at `BASE_URL` (default `http://localhost:8000`),
- `DATABASE_URL` pointing to the same PostgreSQL database the running service uses,
- tenant API keys from `seed/tenants.json`,
- the correct seeded state for the selected term.

Use the verified two-cycle workflow on one isolated DB per cycle:

1. Create an isolated database; apply migrations (`python -m app.db.migrate`); load term 1 seed data (`python -m seed.load_seed`).
2. Start the API against that database.
3. Run term 1 public tests: `pytest -q tests/public -m "not term2"`.
4. Load term 2 data into the **same** database (`python -m seed.load_seed --term 2`), preserving the schema versions and build state created by the term 1 workflow.
5. Run term 2 public tests against that same running service/database: `pytest -q tests/public -m "not term1"`.

A fresh term-2-only database is **not** equivalent: the term 2 tests depend on version/build state established by the term 1 workflow (for example, an existing term 1 version is required for `type_widened`, and Sunrise students version state is required for the removal/review case).

Do not run public tests against an incorrectly configured/unseeded DB and interpret failures as product defects.

Performance build test is opt-in:

```bash
ZENALYST_RUN_PERFORMANCE=1 DATABASE_URL=<seeded-db> pytest -q tests/test_performance_phase6.py
```

## Performance evidence

Verified Green Valley attendance build on an isolated seeded PostgreSQL database (term 1 seed, schema version approved, direct build path measured in this workspace):

- 250,000 rows received
- 249,875 rows loaded
- 125 rows rejected
- 25.0 seconds
- Under-60-second target achieved
- Peak working set approximately 357.3 MB (Windows process working-set measurement from `GetProcessMemoryInfo`, not a Python heap profile)

An independent QA performance benchmark on a fresh isolated DB also passed: `1 passed in 36.60s` (measured call `36.28s`, <60s target).

## Verification evidence

### Automated (recorded)

Recorded automated runs (isolated real PostgreSQL 16 databases; see `submissions/PR_DESCRIPTION_DRAFT.md` for commands/counts):

- Unit tests: 129 passed.
- DB integration tests: 68 passed.
- API integration tests: 49 passed (phase-4/5/6/7/8 + hardening), plus 1 Starlette TestClient deprecation warning.
- OpenAPI/Swagger auth regression: 6 passed.
- Full non-public suite: `pytest -q --ignore=tests/public` => 252 passed, 1 skipped, 1 warning in 61.90s.
- Performance benchmark: Green Valley attendance build 1 passed in 36.60s (measured call 36.28s, <60s target).
- Public contract workflow (fresh isolated DB, real service, same DB before/after term 2 load): term 1 `20 passed, 2 deselected in 65.04s`; after term-2 seed load, term 2 `10 passed, 12 deselected in 3.75s`.

### Read-only source/database inspection (recorded)

- Green Valley `students` source columns inspected read-only against the development DB (`jsonb_object_keys` grouped query): 6 columns (`Admission_Date`, `Class`, `Date_of_Birth`, `Name`, `Roll_No`, `Section`), 2,001 rows, no leading/trailing whitespace in column names. No row values/personal data exposed.
- Green Valley `attendance` source inspected read-only: single source file `gv_attendance_term1.csv`, 250,000 rows; `Roll_No`/`Date`/`Status` had 0 missing/null/empty/whitespace-only values; 125 `Date` values invalid for `DD/MM/YYYY` (all `YYYY-MM-DD`-shaped format mismatches); 0 duplicate `(Roll_No, Date)` composite keys; no other v1 schema violations found. Expected rejection breakdown from source+rules: 125 rejected rows / 249,875 loaded (not a separate build execution).

### Manual Swagger verification (recorded)

Manually verified through Swagger UI against the running local service:

- Missing API key: 401.
- Invalid API key: 401.
- Cross-tenant access: 404.
- Schema suggestion and validation.
- Schema approval with optional `Admission_Date` override.
- Existing schema version reused correctly.
- Green Valley students build: 2,001 loaded, zero rejected.
- Full pagination across 2,001 records.
- Repeated build preserved the same 2,001 records.
- Attendance build: 250,000 received, 249,875 loaded, 125 rejected.
- Rejected records correctly preserve source file, source row, column, original value, and `cannot_convert` reason.
- Three consecutive rejected-record pages inspected successfully.

### Attempted manual checks / not manually re-verified

- **Join (Swagger):** automated join coverage was previously reported as passing (`tests/unit/test_join_analysis.py`, `tests/db/test_joins.py`, `tests/test_api_phase7_joins.py`, and public safe/unsafe join cases). Existing automated tests cover safe/unsafe joins, cardinality, match rate, double-counting, validation, and tenant isolation. A live Swagger join request was attempted but returned `409 not_built` because a required completed build was unavailable in that service state; the live Swagger happy path was **not** passed and is recorded as blocked by its build prerequisite.
- **Activation/rollback:** previously reported automated verification exists (DB/API activation suites and full non-public suite). Additional manual activation/rollback testing was **not** performed during this QA session; no fresh manual verification is claimed.

## Known limitations

- Python 3.11+ compatibility was not re-verified on a Python 3.11 runtime in this workspace (local venv used Python 3.14.2). Dependencies are standard and code is 3.11-compatible by style, but this should be verified on 3.11+.
- Suggestion evaluation and build transformation load raw rows into Python memory; acceptable for assignment scale but would need streaming/chunking for much larger datasets.
- Join analysis uses set-based SQL but can be sensitive to planner/stats on fresh builds; a transaction-local planner guard is used to avoid a catastrophic nested-loop plan observed during Stage 2 investigation (see `submissions/ADR-stage2-core.md`).
- Background build/activation worker is in-process (`ThreadPoolExecutor`); a crashed worker can leave a job `running` (no automatic stale-job reaper). Active-job uniqueness prevents duplicate active builds, and activation can wait up to 180s for an in-progress build before returning `409`.
- Activation numeric validation requires declared ID columns (`part_of_id`) in the active schema when numeric meanings are compared; if no ID columns exist, activation is refused with `409` rather than guessing row grouping.
- FastAPI returns its standard 422 validation problem for malformed path/query parameters. The static OpenAPI responses for activate/rollback omit 422 because `version` is typed as an integer; non-integer values are framework validation errors, not business conflicts.

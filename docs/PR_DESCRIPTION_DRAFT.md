# PR Draft (do not create PR automatically)

## Summary
Implements SchoolSync backend on `feat/schoolsync-implementation`: tenant-authenticated schema suggestion/approval flow, versioned schema registry, async clean-table builds with publish-safe reads, join validation over published clean rows, and bonus activation/rollback with atomic active-version switching.

## What changed
- Schema suggestion evaluation + approval with contract-order checks and transactional version reuse/save.
- Async build jobs (`queued/running/succeeded/failed`), staged clean rows/rejected values, and atomic publication pointer swap.
- Paginated rows/rejected readers over published builds.
- Join validation endpoint with set-based SQL and strict empty-key/match/double-count semantics.
- Bonus activation/rollback (`/activate`, `/rollback`, 200/404/409 only): background-worker candidate build while request waits, row-identity + per-ID-group numeric validation, atomic active-pointer switch, stack-based rollback to previous completed publication, consistent default-version reads.
- RFC9457 errors, structured JSON request logs, tenant isolation.
- Swagger UI is served at `/docs`, the generated schema at `/openapi.json`, and `/` redirects to `/docs`; the generated schema declares an `ApiKey` header scheme (`X-Api-Key`) on all tenant-scoped operations so Swagger shows an Authorize button. `/health` remains public and the redirect is excluded from the generated API schema, so `openapi.yaml` remains authoritative and unchanged.
- Additive migration `004_activation_state.sql` (activation state/history tables); migrations `001-003` unchanged.

## Verification (actual, isolated real PostgreSQL 16 DBs)
- Unit tests (`pytest -q tests/unit/...`): 129 passed in under 1s total.
- Database integration tests (`pytest -q tests/db/...`): 68 passed (`test_config` 3, `test_connection` 5, `test_migrations` 5, `test_schema_suggestions` 8, `test_builds` 13, `test_joins` 8, `test_activation` 26).
- API integration tests (`pytest -q tests/test_api_phase*.py tests/test_api_stage2_hardening.py`): 49 passed (phase-4 15, phase-5 9, phase-6 7, phase-7 5, phase-8 5, hardening 8), with 1 warning from Starlette's TestClient dependency.
- OpenAPI/Swagger auth regression (`pytest -q tests/test_api_openapi_auth.py`): `6 passed, 1 warning in 0.56s`; served `/openapi.json` inspected live with 12/12 tenant operations secured and `/health` unsecured.
- Full non-public suite: `TEST_DATABASE_URL=postgresql://.../schoolsync_qa_core_7c3f91 .venv/Scripts/python -m pytest -q --ignore=tests/public` => `252 passed, 1 skipped, 1 warning in 61.90s (0:01:01)`.
- Targeted stale-active-publication regression: `pytest -q tests/db/test_activation.py -k rebuild_of_active_version_uses_current_publication` => `1 passed, 25 deselected in 1.27s`.
- Independent HTTP probe across 9 endpoint groups × missing/unknown/cross-tenant keys plus docs/health routes => `31 checks, 0 failures`; 0 seeded API keys and 0 unknown probe keys found in request logs.
- Clean install: applied `001`–`004`, second `app.db.migrate` reported `No pending migrations.`, then seeded term 1 with expected raw counts (GV attendance 250,000, GV exam_marks 20,000, GV students 2,001, GV classes 40; SR attendance 90,000, SR exam_marks 8,640, SR students 720, SR classes 14).
- Performance (fresh isolated DB `schoolsync_qa_perf_7c3f91`, migrations+term1 seed+approved GV attendance v1): `ZENALYST_RUN_PERFORMANCE=1 DATABASE_URL=... .venv/Scripts/python -m pytest -q tests/test_performance_phase6.py -s --durations=1` => `1 passed in 36.60s`; measured test call `36.28s` (<60s full-credit target).
- Public workflow (fresh isolated DB `schoolsync_qa_public_final_7c3f91`, real service on `127.0.0.1:8793`, same DB before/after term2 load):
  - term1: `BASE_URL=http://127.0.0.1:8793 DATABASE_URL=... pytest -q tests/public -m "not term2"` => `20 passed, 2 deselected in 65.04s (0:01:05)`.
  - loaded term2 into the same DB: `python -m seed.load_seed --term 2`.
  - term2: `BASE_URL=http://127.0.0.1:8793 DATABASE_URL=... pytest -q tests/public -m "not term1"` => `10 passed, 12 deselected in 3.75s`.

## Limitations / follow-ups
- In-process background worker has no stale-running-job reaper after hard crash.
- Suggestion/build pipelines load rows into Python memory (acceptable for assignment scale).
- Python 3.11 runtime not re-verified in this workspace (venv used Python 3.14.2); Windows GNU Make not installed (`make` unavailable), equivalent Python commands verified.
- FastAPI returns its standard 422 validation problem for non-integer path segments (including activation/rollback `version`), although the static OpenAPI responses for those two routes omit 422 because `version` is typed as integer.
- Activation numeric validation requires declared ID columns when numeric meanings are compared; otherwise activation is refused with `409`.

## Notes
- `openapi.yaml`, `tests/public/**`, and `seed/**` unchanged.
- Migrations `001-003` unchanged; only additive `004_activation_state.sql` added.
- No secrets/.env/private docs committed. No PR created.

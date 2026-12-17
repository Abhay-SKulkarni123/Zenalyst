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
- Additive migration `004_activation_state.sql` (activation state/history tables); migrations `001-003` unchanged.

## Verification (actual, isolated real PostgreSQL DBs)
- Focused activation/join/API regression: `TEST_DATABASE_URL=postgresql://.../schoolsync_p2pub_724198 .venv/Scripts/python -m pytest -q tests/db/test_activation.py tests/db/test_joins.py tests/db/test_migrations.py tests/test_api_phase8_activation.py tests/test_api_phase7_joins.py` => `49 passed, 1 warning in 49.53s`.
- Full non-public suite: `TEST_DATABASE_URL=postgresql://.../schoolsync_p2pub_724198 .venv/Scripts/python -m pytest -q --ignore=tests/public` => `244 passed, 1 skipped, 1 warning in 76.12s (0:01:16)`.
- Performance (fresh isolated DB `schoolsync_p2fin_perf_7a91`, migrations+term1 seed+approved GV attendance v1): `ZENALYST_RUN_PERFORMANCE=1 DATABASE_URL=... .venv/Scripts/python -m pytest -q tests/test_performance_phase6.py -s` => `1 passed in 51.11s` (<60s full-credit target).
- Public workflow (fresh isolated DB `schoolsync_p2fin_pub_7a91`, real service on `127.0.0.1:8766`, same DB before/after term2 load):
  - term1: `BASE_URL=http://127.0.0.1:8766 DATABASE_URL=... pytest -q tests/public -m "not term2"` => `20 passed, 2 deselected in 64.51s (0:01:04)`.
  - loaded term2 into same DB: `python -m seed.load_seed --term 2`.
  - term2: `BASE_URL=http://127.0.0.1:8766 DATABASE_URL=... pytest -q tests/public -m "not term1"` => `10 passed, 12 deselected in 6.76s`.

## Limitations / follow-ups
- In-process background worker has no stale-running-job reaper after hard crash.
- Suggestion/build pipelines load rows into Python memory (acceptable for assignment scale).
- Python 3.11 runtime not re-verified in this workspace (venv used Python 3.14.2); Windows GNU Make not installed (`make` unavailable), equivalent Python commands verified.
- Activation numeric validation requires declared ID columns when numeric meanings are compared; otherwise activation is refused with `409`.

## Notes
- `openapi.yaml`, `tests/public/**`, and `seed/**` unchanged.
- Migrations `001-003` unchanged; only additive `004_activation_state.sql` added.
- No secrets/.env/private docs committed. No PR created.

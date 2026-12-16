# PR Draft (do not create PR automatically)

## Summary
Implements core SchoolSync backend on `feat/schoolsync-implementation`: tenant-authenticated schema suggestion/approval flow, versioned schema registry, async clean-table builds with publish-safe reads, and join validation over published clean rows.

## What changed
- Schema suggestion evaluation + approval with contract-order checks and transactional version reuse/save.
- Async build jobs (`queued/running/succeeded/failed`), staged clean rows/rejected values, and atomic publication pointer swap.
- Paginated rows/rejected readers over published builds.
- Join validation endpoint with set-based SQL and strict empty-key/match/double-count semantics.
- RFC9457 errors, structured JSON request logs, tenant isolation.
- Stage 2 hardening: regression tests for auth/tenant isolation/hostile inputs/invalid payloads/approval conflicts/read-during-build visibility; evidence-backed join performance fix.

## Verification (actual)
- `pytest tests/unit -q` => 129 passed.
- `pytest tests/db -q` => 42 passed (includes read-during-build visibility regression).
- `pytest tests/test_api_stage4.py tests/test_api_phase5_suggestions.py tests/test_api_phase6_builds.py tests/test_api_phase7_joins.py tests/test_api_stage2_hardening.py -q` => 42 passed, 1 warning.
- `pytest -q` (full automated suite) => 213 passed, 1 skipped, 1 warning (skipped: opt-in perf test).

## Performance
- Join (seeded local DB, EXPLAIN-confirmed): Sunrise 13.6s -> 0.10s; Green Valley 130.1s -> 0.16s; results unchanged (safe/unsafe decisions same).
- 250k attendance build: prior measured ~37.1s direct / ~42.9s setup+build (Phase 6). Not rerun in this Stage 2 pass; opt-in perf test remains available.

## Limitations / follow-ups
- Bonus activate/rollback not implemented (deferred pending core approval).
- In-process background worker has no stale-running-job reaper after hard crash.
- Suggestion/build pipelines load rows into Python memory (acceptable for assignment scale).
- Python 3.11 runtime not re-verified in this workspace (venv was Python 3.14.2).

## Notes
- `openapi.yaml`, `tests/public/**`, and `seed/**` unchanged.
- No secrets/.env/private docs committed.

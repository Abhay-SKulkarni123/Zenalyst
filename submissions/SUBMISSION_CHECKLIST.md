# Submission Checklist (draft)

Use this checklist before final manual submission. Do not claim items without evidence.

## Protected / integrity
- [x] `openapi.yaml` unchanged.
- [x] `tests/public/**` unchanged.
- [x] `seed/**` unchanged.
- [x] Existing migrations `001`–`003` unchanged; only additive `004_activation_state.sql` added.
- [x] No secrets/API keys/credentials committed.
- [x] `PROJECT_STORY_PRIVATE.md` and `PHASE_REPORTS_PRIVATE/` remain private and gitignored (not tracked).

## Automated evidence (recorded)
- [x] Unit tests: 129 passed.
- [x] DB integration tests: 68 passed.
- [x] API integration tests: 49 passed (phase-4/5/6/7/8 + hardening), 1 warning.
- [x] OpenAPI/Swagger auth regression: 6 passed.
- [x] Full non-public suite: `pytest -q --ignore=tests/public` => 252 passed, 1 skipped, 1 warning (61.90s).
- [x] Performance: Green Valley attendance build 1 passed in 36.60s (36.28s call), <60s target.
- [x] Public workflow (same isolated DB, real service): term1 20 passed / 2 deselected; term2 10 passed / 12 deselected after term-2 load.

## Manual Swagger QA (recorded)
- [x] Missing API key -> 401.
- [x] Invalid API key -> 401.
- [x] Cross-tenant access -> 404.
- [x] Schema suggestion and validation.
- [x] Schema approval with optional `Admission_Date` override.
- [x] Existing schema version reused correctly.
- [x] Green Valley students build: 2,001 loaded, 0 rejected.
- [x] Full pagination across 2,001 records.
- [x] Repeated build preserved the same 2,001 records.
- [x] Attendance build: 250,000 received, 249,875 loaded, 125 rejected.
- [x] Rejected records preserve source file, source row, column, original value, `cannot_convert` reason.
- [x] Three consecutive rejected-record pages inspected.

## Attempted / not manually re-verified
- [ ] Join live Swagger happy path — **blocked by prerequisite** (`409 not_built`; required completed build unavailable in that service state). Automated join coverage passed previously (safe/unsafe, cardinality, match rate, double-counting, validation, tenant isolation); do not claim live Swagger happy path passed.
- [ ] Fresh manual activation/rollback — **not performed** this QA session. Automated activation/rollback verification exists; do not claim fresh manual verification.

## Known limitations to state honestly
- Python 3.11 runtime not re-verified locally (workspace used Python 3.14.2).
- GNU Make unavailable on Windows; equivalent Python commands verified.
- In-process worker; no stale-running-job reaper; activation can wait up to 180s on stuck build.
- Suggestion/build pipelines load rows into memory (assignment scale).
- Activation numeric validation requires declared ID columns for numeric comparisons (else 409).
- Framework-generated FastAPI 422 validation responses may apply where relevant for malformed typed path/query parameters (e.g., non-integer activation version), even though the static OpenAPI lists 200/404/409 for those two routes.

## Final packaging
- [x] Branch pushed to `origin/feat/schoolsync-implementation`.
- [x] PR created: [#1](https://github.com/Abhay-SKulkarni123/Zenalyst/pull/1).

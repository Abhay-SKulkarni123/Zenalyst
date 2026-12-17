# ADR: SchoolSync Core Architecture (Stage 2)

## Context
SchoolSync ingests raw school CSV rows into PostgreSQL, evaluates schema suggestions against real data, saves immutable schema versions, builds versioned clean tables asynchronously, and validates candidate joins. The API contract (`openapi.yaml`) is fixed.

## Decisions

### 1. FastAPI + thin routes + domain services
- Routes handle HTTP/auth/shape concerns only.
- Domain services (`app/domain/*`) contain validation, schema rules, build orchestration, and join logic.
- DB access uses `psycopg` with explicit SQL. No ORM.

**Why:** keeps contract behavior visible and testable; avoids ORM hiding query/transaction details important for performance and correctness.

### 2. PostgreSQL 16 as source of truth
- Raw rows stored in `raw_records` (JSONB).
- Immutable schema versions in `dataset_schema_versions` + `dataset_schema_columns`.
- Build artifacts in `build_clean_rows` / `build_rejected_values`, published via `build_publications`.
- Jobs tracked in `build_jobs`.

**Why:** satisfies assignment constraints; enables transactional publication and tenant-scoped queries.

### 3. Tenant isolation
- API key resolved by middleware from configured tenant key map.
- Request tenant is bound to request state and enforced against path tenant.
- Every data query includes `tenant_id` filters (including suggestion/version/job/build/join reads).
- No tenant-owned resource is returned across tenants (404/no leak behavior).

### 4. Transactions and concurrency
- Suggestion save/approval uses transactions, row lock (`FOR UPDATE`) and dataset advisory xact lock to prevent duplicate version races.
- Build creation uses advisory lock + active-job uniqueness (partial unique index) for idempotent active builds.
- Build processing stages rows/rejections by `job_id`, then publishes by upserting `build_publications` in one transaction; readers query by published `job_id`, so in-progress builds are invisible.
- Activation/rollback (bonus) uses a per-tenant+dataset transaction-scoped advisory lock and `SELECT ... FOR UPDATE` on activation state/history rows. Candidate build runs in a worker-owned DB connection (no active-pointer mutation). Validation + pointer switch run in one transaction: re-resolve active publication with `FOR SHARE`, reject missing/rejected previously-loaded rows by `(source_file, source_row)`, compare numeric `NUMERIC` sums and non-null counts per declared ID group (`part_of_id`), then upsert active state/history. Rollback restores the previous history entry's publication and consumes one history row.

### 5. Build processing
- In-process `ThreadPoolExecutor` runs builds after job row commit.
- Transformation is pure (`build_transform.py`): trims/casts/normalizes per schema contract, captures rejections with reasons.
- Rebuild republishes same version to a new completed job (old staged rows remain historical; publication pointer moves).

**Tradeoff:** simple and local; a hard worker crash can leave `running` jobs (active uniqueness blocks rebuild until resolved). Production alternative: durable queue/worker with heartbeats and stale-job reclaim.

### 6. Joins
- Join checks read published clean rows only.
- Default row reads and default join sides resolve the active version when an activation pointer exists (otherwise latest published). Resolution/publication lookup/read happens in one consistent DB snapshot; if an activation pointer exists but its publication is missing, reads fail with `409 not_built` (no silent fallback).
- Keys are extracted with parameterized JSONB access (`values_json ->> %s`), never dynamic SQL identifiers.
- Empty/null/whitespace keys never match.
- Stats are computed set-based in SQL (`count`, `count distinct`, grouped right counts, left join match aggregation).
- Stage 2 perf investigation found PostgreSQL chose a catastrophic nested-loop plan for GV-size JSONB-key joins on fresh stats; fix uses a transaction-local `SET LOCAL enable_nestloop = off` in the join stats query only, after EXPLAIN evidence showed hash join is correct/fast.

**Alternatives considered:** expression index on JSON key (not safe because key is dynamic per request), materialized normalized key column (requires migration + backfill + broader changes), precomputing per-column stats (more schema/storage complexity). Chosen fix is minimal, evidence-backed, and preserves semantics.

### 7. Errors/logging
- RFC 9457 `application/problem+json` for API errors.
- Structured JSON logs per request include request_id, tenant_id, method, path, status, duration.

## Verification (Stage 2)
- Added regression tests for tenant mismatch/extra fields/already-approved approval/cross-tenant resource access/hostile names/invalid join payloads/read-during-build visibility.
- Join perf (seeded local DB): Sunrise ~13.6s before -> ~0.10s after; Green Valley ~130.1s before -> ~0.16s after (same correct decisions).
- Attendance 250k build remains within target in prior measured run (~37s direct); Stage 2 focused on no-regression and evidence collection (see phase report).

## Post-Stage 2 QA evidence (recorded)
- Automated QA (isolated PostgreSQL 16 DBs): 129 unit + 68 DB integration + 49 API integration + 6 OpenAPI/Swagger auth regression passed; full non-public suite `252 passed, 1 skipped, 1 warning in 61.90s`. Performance benchmark `36.28s` (<60s). Public workflow: term1 `20 passed, 2 deselected`, term2 `10 passed, 12 deselected` on same DB after term-2 load.
- Manual Swagger QA (recorded): missing/invalid API key `401`, cross-tenant `404`; suggestion+validation; approval with optional `Admission_Date` override; existing schema version reused; GV students build `2,001` loaded/0 rejected with full pagination and repeat-build consistency; attendance build `250,000` received/`249,875` loaded/`125` rejected with rejected-record fields/reason confirmed and three consecutive rejected pages inspected.
- Manual join (Swagger): attempted but blocked by prerequisite `409 not_built` (required completed build unavailable in that service state). Automated join coverage passed previously and covers safe/unsafe, cardinality, match rate, double-counting, validation, tenant isolation; live Swagger happy path not claimed.
- Manual activation/rollback: not performed during this QA session; no fresh manual verification claimed (automated verification exists).

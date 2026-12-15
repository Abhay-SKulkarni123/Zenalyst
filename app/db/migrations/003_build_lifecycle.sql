-- Build lifecycle for clean tables and rejected values (Phase 6).
-- Depends on 001_foundational_schema.sql and 002_schema_suggestions.sql.
--
-- Build artifacts are staged under a job id. A publication row is the only
-- pointer readers use, so a rebuild becomes visible atomically after success.

CREATE TABLE IF NOT EXISTS build_jobs (
    job_id           TEXT PRIMARY KEY,
    tenant_id        TEXT        NOT NULL,
    dataset          TEXT        NOT NULL,
    schema_version_id BIGINT     NOT NULL REFERENCES dataset_schema_versions(id) ON DELETE RESTRICT,
    version          INTEGER     NOT NULL,
    status           TEXT        NOT NULL,
    rows_received    INTEGER     NULL,
    rows_loaded      INTEGER     NULL,
    rows_rejected    INTEGER     NULL,
    error            TEXT        NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at       TIMESTAMPTZ NULL,
    completed_at     TIMESTAMPTZ NULL,
    CONSTRAINT build_jobs_status_ck
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    CONSTRAINT build_jobs_version_positive_ck
        CHECK (version > 0),
    CONSTRAINT build_jobs_counts_ck CHECK (
        (status = 'succeeded'
         AND rows_received IS NOT NULL
         AND rows_loaded IS NOT NULL
         AND rows_rejected IS NOT NULL
         AND rows_received = rows_loaded + rows_rejected)
        OR
        (status <> 'succeeded'
         AND rows_received IS NULL
         AND rows_loaded IS NULL
         AND rows_rejected IS NULL)
    ),
    CONSTRAINT build_jobs_error_ck CHECK (
        (status = 'failed' AND error IS NOT NULL)
        OR (status <> 'failed' AND error IS NULL)
    )
);

-- At most one queued/running build per logical target; completed jobs may be
-- retried with a new job id.
CREATE UNIQUE INDEX IF NOT EXISTS build_jobs_one_active_uk
    ON build_jobs (tenant_id, dataset, version)
    WHERE status IN ('queued', 'running');

CREATE INDEX IF NOT EXISTS build_jobs_tenant_job_idx
    ON build_jobs (tenant_id, job_id);

CREATE INDEX IF NOT EXISTS build_jobs_tenant_dataset_idx
    ON build_jobs (tenant_id, dataset, created_at DESC);

CREATE TABLE IF NOT EXISTS build_publications (
    tenant_id        TEXT        NOT NULL,
    dataset          TEXT        NOT NULL,
    version          INTEGER     NOT NULL,
    schema_version_id BIGINT     NOT NULL REFERENCES dataset_schema_versions(id) ON DELETE RESTRICT,
    job_id           TEXT        NOT NULL REFERENCES build_jobs(job_id) ON DELETE RESTRICT,
    published_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dataset, version),
    CONSTRAINT build_publications_version_positive_ck CHECK (version > 0)
);

CREATE TABLE IF NOT EXISTS build_clean_rows (
    id               BIGSERIAL PRIMARY KEY,
    job_id           TEXT        NOT NULL REFERENCES build_jobs(job_id) ON DELETE CASCADE,
    tenant_id        TEXT        NOT NULL,
    dataset          TEXT        NOT NULL,
    schema_version_id BIGINT     NOT NULL REFERENCES dataset_schema_versions(id) ON DELETE RESTRICT,
    source_file      TEXT        NOT NULL,
    source_row       INTEGER     NOT NULL,
    values_json      JSONB       NOT NULL,
    CONSTRAINT build_clean_rows_job_source_uk
        UNIQUE (job_id, source_file, source_row)
);

CREATE INDEX IF NOT EXISTS build_clean_rows_job_id_idx
    ON build_clean_rows (job_id, id);

CREATE INDEX IF NOT EXISTS build_clean_rows_tenant_dataset_idx
    ON build_clean_rows (tenant_id, dataset, schema_version_id);

CREATE TABLE IF NOT EXISTS build_rejected_values (
    id               BIGSERIAL PRIMARY KEY,
    job_id           TEXT        NOT NULL REFERENCES build_jobs(job_id) ON DELETE CASCADE,
    tenant_id        TEXT        NOT NULL,
    dataset          TEXT        NOT NULL,
    schema_version_id BIGINT     NOT NULL REFERENCES dataset_schema_versions(id) ON DELETE RESTRICT,
    source_file      TEXT        NOT NULL,
    source_row       INTEGER     NOT NULL,
    column_name      TEXT        NULL,
    value            TEXT        NULL,
    reason           TEXT        NOT NULL,
    CONSTRAINT build_rejected_values_reason_ck
        CHECK (reason IN ('cannot_convert', 'empty_not_allowed', 'duplicate_id'))
);

CREATE INDEX IF NOT EXISTS build_rejected_values_job_id_idx
    ON build_rejected_values (job_id, id);

CREATE INDEX IF NOT EXISTS build_rejected_values_order_idx
    ON build_rejected_values (tenant_id, dataset, schema_version_id, source_file, source_row, column_name, id);

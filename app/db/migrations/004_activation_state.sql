-- Bonus activation / rollback state (Phase 4 bonus).
-- Depends on 001_foundational_schema.sql and 003_build_lifecycle.sql.
--
-- dataset_activation_state stores the current active version per tenant+dataset.
-- dataset_activation_history stores previously-active versions as a stack so
-- rollback can restore the version active before the current one.

CREATE TABLE IF NOT EXISTS dataset_activation_state (
    tenant_id        TEXT        NOT NULL,
    dataset          TEXT        NOT NULL,
    active_version   INTEGER     NOT NULL,
    active_job_id    TEXT        NOT NULL REFERENCES build_jobs(job_id) ON DELETE RESTRICT,
    schema_version_id BIGINT     NOT NULL REFERENCES dataset_schema_versions(id) ON DELETE RESTRICT,
    activated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dataset),
    CONSTRAINT dataset_activation_state_version_positive_ck CHECK (active_version > 0)
);

CREATE INDEX IF NOT EXISTS dataset_activation_state_tenant_dataset_idx
    ON dataset_activation_state (tenant_id, dataset);

CREATE TABLE IF NOT EXISTS dataset_activation_history (
    id               BIGSERIAL PRIMARY KEY,
    tenant_id        TEXT        NOT NULL,
    dataset          TEXT        NOT NULL,
    version          INTEGER     NOT NULL,
    job_id           TEXT        NOT NULL REFERENCES build_jobs(job_id) ON DELETE RESTRICT,
    schema_version_id BIGINT     NOT NULL REFERENCES dataset_schema_versions(id) ON DELETE RESTRICT,
    activated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    deactivated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT dataset_activation_history_version_positive_ck CHECK (version > 0)
);

CREATE INDEX IF NOT EXISTS dataset_activation_history_lookup_idx
    ON dataset_activation_history (tenant_id, dataset, id DESC);

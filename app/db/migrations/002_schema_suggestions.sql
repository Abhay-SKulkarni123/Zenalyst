-- Schema suggestions and validation check results (Phase 5).
-- Depends on 001_foundational_schema.sql.

CREATE TABLE IF NOT EXISTS schema_suggestions (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT        NOT NULL,
    dataset         TEXT        NOT NULL,
    status          TEXT        NOT NULL,
    decision        TEXT        NOT NULL,
    change_type     TEXT        NULL,
    schema_version_id BIGINT    NULL REFERENCES dataset_schema_versions(id) ON DELETE RESTRICT,
    suggestion_json JSONB       NOT NULL,
    effective_json  JSONB       NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT schema_suggestions_status_ck
        CHECK (status IN ('approved', 'needs_review', 'rejected')),
    CONSTRAINT schema_suggestions_decision_ck
        CHECK (decision IN ('approved', 'needs_review', 'rejected'))
);

CREATE INDEX IF NOT EXISTS schema_suggestions_tenant_dataset_idx
    ON schema_suggestions (tenant_id, dataset, created_at);

CREATE INDEX IF NOT EXISTS schema_suggestions_tenant_id_idx
    ON schema_suggestions (tenant_id, id);

CREATE TABLE IF NOT EXISTS schema_suggestion_checks (
    id              BIGSERIAL PRIMARY KEY,
    suggestion_id   TEXT        NOT NULL REFERENCES schema_suggestions(id) ON DELETE RESTRICT,
    ordinal         INTEGER     NOT NULL,
    check_name      TEXT        NOT NULL,
    column_name     TEXT        NULL,
    passed          BOOLEAN     NOT NULL,
    checked         INTEGER     NOT NULL,
    failed          INTEGER     NOT NULL,
    failure_rate    DOUBLE PRECISION NOT NULL,
    sample_rows     JSONB       NOT NULL DEFAULT '[]'::jsonb,
    CONSTRAINT schema_suggestion_checks_suggestion_ordinal_uk
        UNIQUE (suggestion_id, ordinal),
    CONSTRAINT schema_suggestion_checks_ordinal_positive_ck
        CHECK (ordinal > 0)
);

CREATE INDEX IF NOT EXISTS schema_suggestion_checks_suggestion_idx
    ON schema_suggestion_checks (suggestion_id);

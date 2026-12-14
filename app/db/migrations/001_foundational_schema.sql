-- Foundational schema for SchoolSync.
-- Safe to run on an empty database. Also safe when raw_records was already
-- created by seed/load_seed.py (IF NOT EXISTS / matching shape).

CREATE TABLE IF NOT EXISTS raw_records (
    id           BIGSERIAL PRIMARY KEY,
    tenant_id    TEXT        NOT NULL,
    dataset      TEXT        NOT NULL,
    source_file  TEXT        NOT NULL,
    source_row   INTEGER     NOT NULL,
    row_data     JSONB       NOT NULL,
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS raw_records_tenant_dataset_idx
    ON raw_records (tenant_id, dataset, source_file, source_row);

-- Immutable saved schema versions (schema registry).
-- One row per approved/saved dataset version per tenant.
CREATE TABLE IF NOT EXISTS dataset_schema_versions (
    id           BIGSERIAL PRIMARY KEY,
    tenant_id    TEXT        NOT NULL,
    dataset      TEXT        NOT NULL,
    version      INTEGER     NOT NULL,
    change_type  TEXT        NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT dataset_schema_versions_tenant_dataset_version_uk
        UNIQUE (tenant_id, dataset, version),
    CONSTRAINT dataset_schema_versions_version_positive_ck
        CHECK (version > 0)
);

CREATE INDEX IF NOT EXISTS dataset_schema_versions_lookup_idx
    ON dataset_schema_versions (tenant_id, dataset, version);

-- Column definitions belonging to an immutable schema version.
-- Ordinal preserves the suggestion/definition order.
CREATE TABLE IF NOT EXISTS dataset_schema_columns (
    id              BIGSERIAL PRIMARY KEY,
    schema_version_id BIGINT    NOT NULL REFERENCES dataset_schema_versions(id) ON DELETE RESTRICT,
    ordinal         INTEGER     NOT NULL,
    source_name     TEXT        NOT NULL,
    meaning         TEXT        NOT NULL,
    type            TEXT        NOT NULL,
    format          TEXT        NULL,
    can_be_empty    BOOLEAN     NOT NULL,
    part_of_id      BOOLEAN     NOT NULL,
    empty_values    JSONB       NOT NULL DEFAULT '[]'::jsonb,
    confidence      NUMERIC     NULL,
    CONSTRAINT dataset_schema_columns_version_ordinal_uk
        UNIQUE (schema_version_id, ordinal),
    CONSTRAINT dataset_schema_columns_version_source_name_uk
        UNIQUE (schema_version_id, source_name),
    CONSTRAINT dataset_schema_columns_ordinal_positive_ck
        CHECK (ordinal > 0)
);

CREATE INDEX IF NOT EXISTS dataset_schema_columns_version_idx
    ON dataset_schema_columns (schema_version_id);

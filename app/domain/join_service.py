"""Phase 7 join analysis using published clean-table builds.

All SQL is parameterized. Join keys are looked up by approved column meaning
inside values_json (a data value), never interpolated as SQL identifiers.
"""
from __future__ import annotations

from typing import Any

import psycopg

from app.domain.build_service import (
    _consistent_read,
    _dataset_exists,
    _load_version,
    _resolve_published_version,
)
from app.domain.suggestions_service import ServiceError

KIND_BY_UNIQUENESS = {
    (True, True): "one_to_one",
    (True, False): "one_to_many",
    (False, True): "many_to_one",
    (False, False): "many_to_many",
}
MATCH_RATE_THRESHOLD = 0.95


def classify_kind(*, left_unique: bool, right_unique: bool) -> str:
    return KIND_BY_UNIQUENESS[(bool(left_unique), bool(right_unique))]


def compute_match_rate(*, matched_left_rows: int, left_non_empty_rows: int) -> float:
    if left_non_empty_rows <= 0:
        return 0.0
    return matched_left_rows / left_non_empty_rows


def is_safe(*, double_counts: bool, match_rate: float) -> str:
    return "safe" if (not double_counts and match_rate >= MATCH_RATE_THRESHOLD) else "unsafe"


def _not_found(detail: str) -> ServiceError:
    return ServiceError(404, "urn:schoolsync:error:not_found", "Not Found", detail)


def _invalid(detail: str) -> ServiceError:
    return ServiceError(
        422,
        "urn:schoolsync:error:invalid_join",
        "Unprocessable Entity",
        detail,
    )


def _normalize_side(payload: Any, *, side: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _invalid(f"{side} side must be an object.")
    allowed = {"dataset", "column", "version"}
    unknown = set(payload.keys()) - allowed
    if unknown:
        raise _invalid(f"{side} side has unknown field(s): {', '.join(sorted(unknown))}.")
    missing = [field for field in ("dataset", "column") if field not in payload]
    if missing:
        raise _invalid(f"{side} side is missing required field(s): {', '.join(missing)}.")

    dataset = payload["dataset"]
    column = payload["column"]
    version = payload.get("version")
    if not isinstance(dataset, str) or not dataset.strip():
        raise _invalid(f"{side}.dataset must be a non-empty string.")
    if not isinstance(column, str) or not column.strip():
        raise _invalid(f"{side}.column must be a non-empty string.")
    if version is not None and (not isinstance(version, int) or isinstance(version, bool) or version < 1):
        raise _invalid(f"{side}.version must be an integer >= 1.")
    return {"dataset": dataset, "column": column, "version": version}


def _resolve_side(
    conn: psycopg.Connection,
    *,
    tenant: str,
    side: dict[str, Any],
    label: str,
) -> dict[str, Any]:
    dataset = side["dataset"]
    version = side["version"]
    column = side["column"]

    try:
        resolved_version, job_id = _resolve_published_version(conn, tenant=tenant, dataset=dataset, version=version)
    except ServiceError as exc:
        if exc.status_code == 404:
            if version is None:
                raise _not_found(f"{label.capitalize()} dataset not found.") from exc
            raise _not_found(f"{label.capitalize()} version not found.") from exc
        raise
    schema = _load_version(conn, tenant, dataset, resolved_version)
    if schema is None:
        raise _not_found(f"{label.capitalize()} version not found.")

    column_def = next((c for c in schema["columns"] if c["meaning"] == column), None)
    if column_def is None:
        raise _invalid(f"Column '{column}' is not in the {label} dataset version {resolved_version}.")

    return {
        "dataset": dataset,
        "version": resolved_version,
        "column": column,
        "type": column_def["type"],
        "job_id": job_id,
    }


def _side_stats(conn: psycopg.Connection, *, tenant: str, job_id: str, column: str) -> dict[str, Any]:
    # key is a data value from values_json (parameterized). NULL/JSON null/empty
    # string are treated as empty and never match.
    row = conn.execute(
        """
        WITH side AS MATERIALIZED (
            SELECT
                CASE
                    WHEN values_json -> %s IS NULL THEN NULL
                    WHEN jsonb_typeof(values_json -> %s) = 'null' THEN NULL
                    WHEN jsonb_typeof(values_json -> %s) = 'string'
                         AND btrim(values_json ->> %s) = '' THEN NULL
                    ELSE values_json -> %s
                END AS key
            FROM build_clean_rows
            WHERE tenant_id = %s AND job_id = %s
        )
        SELECT
            count(*)::int AS total_rows,
            count(key)::int AS non_empty_rows,
            (count(key) = count(DISTINCT key)) AS is_unique
        FROM side
        """,
        (column, column, column, column, column, tenant, job_id),
    ).fetchone()
    assert row is not None
    return {
        "rows": int(row[0]),
        "non_empty_rows": int(row[1]),
        "unique": bool(row[2]),
    }


def _match_stats(
    conn: psycopg.Connection,
    *,
    tenant: str,
    left_job_id: str,
    left_column: str,
    right_job_id: str,
    right_column: str,
) -> dict[str, Any]:
    # Freshly built tables may lack stats, causing PostgreSQL to pick a nested
    # loop over the JSONB-key join (catastrophic on 20k-row GV datasets).
    # The setting is transaction-local and scoped to this read-only query.
    conn.execute("SET LOCAL enable_nestloop = off")
    row = conn.execute(
        """
        WITH left_side AS MATERIALIZED (
            SELECT
                id,
                CASE
                    WHEN values_json -> %s IS NULL THEN NULL
                    WHEN jsonb_typeof(values_json -> %s) = 'null' THEN NULL
                    WHEN jsonb_typeof(values_json -> %s) = 'string'
                         AND btrim(values_json ->> %s) = '' THEN NULL
                    ELSE values_json -> %s
                END AS key
            FROM build_clean_rows
            WHERE tenant_id = %s AND job_id = %s
        ),
        right_side AS MATERIALIZED (
            SELECT
                CASE
                    WHEN values_json -> %s IS NULL THEN NULL
                    WHEN jsonb_typeof(values_json -> %s) = 'null' THEN NULL
                    WHEN jsonb_typeof(values_json -> %s) = 'string'
                         AND btrim(values_json ->> %s) = '' THEN NULL
                    ELSE values_json -> %s
                END AS key
            FROM build_clean_rows
            WHERE tenant_id = %s AND job_id = %s
        ),
        left_non_empty AS MATERIALIZED (
            SELECT id, key FROM left_side WHERE key IS NOT NULL
        ),
        right_counts AS MATERIALIZED (
            SELECT key, count(*)::int AS right_count
            FROM right_side
            WHERE key IS NOT NULL
            GROUP BY key
        ),
        left_matches AS (
            SELECT l.id, COALESCE(r.right_count, 0)::int AS right_count
            FROM left_non_empty l
            LEFT JOIN right_counts r ON r.key = l.key
        )
        SELECT
            count(*)::int AS left_non_empty_rows,
            count(*) FILTER (WHERE right_count > 0)::int AS matched_left_rows,
            COALESCE(bool_or(right_count > 1), false) AS double_counts
        FROM left_matches
        """,
        (
            left_column, left_column, left_column, left_column, left_column,
            tenant, left_job_id,
            right_column, right_column, right_column, right_column, right_column,
            tenant, right_job_id,
        ),
    ).fetchone()
    assert row is not None
    left_non_empty_rows = int(row[0])
    matched_left_rows = int(row[1])
    double_counts = bool(row[2])
    match_rate = (matched_left_rows / left_non_empty_rows) if left_non_empty_rows > 0 else 0.0
    return {
        "left_non_empty_rows": left_non_empty_rows,
        "matched_left_rows": matched_left_rows,
        "match_rate": match_rate,
        "double_counts": double_counts,
    }


def check_join(conn: psycopg.Connection, *, tenant: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise _invalid("Request body must be an object.")
    allowed = {"left", "right"}
    unknown = set(payload.keys()) - allowed
    if unknown:
        raise _invalid(f"Unknown field(s): {', '.join(sorted(unknown))}.")
    missing = [field for field in ("left", "right") if field not in payload]
    if missing:
        raise _invalid(f"Missing required field(s): {', '.join(missing)}.")

    left = _normalize_side(payload["left"], side="left")
    right = _normalize_side(payload["right"], side="right")

    # Resolve both sides and compute all stats against one MVCC snapshot, so a
    # concurrent activation/rollback switch cannot mix default versions.
    with _consistent_read(conn):
        return _check_join_sides(conn, tenant=tenant, left=left, right=right)


def _check_join_sides(
    conn: psycopg.Connection,
    *,
    tenant: str,
    left: dict[str, Any],
    right: dict[str, Any],
) -> dict[str, Any]:
    left_resolved = _resolve_side(conn, tenant=tenant, side=left, label="left")
    right_resolved = _resolve_side(conn, tenant=tenant, side=right, label="right")

    if left_resolved["type"] != right_resolved["type"]:
        raise _invalid(
            "Left and right join columns must have the same type "
            f"({left_resolved['type']} != {right_resolved['type']})."
        )

    left_stats = _side_stats(
        conn, tenant=tenant, job_id=left_resolved["job_id"], column=left_resolved["column"]
    )
    right_stats = _side_stats(
        conn, tenant=tenant, job_id=right_resolved["job_id"], column=right_resolved["column"]
    )
    matches = _match_stats(
        conn,
        tenant=tenant,
        left_job_id=left_resolved["job_id"],
        left_column=left_resolved["column"],
        right_job_id=right_resolved["job_id"],
        right_column=right_resolved["column"],
    )

    left_unique = bool(left_stats["unique"])
    right_unique = bool(right_stats["unique"])
    match_rate = compute_match_rate(
        matched_left_rows=int(matches["matched_left_rows"]),
        left_non_empty_rows=int(matches["left_non_empty_rows"]),
    )
    double_counts = bool(matches["double_counts"])
    kind = classify_kind(left_unique=left_unique, right_unique=right_unique)
    decision = is_safe(double_counts=double_counts, match_rate=match_rate)

    return {
        "left_rows": left_stats["rows"],
        "right_rows": right_stats["rows"],
        "left_unique": left_unique,
        "right_unique": right_unique,
        "match_rate": match_rate,
        "kind": kind,
        "double_counts": double_counts,
        "decision": decision,
    }

"""Phase 5 workflow: schema suggestions, approval, and version registry.

Uses existing Phase 2 validation engine (app.domain.validation) and psycopg.
All SQL is parameterized; identifiers/values are never interpolated.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.domain.schema_diff import (
    change_requires_person,
    classify_change,
    columns_identical,
    normalize_columns,
)
from app.domain.suggestion_contract import (
    ContractValidationError,
    merge_overrides,
    normalize_approval_payload,
    normalize_suggestion_payload,
)
from app.domain.validation import data_checks_pass, decide, evaluate_suggestion

DATA_CHECKS = {"column_exists", "type_cast", "not_empty", "id_unique", "id_not_empty", "id_present"}


class ServiceError(Exception):
    def __init__(self, status_code: int, type_: str, title: str, detail: str, *, result: dict | None = None):
        self.status_code = status_code
        self.type_ = type_
        self.title = title
        self.detail = detail
        self.result = result
        super().__init__(detail)


def _not_found(detail: str = "Resource not found.") -> ServiceError:
    return ServiceError(404, "urn:schoolsync:error:not_found", "Not Found", detail)


def _conflict(detail: str, *, type_: str = "urn:schoolsync:error:conflict", result: dict | None = None) -> ServiceError:
    return ServiceError(409, type_, "Conflict", detail, result=result)


def _lock_dataset(conn: psycopg.Connection, tenant: str, dataset: str) -> None:
    # Transaction-scoped advisory lock to serialize version-allocation decisions
    # per tenant+dataset.
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
        (tenant, dataset),
    )


def _load_raw_rows(conn: psycopg.Connection, tenant: str, dataset: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT source_file, source_row, row_data
        FROM raw_records
        WHERE tenant_id = %s AND dataset = %s
        ORDER BY source_file, source_row
        """,
        (tenant, dataset),
    ).fetchall()
    return [
        {"source_file": r[0], "source_row": int(r[1]), "row_data": r[2] or {}}
        for r in rows
    ]


def _dataset_exists(conn: psycopg.Connection, tenant: str, dataset: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s LIMIT 1",
        (tenant, dataset),
    ).fetchone()
    return row is not None


def _get_latest_version(conn: psycopg.Connection, tenant: str, dataset: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT id, version, change_type, created_at
        FROM dataset_schema_versions
        WHERE tenant_id = %s AND dataset = %s
        ORDER BY version DESC
        LIMIT 1
        """,
        (tenant, dataset),
    ).fetchone()
    if row is None:
        return None
    version_id, version, change_type, created_at = row
    cols = conn.execute(
        """
        SELECT source_name, meaning, type, format, can_be_empty, part_of_id, empty_values, confidence
        FROM dataset_schema_columns
        WHERE schema_version_id = %s
        ORDER BY ordinal
        """,
        (version_id,),
    ).fetchall()
    columns = [
        {
            "source_name": c[0],
            "meaning": c[1],
            "type": c[2],
            "format": c[3],
            "can_be_empty": bool(c[4]),
            "part_of_id": bool(c[5]),
            "empty_values": list(c[6] or []),
            "confidence": float(c[7]) if c[7] is not None else None,
        }
        for c in cols
    ]
    return {
        "id": version_id,
        "version": int(version),
        "change_type": change_type,
        "created_at": created_at,
        "columns": columns,
    }


def _save_version(
    conn: psycopg.Connection,
    *,
    tenant: str,
    dataset: str,
    columns: Sequence[Mapping[str, Any]],
    change_type: str,
) -> dict[str, Any]:
    # assumes caller holds dataset lock
    latest = conn.execute(
        """
        SELECT version FROM dataset_schema_versions
        WHERE tenant_id = %s AND dataset = %s
        ORDER BY version DESC LIMIT 1
        """,
        (tenant, dataset),
    ).fetchone()
    next_version = 1 if latest is None else int(latest[0]) + 1
    row = conn.execute(
        """
        INSERT INTO dataset_schema_versions (tenant_id, dataset, version, change_type)
        VALUES (%s, %s, %s, %s)
        RETURNING id, version, created_at
        """,
        (tenant, dataset, next_version, change_type),
    ).fetchone()
    version_id, version, created_at = row
    for ordinal, col in enumerate(normalize_columns(columns), start=1):
        conn.execute(
            """
            INSERT INTO dataset_schema_columns (
                schema_version_id, ordinal, source_name, meaning, type, format,
                can_be_empty, part_of_id, empty_values, confidence
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                version_id,
                ordinal,
                col["source_name"],
                col["meaning"],
                col["type"],
                col.get("format"),
                bool(col["can_be_empty"]),
                bool(col["part_of_id"]),
                Jsonb(col.get("empty_values") or []),
                col.get("confidence"),
            ),
        )
    return {"id": version_id, "version": int(version), "created_at": created_at, "change_type": change_type}


def _compute_change_type(
    latest: dict[str, Any] | None,
    columns: Sequence[Mapping[str, Any]],
) -> tuple[str | None, bool, dict[str, Any] | None]:
    """Return (change_type_for_result, person_required, reused_version)."""
    cols = normalize_columns(columns)
    if latest is None:
        return "first_version", False, None
    if columns_identical(latest["columns"], cols):
        return None, False, latest
    ct = classify_change(latest["columns"], cols)
    person = change_requires_person(latest["columns"], cols, ct)
    return ct, person, None


def _insert_suggestion(
    conn: psycopg.Connection,
    *,
    suggestion_id: str,
    tenant: str,
    dataset: str,
    status: str,
    decision: str,
    change_type: str | None,
    schema_version_id: int | None,
    suggestion_json: dict[str, Any],
    effective_json: dict[str, Any],
    checks: Sequence[Mapping[str, Any]],
) -> None:
    conn.execute(
        """
        INSERT INTO schema_suggestions (
            id, tenant_id, dataset, status, decision, change_type, schema_version_id,
            suggestion_json, effective_json
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            suggestion_id,
            tenant,
            dataset,
            status,
            decision,
            change_type,
            schema_version_id,
            Jsonb(suggestion_json),
            Jsonb(effective_json),
        ),
    )
    _replace_checks(conn, suggestion_id, checks)


def _replace_checks(conn: psycopg.Connection, suggestion_id: str, checks: Sequence[Mapping[str, Any]]) -> None:
    conn.execute("DELETE FROM schema_suggestion_checks WHERE suggestion_id = %s", (suggestion_id,))
    for ordinal, check in enumerate(checks, start=1):
        conn.execute(
            """
            INSERT INTO schema_suggestion_checks (
                suggestion_id, ordinal, check_name, column_name, passed, checked, failed, failure_rate, sample_rows
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                suggestion_id,
                ordinal,
                check["check"],
                check.get("column"),
                bool(check["passed"]),
                int(check["checked"]),
                int(check["failed"]),
                float(check["failure_rate"]),
                Jsonb(list(check.get("sample_rows") or [])),
            ),
        )


def _result_payload(
    *,
    suggestion_id: str,
    dataset: str,
    decision: str,
    version: int | None,
    change_type: str | None,
    checks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "suggestion_id": suggestion_id,
        "dataset": dataset,
        "decision": decision,
        "version": version,
        "change_type": change_type,
        "checks": [
            {
                "check": c["check"],
                "column": c.get("column"),
                "passed": bool(c["passed"]),
                "checked": int(c["checked"]),
                "failed": int(c["failed"]),
                "failure_rate": float(c["failure_rate"]),
                "sample_rows": list(c.get("sample_rows") or []),
            }
            for c in checks
        ],
    }


def create_suggestion(conn: psycopg.Connection, *, tenant: str, payload: Any) -> dict[str, Any]:
    try:
        normalized = normalize_suggestion_payload(payload, path_tenant=tenant)
    except ContractValidationError as e:
        raise ServiceError(422, "urn:schoolsync:error:invalid_suggestion", "Unprocessable Entity", e.detail) from e

    dataset = normalized["dataset"]
    columns = normalize_columns(normalized["columns"])

    if not _dataset_exists(conn, tenant, dataset):
        raise _not_found("Dataset not found.")

    rows = _load_raw_rows(conn, tenant, dataset)
    evaluation = evaluate_suggestion(rows, columns)
    checks = evaluation["checks"]

    _lock_dataset(conn, tenant, dataset)
    latest = _get_latest_version(conn, tenant, dataset)
    change_type, person_required, reused = _compute_change_type(latest, columns)
    decision = decide(checks, person_required=person_required)

    version = None
    schema_version_id = None
    if decision == "approved":
        if reused is not None:
            version = int(reused["version"])
            schema_version_id = int(reused["id"])
            change_type = None
        else:
            saved = _save_version(conn, tenant=tenant, dataset=dataset, columns=columns, change_type=change_type or "first_version")
            version = int(saved["version"])
            schema_version_id = int(saved["id"])

    suggestion_id = str(uuid4())
    effective = {"tenant_id": tenant, "dataset": dataset, "columns": columns}
    _insert_suggestion(
        conn,
        suggestion_id=suggestion_id,
        tenant=tenant,
        dataset=dataset,
        status=decision,
        decision=decision,
        change_type=change_type,
        schema_version_id=schema_version_id,
        suggestion_json=normalized,
        effective_json=effective,
        checks=checks,
    )
    return _result_payload(
        suggestion_id=suggestion_id,
        dataset=dataset,
        decision=decision,
        version=version,
        change_type=change_type,
        checks=checks,
    )


def _load_suggestion_row(conn: psycopg.Connection, tenant: str, suggestion_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT id, tenant_id, dataset, status, decision, change_type, schema_version_id, suggestion_json, effective_json
        FROM schema_suggestions
        WHERE tenant_id = %s AND id = %s
        """,
        (tenant, suggestion_id),
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "tenant_id": row[1],
        "dataset": row[2],
        "status": row[3],
        "decision": row[4],
        "change_type": row[5],
        "schema_version_id": row[6],
        "suggestion_json": row[7] or {},
        "effective_json": row[8] or {},
    }


def _load_checks(conn: psycopg.Connection, suggestion_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT check_name, column_name, passed, checked, failed, failure_rate, sample_rows
        FROM schema_suggestion_checks
        WHERE suggestion_id = %s
        ORDER BY ordinal
        """,
        (suggestion_id,),
    ).fetchall()
    return [
        {
            "check": r[0],
            "column": r[1],
            "passed": bool(r[2]),
            "checked": int(r[3]),
            "failed": int(r[4]),
            "failure_rate": float(r[5]),
            "sample_rows": list(r[6] or []),
        }
        for r in rows
    ]


def get_suggestion(conn: psycopg.Connection, *, tenant: str, suggestion_id: str) -> dict[str, Any]:
    row = _load_suggestion_row(conn, tenant, suggestion_id)
    if row is None:
        raise _not_found("Suggestion not found.")
    checks = _load_checks(conn, suggestion_id)
    version = None
    if row["schema_version_id"] is not None:
        v = conn.execute(
            "SELECT version FROM dataset_schema_versions WHERE id = %s AND tenant_id = %s",
            (row["schema_version_id"], tenant),
        ).fetchone()
        if v is not None:
            version = int(v[0])
    return _result_payload(
        suggestion_id=row["id"],
        dataset=row["dataset"],
        decision=row["decision"],
        version=version,
        change_type=row["change_type"],
        checks=checks,
    )


def approve_suggestion(conn: psycopg.Connection, *, tenant: str, suggestion_id: str, payload: Any) -> dict[str, Any]:
    try:
        approval = normalize_approval_payload(payload)
    except ContractValidationError as e:
        raise ServiceError(422, "urn:schoolsync:error:invalid_approval", "Unprocessable Entity", e.detail) from e

    # lock suggestion row to prevent double-approval races
    row = conn.execute(
        """
        SELECT id, tenant_id, dataset, status, decision, change_type, schema_version_id, suggestion_json, effective_json
        FROM schema_suggestions
        WHERE tenant_id = %s AND id = %s
        FOR UPDATE
        """,
        (tenant, suggestion_id),
    ).fetchone()
    if row is None:
        raise _not_found("Suggestion not found.")
    suggestion = {
        "id": row[0], "tenant_id": row[1], "dataset": row[2], "status": row[3],
        "decision": row[4], "change_type": row[5], "schema_version_id": row[6],
        "suggestion_json": row[7] or {}, "effective_json": row[8] or {},
    }
    if suggestion["decision"] == "approved":
        raise _conflict("Suggestion is already approved.", type_="urn:schoolsync:error:already_approved")

    dataset = suggestion["dataset"]
    base_columns = normalize_columns((suggestion["effective_json"] or {}).get("columns") or (suggestion["suggestion_json"] or {}).get("columns") or [])
    if not base_columns:
        raise _not_found("Suggestion not found.")

    try:
        merged_columns = merge_overrides(base_columns, approval.get("columns") or [])
    except ContractValidationError as e:
        raise ServiceError(422, "urn:schoolsync:error:invalid_approval", "Unprocessable Entity", e.detail) from e

    if not _dataset_exists(conn, tenant, dataset):
        raise _not_found("Dataset not found.")
    raw_rows = _load_raw_rows(conn, tenant, dataset)
    evaluation = evaluate_suggestion(raw_rows, merged_columns)
    checks = evaluation["checks"]

    _lock_dataset(conn, tenant, dataset)
    latest = _get_latest_version(conn, tenant, dataset)
    change_type, _person_required, reused = _compute_change_type(latest, merged_columns)

    # On approval, data checks must pass. Judgement checks/person-required accepted.
    if not data_checks_pass(checks):
        # Contract: return the fresh result in the 409 problem and save nothing.
        result = _result_payload(
            suggestion_id=suggestion["id"],
            dataset=dataset,
            decision=decide(checks, person_required=_person_required),
            version=None,
            change_type=change_type,
            checks=checks,
        )
        raise _conflict("Data checks must pass before approval.", type_="urn:schoolsync:error:approval_rejected", result=result)

    # approval accepted
    version = None
    schema_version_id = None
    if reused is not None:
        version = int(reused["version"])
        schema_version_id = int(reused["id"])
        result_change_type = None
    else:
        saved = _save_version(conn, tenant=tenant, dataset=dataset, columns=merged_columns, change_type=change_type or "first_version")
        version = int(saved["version"])
        schema_version_id = int(saved["id"])
        result_change_type = change_type

    effective = {"tenant_id": tenant, "dataset": dataset, "columns": merged_columns}
    conn.execute(
        """
        UPDATE schema_suggestions
        SET status = 'approved', decision = 'approved', change_type = %s, schema_version_id = %s,
            effective_json = %s, updated_at = now()
        WHERE tenant_id = %s AND id = %s
        """,
        (result_change_type, schema_version_id, Jsonb(effective), tenant, suggestion_id),
    )
    _replace_checks(conn, suggestion_id, checks)

    return _result_payload(
        suggestion_id=suggestion_id,
        dataset=dataset,
        decision="approved",
        version=version,
        change_type=result_change_type,
        checks=checks,
    )

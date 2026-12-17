"""Phase 6 build-job lifecycle, persistence, and paginated readers.

All SQL is parameterized. Clean-table values are stored as JSON keyed by the
approved column `meaning`, never as dynamic SQL identifiers. Build artifacts
are staged by job id and exposed only through a publication pointer, which is
swapped in one transaction after a successful build.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator, Sequence
from uuid import uuid4

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from app.db.connection import connect
from app.domain.build_transform import decode_cursor, encode_cursor, transform_rows
from app.domain.casting import SUPPORTED_DATE_FORMATS, SUPPORTED_TYPES
from app.domain.schema_diff import normalize_column
from app.domain.suggestions_service import ServiceError

LOGGER = logging.getLogger("schoolsync.builds")
FAILURE_MESSAGE = "The build could not be completed."


def _not_found(detail: str) -> ServiceError:
    return ServiceError(404, "urn:schoolsync:error:not_found", "Not Found", detail)


def _not_built(detail: str = "This version has no completed build.") -> ServiceError:
    return ServiceError(409, "urn:schoolsync:error:not_built", "Conflict", detail)


def _invalid_cursor() -> ServiceError:
    return ServiceError(422, "urn:schoolsync:error:invalid_cursor", "Unprocessable Entity", "Malformed cursor.")


def _decode_cursor(cursor: str | None) -> int | None:
    try:
        return decode_cursor(cursor)
    except ValueError as exc:
        raise _invalid_cursor() from exc


def _dataset_exists(conn: psycopg.Connection, tenant: str, dataset: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s LIMIT 1",
        (tenant, dataset),
    ).fetchone() is not None


def _lock_target(conn: psycopg.Connection, tenant: str, dataset: str, version: int) -> None:
    # Serializes create/reuse decisions and rebuild publication per logical target.
    conn.execute(
        # PostgreSQL supports two integer advisory keys; combine dataset and
        # version into the second key so each logical build target is distinct.
        "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s || ':' || %s::text))",
        (tenant, dataset, int(version)),
    )


@contextmanager
def _consistent_read(conn: psycopg.Connection) -> Iterator[None]:
    """Hold one MVCC snapshot for a multi-statement read when the connection is idle."""
    was_idle = conn.info.transaction_status == TransactionStatus.IDLE
    with conn.transaction():
        if was_idle:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        yield


def _columns_from_rows(rows: Sequence[tuple]) -> list[dict[str, Any]]:
    return [
        normalize_column(
            {
                "source_name": r[0],
                "meaning": r[1],
                "type": r[2],
                "format": r[3],
                "can_be_empty": bool(r[4]),
                "part_of_id": bool(r[5]),
                "empty_values": list(r[6] or []),
                "confidence": r[7],
            }
        )
        for r in rows
    ]


def _load_version(
    conn: psycopg.Connection,
    tenant: str,
    dataset: str,
    version: int,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT id, version, change_type, created_at
        FROM dataset_schema_versions
        WHERE tenant_id = %s AND dataset = %s AND version = %s
        """,
        (tenant, dataset, int(version)),
    ).fetchone()
    if row is None:
        return None
    column_rows = conn.execute(
        """
        SELECT source_name, meaning, type, format, can_be_empty, part_of_id, empty_values, confidence
        FROM dataset_schema_columns
        WHERE schema_version_id = %s
        ORDER BY ordinal
        """,
        (row[0],),
    ).fetchall()
    columns = _columns_from_rows(column_rows)
    buildable = (
        bool(columns)
        and any(bool(c["part_of_id"]) for c in columns)
        and all(
            c["type"] in SUPPORTED_TYPES
            and (c["type"] != "date" or c.get("format") in SUPPORTED_DATE_FORMATS)
            for c in columns
        )
    )
    return {
        "id": int(row[0]),
        "version": int(row[1]),
        "change_type": row[2],
        "created_at": row[3],
        "columns": columns,
        "buildable": buildable,
    }


def create_build_job(
    conn: psycopg.Connection,
    *,
    tenant: str,
    dataset: str,
    version: int,
) -> str:
    """Create a job, or reuse the single active job for the same target."""
    _lock_target(conn, tenant, dataset, version)
    schema = _load_version(conn, tenant, dataset, version)
    if schema is None:
        raise _not_found("Version not found.")
    if not schema["buildable"]:
        raise _not_found("Schema version is not buildable.")

    active = conn.execute(
        """
        SELECT job_id FROM build_jobs
        WHERE tenant_id = %s AND dataset = %s AND version = %s
          AND status IN ('queued', 'running')
        ORDER BY created_at DESC LIMIT 1
        """,
        (tenant, dataset, version),
    ).fetchone()
    if active is not None:
        return str(active[0])

    job_id = str(uuid4())
    conn.execute(
        """
        INSERT INTO build_jobs (job_id, tenant_id, dataset, schema_version_id, version, status)
        VALUES (%s, %s, %s, %s, %s, 'queued')
        """,
        (job_id, tenant, dataset, schema["id"], version),
    )
    return job_id


def get_job(conn: psycopg.Connection, *, tenant: str, job_id: str) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT job_id, dataset, version, status, rows_received, rows_loaded, rows_rejected, error
        FROM build_jobs
        WHERE tenant_id = %s AND job_id = %s
        """,
        (tenant, job_id),
    ).fetchone()
    if row is None:
        raise _not_found("Job not found.")
    return {
        "job_id": str(row[0]),
        "dataset": row[1],
        "version": int(row[2]),
        "status": row[3],
        "rows_received": None if row[4] is None else int(row[4]),
        "rows_loaded": None if row[5] is None else int(row[5]),
        "rows_rejected": None if row[6] is None else int(row[6]),
        "error": row[7],
    }


def _claim_job(conn: psycopg.Connection, job_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT job_id, tenant_id, dataset, schema_version_id, version, status
        FROM build_jobs
        WHERE job_id = %s
        FOR UPDATE
        """,
        (job_id,),
    ).fetchone()
    if row is None or row[5] != "queued":
        return None
    conn.execute(
        """
        UPDATE build_jobs
        SET status = 'running', started_at = now()
        WHERE job_id = %s AND status = 'queued'
        """,
        (job_id,),
    )
    return {
        "job_id": str(row[0]),
        "tenant_id": row[1],
        "dataset": row[2],
        "schema_version_id": int(row[3]),
        "version": int(row[4]),
    }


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


def _delete_staged_artifacts(conn: psycopg.Connection, job_id: str) -> None:
    conn.execute("DELETE FROM build_clean_rows WHERE job_id = %s", (job_id,))
    conn.execute("DELETE FROM build_rejected_values WHERE job_id = %s", (job_id,))


def _insert_clean_rows(
    conn: psycopg.Connection,
    *,
    job_id: str,
    tenant: str,
    dataset: str,
    schema_version_id: int,
    clean_rows: Sequence,
) -> None:
    if not clean_rows:
        return
    sql = """
        COPY build_clean_rows
            (job_id, tenant_id, dataset, schema_version_id, source_file, source_row, values_json)
        FROM STDIN
    """
    with conn.cursor() as cur, cur.copy(sql) as copy:
        for row in clean_rows:
            copy.write_row(
                (
                    job_id,
                    tenant,
                    dataset,
                    schema_version_id,
                    row.source_file,
                    row.source_row,
                    Jsonb(row.values),
                )
            )


def _insert_rejections(
    conn: psycopg.Connection,
    *,
    job_id: str,
    tenant: str,
    dataset: str,
    schema_version_id: int,
    rejections: Sequence,
) -> None:
    if not rejections:
        return
    sql = """
        COPY build_rejected_values
            (job_id, tenant_id, dataset, schema_version_id, source_file, source_row,
             column_name, value, reason)
        FROM STDIN
    """
    with conn.cursor() as cur, cur.copy(sql) as copy:
        for rejection in rejections:
            copy.write_row(
                (
                    job_id,
                    tenant,
                    dataset,
                    schema_version_id,
                    rejection.source_file,
                    rejection.source_row,
                    rejection.column,
                    rejection.value,
                    rejection.reason,
                )
            )


def _publish(
    conn: psycopg.Connection,
    *,
    tenant: str,
    dataset: str,
    version: int,
    schema_version_id: int,
    job_id: str,
) -> None:
    previous = conn.execute(
        """
        SELECT job_id FROM build_publications
        WHERE tenant_id = %s AND dataset = %s AND version = %s
        FOR UPDATE
        """,
        (tenant, dataset, version),
    ).fetchone()
    if previous is not None and previous[0] != job_id:
        _delete_staged_artifacts(conn, str(previous[0]))
    conn.execute(
        """
        INSERT INTO build_publications (tenant_id, dataset, version, schema_version_id, job_id)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, dataset, version) DO UPDATE
        SET job_id = EXCLUDED.job_id,
            schema_version_id = EXCLUDED.schema_version_id,
            published_at = now()
        """,
        (tenant, dataset, version, schema_version_id, job_id),
    )


def _mark_failed(conn: psycopg.Connection, job_id: str) -> None:
    with conn.transaction():
        _delete_staged_artifacts(conn, job_id)
        conn.execute(
            """
            UPDATE build_jobs
            SET status = 'failed', error = %s, completed_at = now()
            WHERE job_id = %s AND status = 'running'
            """,
            (FAILURE_MESSAGE, job_id),
        )


def process_build_job(database_url: str, job_id: str) -> None:
    """Claim and run one queued build. Safe to call more than once."""
    conn = connect(database_url)
    try:
        with conn.transaction():
            job = _claim_job(conn, job_id)
        if job is None:
            return
        try:
            with conn.transaction():
                schema = _load_version(
                    conn,
                    job["tenant_id"],
                    job["dataset"],
                    job["version"],
                )
                if schema is None or not schema["buildable"]:
                    raise RuntimeError("Build target is no longer available.")
                raw_rows = _load_raw_rows(conn, job["tenant_id"], job["dataset"])
                artifacts = transform_rows(raw_rows, schema["columns"])

                _delete_staged_artifacts(conn, job_id)
                _insert_clean_rows(
                    conn,
                    job_id=job_id,
                    tenant=job["tenant_id"],
                    dataset=job["dataset"],
                    schema_version_id=job["schema_version_id"],
                    clean_rows=artifacts.clean_rows,
                )
                _insert_rejections(
                    conn,
                    job_id=job_id,
                    tenant=job["tenant_id"],
                    dataset=job["dataset"],
                    schema_version_id=job["schema_version_id"],
                    rejections=artifacts.rejections,
                )
                _publish(
                    conn,
                    tenant=job["tenant_id"],
                    dataset=job["dataset"],
                    version=job["version"],
                    schema_version_id=job["schema_version_id"],
                    job_id=job_id,
                )
                conn.execute(
                    """
                    UPDATE build_jobs
                    SET status = 'succeeded',
                        rows_received = %s,
                        rows_loaded = %s,
                        rows_rejected = %s,
                        completed_at = now()
                    WHERE job_id = %s
                    """,
                    (
                        artifacts.rows_received,
                        artifacts.rows_loaded,
                        artifacts.rows_rejected,
                        job_id,
                    ),
                )
        except Exception:
            # Full details stay in server logs; clients receive only a generic error.
            LOGGER.exception("Build failed job_id=%s", job_id)
            _mark_failed(conn, job_id)
    finally:
        conn.close()


def _resolve_published_version(
    conn: psycopg.Connection, *, tenant: str, dataset: str, version: int | None
) -> tuple[int, str]:
    """Resolve version and published job_id consistently in one DB snapshot."""
    if version is not None:
        schema = _load_version(conn, tenant, dataset, version)
        if schema is None:
            raise _not_found("Version not found.")
        row = conn.execute(
            """
            SELECT job_id FROM build_publications
            WHERE tenant_id = %s AND dataset = %s AND version = %s
            """,
            (tenant, dataset, version),
        ).fetchone()
        if row is None:
            raise _not_built()
        return version, str(row[0])

    # Active-version default (bonus). Fallback to legacy latest-published.
    state = None
    try:
        with conn.transaction():
            state = conn.execute(
                """
                SELECT active_version
                FROM dataset_activation_state
                WHERE tenant_id = %s AND dataset = %s
                """,
                (tenant, dataset),
            ).fetchone()
            if state is not None:
                active_version = int(state[0])
                pub = conn.execute(
                    """
                    SELECT job_id FROM build_publications
                    WHERE tenant_id = %s AND dataset = %s AND version = %s
                    """,
                    (tenant, dataset, active_version),
                ).fetchone()
                if pub is None:
                    raise _not_built("The active version has no completed build.")
                return active_version, str(pub[0])
    except psycopg.errors.UndefinedTable:
        state = None

    row = conn.execute(
        """
        SELECT version, job_id FROM build_publications
        WHERE tenant_id = %s AND dataset = %s
        ORDER BY version DESC LIMIT 1
        """,
        (tenant, dataset),
    ).fetchone()
    if row is None:
        if not _dataset_exists(conn, tenant, dataset):
            raise _not_found("Dataset not found.")
        raise _not_built()
    return int(row[0]), str(row[1])


def get_rows_page(
    conn: psycopg.Connection,
    *,
    tenant: str,
    dataset: str,
    version: int | None,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    after = _decode_cursor(cursor)
    if cursor and after is None:
        raise _invalid_cursor()
    with _consistent_read(conn):
        resolved_version, job_id = _resolve_published_version(conn, tenant=tenant, dataset=dataset, version=version)
        rows = conn.execute(
            """
            SELECT id, source_file, source_row, values_json
            FROM build_clean_rows
            WHERE tenant_id = %s AND dataset = %s AND job_id = %s
              AND (%s::bigint IS NULL OR id > %s::bigint)
            ORDER BY id ASC
            LIMIT %s
            """,
            (tenant, dataset, job_id, after, after, limit + 1),
        ).fetchall()

    page = rows[:limit]
    result_rows: list[dict[str, Any]] = []
    for row in page:
        clean: dict[str, Any] = {"source_file": row[1], "source_row": int(row[2])}
        for key, value in (row[3] or {}).items():
            if key not in ("source_file", "source_row"):
                clean[key] = value
        result_rows.append(clean)
    next_cursor = encode_cursor(int(page[-1][0])) if len(rows) > limit and page else None
    return {
        "dataset": dataset,
        "version": resolved_version,
        "rows": result_rows,
        "next_cursor": next_cursor,
    }


def get_rejected_page(
    conn: psycopg.Connection,
    *,
    tenant: str,
    dataset: str,
    version: int,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    after = _decode_cursor(cursor)
    if cursor and after is None:
        raise _invalid_cursor()
    with _consistent_read(conn):
        schema = _load_version(conn, tenant, dataset, version)
        if schema is None:
            raise _not_found("Version not found.")
        row = conn.execute(
            """
            SELECT job_id FROM build_publications
            WHERE tenant_id = %s AND dataset = %s AND version = %s
            """,
            (tenant, dataset, version),
        ).fetchone()
        if row is None:
            raise _not_built()
        job_id = str(row[0])
        rows = conn.execute(
            """
            SELECT id, source_file, source_row, column_name, value, reason
            FROM build_rejected_values
            WHERE tenant_id = %s AND dataset = %s AND job_id = %s
              AND (%s::bigint IS NULL OR id > %s::bigint)
            ORDER BY id ASC
            LIMIT %s
            """,
            (tenant, dataset, job_id, after, after, limit + 1),
        ).fetchall()

    page = rows[:limit]
    items = [
        {
            "source_file": row[1],
            "source_row": int(row[2]),
            "column": row[3],
            "value": row[4],
            "reason": row[5],
        }
        for row in page
    ]
    next_cursor = encode_cursor(int(page[-1][0])) if len(rows) > limit and page else None
    return {
        "dataset": dataset,
        "version": version,
        "items": items,
        "next_cursor": next_cursor,
    }

"""Bonus activation/rollback for published clean-table versions.

Design:
- Build candidate in a background worker thread while the activation request waits.
- Keep previous active version readable until candidate is validated and
  active pointer is switched atomically.
- Never expose a partially built or partially activated version.
- All SQL is parameterized and tenant-scoped.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Sequence
from uuid import uuid4

import psycopg

from app.db.connection import connect
from app.domain.build_service import (
    _delete_staged_artifacts,
    _insert_clean_rows,
    _insert_rejections,
    _load_raw_rows,
    _load_version,
    _lock_target,
    _publish,
)
from app.domain.build_transform import transform_rows
from app.domain.suggestions_service import ServiceError

LOGGER = logging.getLogger("schoolsync.activation")
NUMERIC_TYPES = {"integer", "decimal"}


def _not_found(detail: str) -> ServiceError:
    return ServiceError(404, "urn:schoolsync:error:not_found", "Not Found", detail)


def _conflict(detail: str, type_: str = "urn:schoolsync:error:activation_conflict") -> ServiceError:
    return ServiceError(409, type_, "Conflict", detail)


def _lock_dataset(conn: psycopg.Connection, tenant: str, dataset: str) -> None:
    # Transaction-scoped advisory lock serializes activation/rollback decisions.
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext('activation:' || %s))",
        (tenant, dataset),
    )


def _dataset_or_version_not_found(conn: psycopg.Connection, tenant: str, dataset: str) -> ServiceError:
    exists = conn.execute(
        "SELECT 1 FROM dataset_schema_versions WHERE tenant_id = %s AND dataset = %s LIMIT 1",
        (tenant, dataset),
    ).fetchone()
    if exists is None:
        raw = conn.execute(
            "SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s LIMIT 1",
            (tenant, dataset),
        ).fetchone()
        if raw is None:
            return _not_found("Dataset not found.")
    return _not_found("Version not found.")


def _get_active_state(conn: psycopg.Connection, tenant: str, dataset: str, *, lock: bool = True) -> dict[str, Any] | None:
    lock_sql = " FOR UPDATE" if lock else ""
    row = conn.execute(
        f"""
        SELECT tenant_id, dataset, active_version, active_job_id, schema_version_id, activated_at, updated_at
        FROM dataset_activation_state
        WHERE tenant_id = %s AND dataset = %s{lock_sql}
        """,
        (tenant, dataset),
    ).fetchone()
    if row is None:
        return None
    return {
        "tenant_id": row[0],
        "dataset": row[1],
        "active_version": int(row[2]),
        "active_job_id": str(row[3]),
        "schema_version_id": int(row[4]),
        "activated_at": row[5],
        "updated_at": row[6],
    }


def _get_publication(
    conn: psycopg.Connection,
    tenant: str,
    dataset: str,
    version: int,
    *,
    lock: bool = False,
) -> dict[str, Any] | None:
    lock_sql = " FOR SHARE OF p" if lock else ""
    row = conn.execute(
        f"""
        SELECT p.job_id, p.schema_version_id, p.published_at
        FROM build_publications p
        JOIN build_jobs j
          ON j.job_id = p.job_id
         AND j.tenant_id = p.tenant_id
         AND j.dataset = p.dataset
         AND j.version = p.version
         AND j.schema_version_id = p.schema_version_id
         AND j.status = 'succeeded'
        WHERE p.tenant_id = %s AND p.dataset = %s AND p.version = %s{lock_sql}
        """,
        (tenant, dataset, version),
    ).fetchone()
    if row is None:
        return None
    return {"job_id": str(row[0]), "schema_version_id": int(row[1]), "published_at": row[2]}


def _get_succeeded_job(conn: psycopg.Connection, tenant: str, dataset: str, version: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT job_id, schema_version_id
        FROM build_jobs
        WHERE tenant_id = %s AND dataset = %s AND version = %s AND status = 'succeeded'
        ORDER BY completed_at DESC NULLS LAST, created_at DESC
        LIMIT 1
        """,
        (tenant, dataset, version),
    ).fetchone()
    if row is None:
        return None
    return {"job_id": str(row[0]), "schema_version_id": int(row[1])}


def _ensure_completed_build(database_url: str, *, tenant: str, dataset: str, version: int) -> dict[str, Any]:
    """Build/publish candidate version in a worker-owned connection.

    Does NOT modify activation state. Safe to run in background while readers use
    the old active version.
    """
    conn = connect(database_url)
    try:
        with conn.transaction():
            publication = _get_publication(conn, tenant, dataset, version)
            if publication is not None:
                return publication

            _lock_target(conn, tenant, dataset, version)
            publication = _get_publication(conn, tenant, dataset, version)
            if publication is not None:
                return publication

            schema = _load_version(conn, tenant, dataset, version)
            if schema is None:
                raise _dataset_or_version_not_found(conn, tenant, dataset)
            if not schema["buildable"]:
                raise _conflict("Version cannot be built.", type_="urn:schoolsync:error:not_built")

            succeeded = _get_succeeded_job(conn, tenant, dataset, version)
            if succeeded is not None:
                _publish(conn, tenant=tenant, dataset=dataset, version=version, schema_version_id=succeeded["schema_version_id"], job_id=succeeded["job_id"])
                pub = _get_publication(conn, tenant, dataset, version)
                if pub is None:
                    raise _conflict("Build publication could not be resolved.", type_="urn:schoolsync:error:not_built")
                return pub

            active_build = conn.execute(
                """
                SELECT job_id FROM build_jobs
                WHERE tenant_id = %s AND dataset = %s AND version = %s
                  AND status IN ('queued', 'running')
                ORDER BY created_at DESC LIMIT 1
                """,
                (tenant, dataset, version),
            ).fetchone()
            if active_build is not None:
                raise _conflict(
                    "Version build is already in progress; retry activation after the build completes.",
                    type_="urn:schoolsync:error:build_in_progress",
                )

            job_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO build_jobs (job_id, tenant_id, dataset, schema_version_id, version, status, started_at)
                VALUES (%s, %s, %s, %s, %s, 'running', now())
                """,
                (job_id, tenant, dataset, schema["id"], version),
            )

        try:
            with conn.transaction():
                job = conn.execute("SELECT status FROM build_jobs WHERE job_id = %s FOR UPDATE", (job_id,)).fetchone()
                if job is None or job[0] != "running":
                    raise _conflict("Version build could not be started.", type_="urn:schoolsync:error:build_failed")
                schema = _load_version(conn, tenant, dataset, version)
                if schema is None or not schema["buildable"]:
                    raise _conflict("Version cannot be built.", type_="urn:schoolsync:error:not_built")
                raw_rows = _load_raw_rows(conn, tenant, dataset)
                artifacts = transform_rows(raw_rows, schema["columns"])
                _delete_staged_artifacts(conn, job_id)
                _insert_clean_rows(conn, job_id=job_id, tenant=tenant, dataset=dataset, schema_version_id=schema["id"], clean_rows=artifacts.clean_rows)
                _insert_rejections(conn, job_id=job_id, tenant=tenant, dataset=dataset, schema_version_id=schema["id"], rejections=artifacts.rejections)
                _publish(conn, tenant=tenant, dataset=dataset, version=version, schema_version_id=schema["id"], job_id=job_id)
                conn.execute(
                    """
                    UPDATE build_jobs
                    SET status = 'succeeded', rows_received = %s, rows_loaded = %s, rows_rejected = %s, completed_at = now()
                    WHERE job_id = %s
                    """,
                    (artifacts.rows_received, artifacts.rows_loaded, artifacts.rows_rejected, job_id),
                )
        except Exception as exc:
            if not isinstance(exc, ServiceError):
                LOGGER.exception("Activation-triggered build failed tenant=%s dataset=%s version=%s", tenant, dataset, version)
            # Record failure in a fresh transaction after the build transaction rolled back.
            with conn.transaction():
                _delete_staged_artifacts(conn, job_id)
                conn.execute(
                    """
                    UPDATE build_jobs
                    SET status = 'failed', error = %s, completed_at = now()
                    WHERE job_id = %s AND status = 'running'
                    """,
                    ("The build could not be completed.", job_id),
                )
            if isinstance(exc, ServiceError):
                raise
            raise _conflict("Version build failed; activation was not applied.", type_="urn:schoolsync:error:build_failed")

        pub = _get_publication(conn, tenant, dataset, version)
        if pub is None:
            raise _conflict("Build completed but publication was not found.", type_="urn:schoolsync:error:not_built")
        return pub
    finally:
        conn.close()


def _numeric_meanings(schema: dict[str, Any]) -> list[str]:
    return [str(c["meaning"]) for c in schema.get("columns", []) if c.get("type") in NUMERIC_TYPES]


def _id_meanings(schema: dict[str, Any]) -> list[str]:
    return [str(c["meaning"]) for c in schema.get("columns", []) if c.get("part_of_id")]


def _common_numeric_meanings(old_schema: dict[str, Any], new_schema: dict[str, Any]) -> list[str]:
    old = set(_numeric_meanings(old_schema))
    return [m for m in _numeric_meanings(new_schema) if m in old]


def _missing_active_rows(conn: psycopg.Connection, *, tenant: str, active_job_id: str, candidate_job_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT a.source_file, a.source_row
        FROM build_clean_rows a
        LEFT JOIN build_clean_rows c
          ON c.tenant_id = a.tenant_id AND c.job_id = %s AND c.source_file = a.source_file AND c.source_row = a.source_row
        WHERE a.tenant_id = %s AND a.job_id = %s AND c.id IS NULL
        ORDER BY a.source_file, a.source_row
        LIMIT 10
        """,
        (candidate_job_id, tenant, active_job_id),
    ).fetchall()
    return [{"source_file": r[0], "source_row": int(r[1])} for r in rows]


def _rejected_loaded_rows(conn: psycopg.Connection, *, tenant: str, active_job_id: str, candidate_job_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT a.source_file, a.source_row
        FROM build_clean_rows a
        JOIN build_rejected_values r
          ON r.tenant_id = a.tenant_id AND r.job_id = %s AND r.source_file = a.source_file AND r.source_row = a.source_row
        WHERE a.tenant_id = %s AND a.job_id = %s
        ORDER BY a.source_file, a.source_row
        LIMIT 10
        """,
        (candidate_job_id, tenant, active_job_id),
    ).fetchall()
    return [{"source_file": r[0], "source_row": int(r[1])} for r in rows]


def _validate_numeric_totals_by_id(
    conn: psycopg.Connection,
    *,
    tenant: str,
    active_job_id: str,
    candidate_job_id: str,
    id_meanings: Sequence[str],
    numeric_meanings: Sequence[str],
) -> str | None:
    if not numeric_meanings:
        return None
    if not id_meanings:
        raise _conflict(
            "Activation refused: cannot validate numeric totals because the active schema has no declared ID columns.",
            type_="urn:schoolsync:error:activation_validation_failed",
        )

    # Group by declared ID meaning(s) over rows loaded by both builds (matched by source identity).
    # In the joined CTE, `a` and `c` are the values_json jsonb columns.
    id_parts_sql = ", ".join(["a -> %s"] * len(id_meanings))
    for meaning in numeric_meanings:
        params: list[Any] = []
        # joined CTE params
        params.extend([candidate_job_id, tenant, active_job_id])
        # id group key params
        params.extend(list(id_meanings))
        # sum/count params
        params.extend([meaning, meaning, meaning])  # a_sum
        params.extend([meaning, meaning, meaning])  # c_sum
        params.extend([meaning, meaning])           # a_n
        params.extend([meaning, meaning])           # c_n
        sql = f"""
        WITH joined AS (
          SELECT a.values_json AS a, c.values_json AS c
          FROM build_clean_rows a
          JOIN build_clean_rows c
            ON c.tenant_id = a.tenant_id AND c.job_id = %s AND c.source_file = a.source_file AND c.source_row = a.source_row
          WHERE a.tenant_id = %s AND a.job_id = %s
        ),
        grp AS (
          SELECT
            jsonb_build_array({id_parts_sql}) AS sid,
            COALESCE(sum((a ->> %s)::numeric) FILTER (WHERE (a ? %s) AND jsonb_typeof(a -> %s) = 'number'), 0) AS a_sum,
            COALESCE(sum((c ->> %s)::numeric) FILTER (WHERE (c ? %s) AND jsonb_typeof(c -> %s) = 'number'), 0) AS c_sum,
            count(*) FILTER (WHERE (a ? %s) AND jsonb_typeof(a -> %s) = 'number') AS a_n,
            count(*) FILTER (WHERE (c ? %s) AND jsonb_typeof(c -> %s) = 'number') AS c_n
          FROM joined
          GROUP BY sid
        )
        SELECT 1
        FROM grp
        WHERE a_sum <> c_sum OR a_n <> c_n
        LIMIT 1
        """
        row = conn.execute(sql, params).fetchone()
        if row is not None:
            return meaning
    return None


def _validate_activation(
    conn: psycopg.Connection,
    *,
    active_state: dict[str, Any],
    active_schema: dict[str, Any],
    candidate_schema: dict[str, Any],
    candidate_job_id: str,
) -> None:
    tenant = str(active_state["tenant_id"])
    dataset = str(active_state["dataset"])
    # Resolve the publication again under a share lock: the active version may
    # have been rebuilt since the activation state row was written, and its
    # artifacts must stay stable while validation runs.
    active_pub = _get_publication(
        conn, tenant, dataset, int(active_state["active_version"]), lock=True
    )
    if active_pub is None:
        raise _conflict(
            "Activation refused: the currently active version has no completed build.",
            type_="urn:schoolsync:error:activation_conflict",
        )
    active_job_id = str(active_pub["job_id"])

    rejected_loaded = _rejected_loaded_rows(conn, tenant=tenant, active_job_id=active_job_id, candidate_job_id=candidate_job_id)
    if rejected_loaded:
        sample = rejected_loaded[0]
        raise _conflict(
            "Activation refused: at least one row loaded by the active version is rejected by the new version "
            f"(example source_file={sample['source_file']}, source_row={sample['source_row']}).",
            type_="urn:schoolsync:error:activation_validation_failed",
        )

    missing = _missing_active_rows(conn, tenant=tenant, active_job_id=active_job_id, candidate_job_id=candidate_job_id)
    if missing:
        sample = missing[0]
        raise _conflict(
            "Activation refused: at least one row loaded by the active version is missing from the new version "
            f"(example source_file={sample['source_file']}, source_row={sample['source_row']}).",
            type_="urn:schoolsync:error:activation_validation_failed",
        )

    numeric_meanings = _common_numeric_meanings(active_schema, candidate_schema)
    id_meanings = _id_meanings(active_schema)
    mismatch = _validate_numeric_totals_by_id(
        conn,
        tenant=tenant,
        active_job_id=active_job_id,
        candidate_job_id=candidate_job_id,
        id_meanings=id_meanings,
        numeric_meanings=numeric_meanings,
    )
    if mismatch is not None:
        raise _conflict(
            f"Activation refused: numeric totals changed for meaning '{mismatch}'.",
            type_="urn:schoolsync:error:activation_validation_failed",
        )


def _upsert_active_state(conn: psycopg.Connection, *, tenant: str, dataset: str, version: int, job_id: str, schema_version_id: int) -> None:
    conn.execute(
        """
        INSERT INTO dataset_activation_state
            (tenant_id, dataset, active_version, active_job_id, schema_version_id, activated_at, updated_at)
        VALUES (%s, %s, %s, %s, %s, now(), now())
        ON CONFLICT (tenant_id, dataset) DO UPDATE
        SET active_version = EXCLUDED.active_version,
            active_job_id = EXCLUDED.active_job_id,
            schema_version_id = EXCLUDED.schema_version_id,
            activated_at = now(),
            updated_at = now()
        """,
        (tenant, dataset, version, job_id, schema_version_id),
    )


def _push_history(conn: psycopg.Connection, *, state: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO dataset_activation_history
            (tenant_id, dataset, version, job_id, schema_version_id, activated_at, deactivated_at)
        VALUES (%s, %s, %s, %s, %s, %s, now())
        """,
        (state["tenant_id"], state["dataset"], state["active_version"], state["active_job_id"], state["schema_version_id"], state.get("activated_at")),
    )


def activate_version(
    *,
    tenant: str,
    dataset: str,
    version: int,
    database_url: str,
    executor: ThreadPoolExecutor | None = None,
) -> dict[str, Any]:
    # Quick existence / no-op checks in a short-lived connection.
    check_conn = connect(database_url)
    try:
        with check_conn.transaction():
            schema = _load_version(check_conn, tenant, dataset, version)
            if schema is None:
                raise _dataset_or_version_not_found(check_conn, tenant, dataset)
            active = _get_active_state(check_conn, tenant, dataset, lock=False)
            if active is not None and int(active["active_version"]) == int(version):
                return {"dataset": dataset, "active_version": int(version)}
    finally:
        check_conn.close()

    # Build in background worker while request waits. Worker uses its own DB connection.
    # No activation pointer mutation happens here.
    def _build():
        return _ensure_completed_build(database_url, tenant=tenant, dataset=dataset, version=version)

    try:
        if executor is None:
            _build()
        else:
            future = executor.submit(_build)
            future.result()
    except ServiceError as exc:
        # Concurrent activation may race on build creation. If another worker/build
        # is already in progress, wait briefly for publication then continue to
        # validation/switch (idempotent). Do not switch pointer unless published.
        if exc.type_ != "urn:schoolsync:error:build_in_progress":
            raise
        deadline = time.monotonic() + 180
        published = None
        while time.monotonic() < deadline:
            check = connect(database_url)
            try:
                with check.transaction():
                    published = _get_publication(check, tenant, dataset, version)
                    if published is None:
                        failed = check.execute(
                            """
                            SELECT status FROM build_jobs
                            WHERE tenant_id=%s AND dataset=%s AND version=%s
                            ORDER BY created_at DESC LIMIT 1
                            """,
                            (tenant, dataset, version),
                        ).fetchone()
                        if failed and failed[0] == "failed":
                            raise _conflict("Version build failed; activation was not applied.", type_="urn:schoolsync:error:build_failed")
            finally:
                check.close()
            if published is not None:
                break
            time.sleep(0.1)
        if published is None:
            raise

    # Validate and switch atomically in a dedicated transaction.
    switch_conn = connect(database_url)
    try:
        with switch_conn.transaction():
            _lock_dataset(switch_conn, tenant, dataset)
            current_schema = _load_version(switch_conn, tenant, dataset, version)
            if current_schema is None:
                raise _dataset_or_version_not_found(switch_conn, tenant, dataset)

            pub = _get_publication(switch_conn, tenant, dataset, version, lock=True)
            if pub is None:
                raise _conflict("Version build is not published; activation was not applied.", type_="urn:schoolsync:error:not_built")
            candidate_job_id = str(pub["job_id"])
            candidate_schema_version_id = int(pub["schema_version_id"])

            active = _get_active_state(switch_conn, tenant, dataset, lock=True)
            if active is not None and int(active["active_version"]) == int(version):
                return {"dataset": dataset, "active_version": int(version)}

            if active is not None:
                old_schema = _load_version(switch_conn, tenant, dataset, int(active["active_version"]))
                if old_schema is None:
                    raise _conflict("Current active version metadata is missing.", type_="urn:schoolsync:error:activation_conflict")
                _validate_activation(
                    switch_conn,
                    active_state=active,
                    active_schema=old_schema,
                    candidate_schema=current_schema,
                    candidate_job_id=candidate_job_id,
                )
                _push_history(switch_conn, state=active)

            _upsert_active_state(
                switch_conn,
                tenant=tenant,
                dataset=dataset,
                version=version,
                job_id=candidate_job_id,
                schema_version_id=candidate_schema_version_id,
            )
        return {"dataset": dataset, "active_version": int(version)}
    finally:
        switch_conn.close()


def rollback_version(database_url: str, *, tenant: str, dataset: str, version: int) -> dict[str, Any]:
    conn = connect(database_url)
    try:
        with conn.transaction():
            _lock_dataset(conn, tenant, dataset)
            schema = _load_version(conn, tenant, dataset, version)
            if schema is None:
                raise _dataset_or_version_not_found(conn, tenant, dataset)

            active = _get_active_state(conn, tenant, dataset, lock=True)
            if active is None or int(active["active_version"]) != int(version):
                raise _conflict(
                    "Rollback refused: the requested version is not the active version.",
                    type_="urn:schoolsync:error:rollback_conflict",
                )

            prev = conn.execute(
                """
                SELECT id, version, job_id, schema_version_id, activated_at
                FROM dataset_activation_history
                WHERE tenant_id = %s AND dataset = %s
                ORDER BY id DESC
                LIMIT 1
                FOR UPDATE
                """,
                (tenant, dataset),
            ).fetchone()
            if prev is None:
                raise _conflict(
                    "Rollback refused: there is no previous active version.",
                    type_="urn:schoolsync:error:rollback_conflict",
                )

            prev_id = int(prev[0])
            prev_version = int(prev[1])
            prev_activated_at = prev[4]

            prev_schema = _load_version(conn, tenant, dataset, prev_version)
            if prev_schema is None:
                raise _conflict(
                    "Rollback refused: previous active version metadata is missing.",
                    type_="urn:schoolsync:error:rollback_conflict",
                )
            pub = _get_publication(conn, tenant, dataset, prev_version, lock=True)
            if pub is None:
                raise _conflict(
                    "Rollback refused: previous active version has no completed build.",
                    type_="urn:schoolsync:error:rollback_conflict",
                )
            prev_job_id = str(pub["job_id"])
            prev_schema_version_id = int(pub["schema_version_id"])

            _upsert_active_state(
                conn,
                tenant=tenant,
                dataset=dataset,
                version=prev_version,
                job_id=prev_job_id,
                schema_version_id=prev_schema_version_id,
            )
            if prev_activated_at is not None:
                conn.execute(
                    "UPDATE dataset_activation_state SET activated_at = %s, updated_at = now() WHERE tenant_id = %s AND dataset = %s",
                    (prev_activated_at, tenant, dataset),
                )
            conn.execute("DELETE FROM dataset_activation_history WHERE id = %s", (prev_id,))
        return {"dataset": dataset, "active_version": prev_version}
    finally:
        conn.close()

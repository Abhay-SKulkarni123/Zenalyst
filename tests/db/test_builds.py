from __future__ import annotations

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.db.migrate import apply_migrations
from app.domain import build_service
from app.domain.build_service import (
    ServiceError,
    create_build_job,
    get_job,
    get_rejected_page,
    get_rows_page,
    process_build_job,
)
from app.domain.schema_diff import normalize_columns

TENANT = "green_valley"
DATASET = "students"


def _columns():
    return [
        {
            "source_name": "Code",
            "meaning": "student_id",
            "type": "text",
            "can_be_empty": False,
            "part_of_id": True,
            "empty_values": [],
        },
        {
            "source_name": "Name",
            "meaning": "student_name",
            "type": "text",
            "can_be_empty": False,
            "part_of_id": False,
            "empty_values": [],
        },
    ]


def _insert_raw(conn, rows, *, tenant=TENANT, dataset=DATASET):
    for source_file, source_row, row_data in rows:
        conn.execute(
            """
            INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (tenant, dataset, source_file, source_row, Jsonb(row_data)),
        )


def _create_version(conn, columns, *, tenant=TENANT, dataset=DATASET, version=1) -> int:
    row = conn.execute(
        """
        INSERT INTO dataset_schema_versions (tenant_id, dataset, version, change_type)
        VALUES (%s, %s, %s, %s)
        RETURNING id
        """,
        (tenant, dataset, version, "first_version"),
    ).fetchone()
    version_id = int(row[0])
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
    return version


def _seed(conn, rows, columns=None, *, tenant=TENANT, dataset=DATASET):
    _insert_raw(conn, rows, tenant=tenant, dataset=dataset)
    return _create_version(conn, columns or _columns(), tenant=tenant, dataset=dataset)


def _create_job(db_url, *, tenant=TENANT, dataset=DATASET, version=1) -> str:
    with psycopg.connect(db_url) as conn:
        with conn.transaction():
            return create_build_job(conn, tenant=tenant, dataset=dataset, version=version)


def _run_build(db_url, *, tenant=TENANT, dataset=DATASET, version=1):
    job_id = _create_job(db_url, tenant=tenant, dataset=dataset, version=version)
    process_build_job(db_url, job_id)
    with psycopg.connect(db_url) as conn:
        return job_id, get_job(conn, tenant=tenant, job_id=job_id)


def test_migration_003_creates_build_tables_and_constraints(clean_db):
    applied = apply_migrations(clean_db)
    assert "003_build_lifecycle.sql" in [m.filename for m in applied]

    with psycopg.connect(clean_db) as conn:
        for table in (
            "build_jobs",
            "build_publications",
            "build_clean_rows",
            "build_rejected_values",
        ):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()[0] is not None

    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            version_id = _create_version(conn, _columns(), tenant="t", dataset="d")

    with pytest.raises(psycopg.errors.CheckViolation):
        with psycopg.connect(clean_db) as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO build_jobs
                        (job_id, tenant_id, dataset, schema_version_id, version, status)
                    VALUES ('x', 't', 'd', %s, 1, 'bogus')
                    """,
                    (version_id,),
                )

    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO build_jobs (job_id, tenant_id, dataset, schema_version_id, version, status)
                VALUES ('valid-job', 't', 'd', %s, 1, 'queued')
                """,
                (version_id,),
            )
    with pytest.raises(psycopg.errors.CheckViolation):
        with psycopg.connect(clean_db) as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO build_rejected_values
                        (job_id, tenant_id, dataset, schema_version_id, source_file, source_row, reason)
                    VALUES ('valid-job', 't', 'd', %s, 'f.csv', 1, 'bogus_reason')
                    """,
                    (version_id,),
                )


def test_job_creation_is_idempotent_for_an_active_target(clean_db):
    apply_migrations(clean_db)
    rows = [("f.csv", 1, {"Code": "A1", "Name": "Ada"})]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, rows)
        with conn.transaction():
            first = create_build_job(conn, tenant=TENANT, dataset=DATASET, version=1)
            again = create_build_job(conn, tenant=TENANT, dataset=DATASET, version=1)
            job = get_job(conn, tenant=TENANT, job_id=first)

    assert first == again
    assert job["status"] == "queued"
    assert job["rows_received"] is None
    assert job["rows_loaded"] is None
    assert job["rows_rejected"] is None
    assert job["error"] is None


def test_build_persists_typed_rows_and_every_rejection(clean_db):
    apply_migrations(clean_db)
    columns = [
        {
            "source_name": "Code",
            "meaning": "student_id",
            "type": "text",
            "can_be_empty": False,
            "part_of_id": True,
            "empty_values": [],
        },
        {
            "source_name": "Marks",
            "meaning": "marks",
            "type": "integer",
            "can_be_empty": True,
            "part_of_id": False,
            "empty_values": ["AB"],
        },
        {
            "source_name": "Present",
            "meaning": "attendance_status",
            "type": "boolean",
            "can_be_empty": False,
            "part_of_id": False,
            "empty_values": [],
        },
        {
            "source_name": "Date",
            "meaning": "date",
            "type": "date",
            "format": "DD/MM/YYYY",
            "can_be_empty": False,
            "part_of_id": False,
            "empty_values": [],
        },
        {
            "source_name": "Note",
            "meaning": "remarks",
            "type": "text",
            "can_be_empty": True,
            "part_of_id": False,
            "empty_values": ["N/A"],
        },
    ]
    rows = [
        ("f.csv", 1, {"Code": " A1 ", "Marks": "10", "Present": "yes", "Date": "05/07/2026", "Note": "N/A"}),
        ("f.csv", 2, {"Code": "A2", "Marks": "x", "Present": "no", "Date": "06/07/2026", "Note": "ok"}),
        ("f.csv", 3, {"Code": "", "Marks": "11", "Present": "yes", "Date": "07/07/2026", "Note": "ok"}),
        ("f.csv", 4, {"Code": "A1", "Marks": "12", "Present": "no", "Date": "08/07/2026", "Note": "ok"}),
        ("f.csv", 5, {"Code": "A3", "Marks": "AB", "Present": "yes", "Date": "bad", "Note": "ok"}),
    ]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, rows, columns)

    _job_id, job = _run_build(clean_db)
    assert job["status"] == "succeeded"
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (5, 1, 4)
    assert job["rows_received"] == job["rows_loaded"] + job["rows_rejected"]

    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
        rejected = get_rejected_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)

    assert page["dataset"] == DATASET and page["version"] == 1
    assert page["next_cursor"] is None
    assert [(r["source_file"], r["source_row"]) for r in page["rows"]] == [("f.csv", 1)]
    assert page["rows"][0] == {
        "source_file": "f.csv",
        "source_row": 1,
        "student_id": "A1",
        "marks": 10,
        "attendance_status": True,
        "date": "2026-07-05",
        "remarks": None,
    }

    assert [(r["source_row"], r["column"], r["value"], r["reason"]) for r in rejected["items"]] == [
        (2, "Marks", "x", "cannot_convert"),
        (3, "Code", "", "empty_not_allowed"),
        (4, None, None, "duplicate_id"),
        (5, "Date", "bad", "cannot_convert"),
    ]


def test_duplicate_id_keeps_lowest_source_file_then_row(clean_db):
    apply_migrations(clean_db)
    rows = [
        ("b.csv", 1, {"Code": "DUP", "Name": "Later file"}),
        ("a.csv", 9, {"Code": "DUP", "Name": "Later row"}),
        ("a.csv", 2, {"Code": "DUP", "Name": "Winner"}),
    ]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, rows)

    _job_id, job = _run_build(clean_db)
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (3, 1, 2)

    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)
        rejected = get_rejected_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)

    assert page["rows"][0]["student_name"] == "Winner"
    assert [(r["source_file"], r["source_row"], r["reason"]) for r in rejected["items"]] == [
        ("a.csv", 9, "duplicate_id"),
        ("b.csv", 1, "duplicate_id"),
    ]


def test_missing_optional_column_builds_as_null(clean_db):
    apply_migrations(clean_db)
    columns = _columns() + [
        {
            "source_name": "House",
            "meaning": "house",
            "type": "text",
            "can_be_empty": True,
            "part_of_id": False,
            "empty_values": [],
        }
    ]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, [("f.csv", 1, {"Code": "A1", "Name": "Ada"})], columns)

    _job_id, job = _run_build(clean_db)
    assert job["status"] == "succeeded"
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=10, cursor=None)
        rejected = get_rejected_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=10, cursor=None)

    assert page["rows"][0]["house"] is None
    assert rejected["items"] == []


def test_rows_and_rejections_are_ordered_and_cursor_paginated(clean_db):
    apply_migrations(clean_db)
    rows = [
        ("b.csv", 2, {"Code": "B2", "Name": "B two"}),
        ("a.csv", 3, {"Code": "A3", "Name": "A three"}),
        ("b.csv", 1, {"Code": "B1", "Name": "B one"}),
        ("a.csv", 1, {"Code": "A1", "Name": "A one"}),
        ("a.csv", 2, {"Code": "", "Name": ""}),
        ("b.csv", 3, {"Code": "A1", "Name": "duplicate"}),
    ]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, rows)

    _job_id, job = _run_build(clean_db)
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (6, 4, 2)

    with psycopg.connect(clean_db) as conn:
        seen, cursor = [], None
        while True:
            page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=2, cursor=cursor)
            seen.extend((r["source_file"], r["source_row"]) for r in page["rows"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        seen_rejected, cursor = [], None
        while True:
            page = get_rejected_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=1, cursor=cursor)
            seen_rejected.extend((r["source_file"], r["source_row"], r["column"]) for r in page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                break

    assert seen == [("a.csv", 1), ("a.csv", 3), ("b.csv", 1), ("b.csv", 2)]
    assert seen_rejected == [("a.csv", 2, "Code"), ("a.csv", 2, "Name"), ("b.csv", 3, None)]

    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as exc:
            get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=10, cursor="not-a-cursor")
    assert exc.value.status_code == 422
    assert exc.value.type_.endswith("invalid_cursor")


def test_rebuild_replaces_artifacts_without_duplication(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, [("f.csv", 1, {"Code": "A1", "Name": "Ada"}), ("f.csv", 2, {"Code": "A2", "Name": "Bob"})])

    first_job, first = _run_build(clean_db)
    assert first["status"] == "succeeded"

    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, [("g.csv", 1, {"Code": "A1", "Name": "Duplicate"})])

    second_job, second = _run_build(clean_db)
    assert second_job != first_job
    assert (second["rows_received"], second["rows_loaded"], second["rows_rejected"]) == (3, 2, 1)

    with psycopg.connect(clean_db) as conn:
        counts = conn.execute(
            """
            SELECT job_id, count(*) FROM build_clean_rows GROUP BY job_id ORDER BY job_id
            """
        ).fetchall()
        rejected_counts = conn.execute(
            "SELECT job_id, count(*) FROM build_rejected_values GROUP BY job_id ORDER BY job_id"
        ).fetchall()
        publication = conn.execute(
            "SELECT job_id FROM build_publications WHERE tenant_id=%s AND dataset=%s AND version=1",
            (TENANT, DATASET),
        ).fetchone()
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)

    assert counts == [(second_job, 2)]
    assert rejected_counts == [(second_job, 1)]
    assert publication[0] == second_job
    assert len(page["rows"]) == 2


def test_previous_build_stays_visible_until_rebuild_succeeds(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, [("f.csv", 1, {"Code": "A1", "Name": "Ada"})])

    first_job, _first = _run_build(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, [("g.csv", 1, {"Code": "A2", "Name": "Bob"})])
        second_job = create_build_job(conn, tenant=TENANT, dataset=DATASET, version=1)

        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)
        publication = conn.execute(
            "SELECT job_id FROM build_publications WHERE tenant_id=%s AND dataset=%s AND version=1",
            (TENANT, DATASET),
        ).fetchone()

    assert second_job != first_job
    assert publication[0] == first_job
    assert [r["student_id"] for r in page["rows"]] == ["A1"]


def test_failed_build_rolls_back_and_keeps_previous_publication(clean_db, monkeypatch):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, [("f.csv", 1, {"Code": "A1", "Name": "Ada"})])

    first_job, _first = _run_build(clean_db)

    def explode(rows, columns):
        raise RuntimeError("SECRET-DETAIL must never reach a client")

    monkeypatch.setattr(build_service, "transform_rows", explode)
    job_id, job = _run_build(clean_db)

    assert job["status"] == "failed"
    assert job["error"] == "The build could not be completed."
    assert "SECRET-DETAIL" not in (job["error"] or "")
    with psycopg.connect(clean_db) as conn:
        assert conn.execute(
            "SELECT job_id FROM build_publications WHERE tenant_id=%s AND dataset=%s AND version=1",
            (TENANT, DATASET),
        ).fetchone()[0] == first_job
        assert conn.execute("SELECT count(*) FROM build_clean_rows WHERE job_id=%s", (job_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM build_rejected_values WHERE job_id=%s", (job_id,)).fetchone()[0] == 0
        rows = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)["rows"]
    assert [r["student_id"] for r in rows] == ["A1"]


def test_job_status_running_is_observable_during_processing(clean_db, monkeypatch):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, [("f.csv", 1, {"Code": "A1", "Name": "Ada"})])

    job_id = _create_job(clean_db)
    observed = {}
    real_transform = build_service.transform_rows

    def inspecting_transform(rows, columns):
        with psycopg.connect(clean_db) as conn:
            observed["status"] = conn.execute(
                "SELECT status FROM build_jobs WHERE job_id=%s", (job_id,)
            ).fetchone()[0]
        return real_transform(rows, columns)

    monkeypatch.setattr(build_service, "transform_rows", inspecting_transform)
    process_build_job(clean_db, job_id)

    assert observed["status"] == "running"
    with psycopg.connect(clean_db) as conn:
        assert get_job(conn, tenant=TENANT, job_id=job_id)["status"] == "succeeded"


def test_jobs_and_reads_are_tenant_isolated(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, [("f.csv", 1, {"Code": "A1", "Name": "Ada"})])
            _seed(
                conn,
                [("s.csv", 1, {"Code": "S1", "Name": "Sun"})],
                tenant="sunrise",
                dataset=DATASET,
            )

    job_id, _job = _run_build(clean_db)

    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as exc:
            get_job(conn, tenant="sunrise", job_id=job_id)
        assert exc.value.status_code == 404

        with pytest.raises(ServiceError) as unbuilt:
            get_rows_page(conn, tenant="sunrise", dataset=DATASET, version=1, limit=10, cursor=None)
        assert unbuilt.value.status_code == 409
        assert unbuilt.value.type_.endswith("not_built")

        with pytest.raises(ServiceError) as unbuilt_default:
            get_rows_page(conn, tenant="sunrise", dataset=DATASET, version=None, limit=10, cursor=None)
        assert unbuilt_default.value.status_code == 409
        assert unbuilt_default.value.type_.endswith("not_built")

    _run_build(clean_db, tenant="sunrise")
    with psycopg.connect(clean_db) as conn:
        green_page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=10, cursor=None)
        sunrise_page = get_rows_page(conn, tenant="sunrise", dataset=DATASET, version=1, limit=10, cursor=None)

    assert [r["student_id"] for r in green_page["rows"]] == ["A1"]
    assert [r["student_id"] for r in sunrise_page["rows"]] == ["S1"]


def test_unknown_version_and_unknown_job_are_not_found(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed(conn, [("f.csv", 1, {"Code": "A1", "Name": "Ada"})])

    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            with pytest.raises(ServiceError) as version_error:
                create_build_job(conn, tenant=TENANT, dataset=DATASET, version=99)
        assert version_error.value.status_code == 404

        with pytest.raises(ServiceError) as job_error:
            get_job(conn, tenant=TENANT, job_id="does-not-exist")
        assert job_error.value.status_code == 404

        with pytest.raises(ServiceError) as dataset_error:
            get_rows_page(conn, tenant=TENANT, dataset="missing", version=None, limit=10, cursor=None)
        assert dataset_error.value.status_code == 404

def test_rows_read_previous_completed_build_while_new_build_running(clean_db, monkeypatch):
    """Readers must see the previous complete build while a new build is running."""
    import threading

    apply_migrations(clean_db)
    raw_rows = [("s.csv", 1, {"Code": "001", "Name": "Ada"}), ("s.csv", 2, {"Code": "002", "Name": "Bob"})]
    with psycopg.connect(clean_db) as conn:
        _insert_raw(conn, raw_rows)
        v1 = _create_version(conn, _columns())
        conn.commit()

    # Build v1 to completion
    with psycopg.connect(clean_db) as conn:
        v1_job = create_build_job(conn, tenant=TENANT, dataset=DATASET, version=v1)
        conn.commit()
    process_build_job(clean_db, v1_job)
    with psycopg.connect(clean_db) as conn:
        before = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=10, cursor=None)
    assert len(before["rows"]) == 2
    assert [r["student_id"] for r in before["rows"]] == ["001", "002"]

    # Prepare v2 with different data
    with psycopg.connect(clean_db) as conn:
        conn.execute("DELETE FROM raw_records WHERE tenant_id=%s AND dataset=%s", (TENANT, DATASET))
        _insert_raw(conn, [("s.csv", 1, {"Code": "010", "Name": "Zed"}), ("s.csv", 2, {"Code": "011", "Name": "Yin"}), ("s.csv", 3, {"Code": "012", "Name": "Xia"})])
        v2 = _create_version(conn, _columns(), version=2)
        conn.commit()

    publish_started = threading.Event()
    allow_publish = threading.Event()
    real_publish = build_service._publish

    def paused_publish(conn, **kwargs):
        publish_started.set()
        assert allow_publish.wait(timeout=10), "publish was not released"
        return real_publish(conn, **kwargs)

    monkeypatch.setattr(build_service, "_publish", paused_publish)

    with psycopg.connect(clean_db) as conn:
        v2_job = create_build_job(conn, tenant=TENANT, dataset=DATASET, version=v2)
        conn.commit()

    t = threading.Thread(target=process_build_job, args=(clean_db, v2_job))
    t.start()
    assert publish_started.wait(timeout=10)

    # While v2 is running (staged but not published), readers must still see v1.
    with psycopg.connect(clean_db) as conn:
        during = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=10, cursor=None)
        assert during["version"] == 1
        assert len(during["rows"]) == 2
        assert [r["student_id"] for r in during["rows"]] == ["001", "002"]
        # requesting v2 explicitly is not-built until publish completes
        with pytest.raises(ServiceError) as exc:
            get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=2, limit=10, cursor=None)
    assert exc.value.status_code == 409

    allow_publish.set()
    t.join(timeout=10)
    assert not t.is_alive()

    with psycopg.connect(clean_db) as conn:
        after = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=2, limit=10, cursor=None)
        assert len(after["rows"]) == 3
        assert [r["student_id"] for r in after["rows"]] == ["010", "011", "012"]

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from app.db.migrate import apply_migrations
from app.domain.suggestions_service import (
    ServiceError,
    approve_suggestion,
    create_suggestion,
    get_suggestion,
)


def _insert_raw(conn, tenant="green_valley", dataset="students", rows=None):
    rows = rows or [
        ("f.csv", 1, {"Roll_No": "0001", "Name": "Ada"}),
        ("f.csv", 2, {"Roll_No": "0002", "Name": "Bob"}),
    ]
    for source_file, source_row, row_data in rows:
        conn.execute(
            """
            INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)
            VALUES (%s, %s, %s, %s, %s::jsonb)
            """,
            (tenant, dataset, source_file, source_row, json.dumps(row_data)),
        )


def _suggestion(columns, dataset="students"):
    return {"tenant_id": "green_valley", "dataset": dataset, "columns": columns}


def _cols_text_id():
    return [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "Name", "meaning": "student_name", "type": "text", "can_be_empty": False, "part_of_id": False, "empty_values": []},
    ]


def test_migration_002_applies(clean_db):
    applied = apply_migrations(clean_db)
    filenames = [m.filename for m in applied]
    assert "001_foundational_schema.sql" in filenames
    assert "002_schema_suggestions.sql" in filenames
    with psycopg.connect(clean_db) as conn:
        assert conn.execute("SELECT to_regclass('public.schema_suggestions')").fetchone()[0] is not None
        assert conn.execute("SELECT to_regclass('public.schema_suggestion_checks')").fetchone()[0] is not None


def test_suggestion_persists_checks_and_version(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn)
        with conn.transaction():
            res = create_suggestion(conn, tenant="green_valley", payload=_suggestion(_cols_text_id()))
        assert res["decision"] == "approved"
        assert res["version"] == 1
        assert res["change_type"] == "first_version"
        assert res["suggestion_id"]

        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM schema_suggestions")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM schema_suggestion_checks WHERE suggestion_id=%s", (res["suggestion_id"],))
            assert cur.fetchone()[0] > 0
            cur.execute("SELECT version, change_type FROM dataset_schema_versions WHERE tenant_id='green_valley' AND dataset='students'")
            assert cur.fetchall() == [(1, "first_version")]
            cur.execute("SELECT source_name, ordinal FROM dataset_schema_columns ORDER BY ordinal")
            assert cur.fetchall() == [("Roll_No", 1), ("Name", 2)]


def test_identical_schema_reuses_version(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn)
        with conn.transaction():
            a = create_suggestion(conn, tenant="green_valley", payload=_suggestion(_cols_text_id()))
        with conn.transaction():
            b = create_suggestion(conn, tenant="green_valley", payload=_suggestion(_cols_text_id()))
        assert a["decision"] == b["decision"] == "approved"
        assert a["version"] == b["version"] == 1
        assert b["change_type"] is None
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM dataset_schema_versions")
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM schema_suggestions")
            assert cur.fetchone()[0] == 2


def test_version_numbering_and_change_types(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, rows=[
                ("f.csv", 1, {"Roll_No": "0001", "Name": "Ada", "Extra": "X"}),
                ("f.csv", 2, {"Roll_No": "0002", "Name": "Bob", "Extra": "Y"}),
            ])
        with conn.transaction():
            v1 = create_suggestion(conn, tenant="green_valley", payload=_suggestion(_cols_text_id()))
        cols2 = _cols_text_id() + [{"source_name": "Extra", "meaning": "other", "type": "text", "can_be_empty": True, "part_of_id": False, "empty_values": []}]
        with conn.transaction():
            v2 = create_suggestion(conn, tenant="green_valley", payload=_suggestion(cols2))
        assert (v1["version"], v1["change_type"]) == (1, "first_version")
        assert (v2["version"], v2["change_type"]) == (2, "column_added")


def test_approve_persists_version_and_updates_suggestion(clean_db):
    apply_migrations(clean_db)
    cols = [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "integer", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "Name", "meaning": "student_name", "type": "text", "can_be_empty": False, "part_of_id": False, "empty_values": []},
    ]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn)
        with conn.transaction():
            res = create_suggestion(conn, tenant="green_valley", payload=_suggestion(cols))
        assert res["decision"] == "needs_review"
        assert res["version"] is None
        with conn.transaction():
            approved = approve_suggestion(conn, tenant="green_valley", suggestion_id=res["suggestion_id"], payload={"columns": [{"source_name": "Roll_No", "type": "text"}]})
        assert approved["decision"] == "approved"
        assert approved["version"] == 1
        got = get_suggestion(conn, tenant="green_valley", suggestion_id=res["suggestion_id"])
        assert got["decision"] == "approved"
        assert got["version"] == 1


def test_failed_approval_does_not_save_version(clean_db):
    apply_migrations(clean_db)
    cols = [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "integer", "can_be_empty": False, "part_of_id": True, "empty_values": []},
    ]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, rows=[("f.csv", 1, {"Roll_No": "A1"}), ("f.csv", 2, {"Roll_No": "A2"})])
        with conn.transaction():
            res = create_suggestion(conn, tenant="green_valley", payload=_suggestion(cols))
        assert res["decision"] == "needs_review"
        with pytest.raises(ServiceError) as exc:
            with conn.transaction():
                approve_suggestion(conn, tenant="green_valley", suggestion_id=res["suggestion_id"], payload={})
        assert exc.value.status_code == 409
        assert exc.value.result is not None
        # no version saved
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM dataset_schema_versions")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT decision, schema_version_id FROM schema_suggestions WHERE id=%s", (res["suggestion_id"],))
            row = cur.fetchone()
            assert row[0] == "needs_review"
            assert row[1] is None


def test_concurrent_approvals_create_one_version(clean_db):
    apply_migrations(clean_db)
    cols = [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "integer", "can_be_empty": False, "part_of_id": True, "empty_values": []},
    ]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn)
        with conn.transaction():
            # Leading zeros are a judgement failure: needs_review, but data checks pass.
            res = create_suggestion(conn, tenant="green_valley", payload=_suggestion(cols))
        assert res["decision"] == "needs_review"
        sid = res["suggestion_id"]

    def approve():
        with psycopg.connect(clean_db) as conn:
            with conn.transaction():
                return approve_suggestion(
                    conn,
                    tenant="green_valley",
                    suggestion_id=sid,
                    payload={"columns": [{"source_name": "Roll_No", "type": "text"}]},
                )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(approve) for _ in range(2)]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(("ok", future.result()["version"]))
            except ServiceError as exc:
                outcomes.append(("conflict", exc.status_code, exc.type_))

    assert sum(outcome[0] == "ok" for outcome in outcomes) == 1
    assert sum(outcome[0] == "conflict" for outcome in outcomes) == 1
    with psycopg.connect(clean_db) as conn:
        assert conn.execute("SELECT count(*) FROM dataset_schema_versions").fetchone()[0] == 1
        assert conn.execute(
            "SELECT decision, schema_version_id FROM schema_suggestions WHERE id = %s", (sid,)
        ).fetchone() == ("approved", 1)


def test_cross_tenant_get_not_found(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn)
        with conn.transaction():
            res = create_suggestion(conn, tenant="green_valley", payload=_suggestion(_cols_text_id()))
        with pytest.raises(ServiceError) as exc:
            get_suggestion(conn, tenant="sunrise", suggestion_id=res["suggestion_id"])
        assert exc.value.status_code == 404

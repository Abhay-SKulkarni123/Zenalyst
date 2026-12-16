from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.connection import connect
from app.db.migrate import apply_migrations
from app.domain.build_service import create_build_job, process_build_job
from app.domain.schema_diff import normalize_columns
from app.main import create_app
from psycopg.types.json import Jsonb

GV = "green_valley"
SR = "sunrise"
PROBLEM = "application/problem+json"


@pytest.fixture()
def client(clean_db, tmp_path):
    apply_migrations(clean_db)
    keys_path = tmp_path / "tenants.json"
    keys_path.write_text(json.dumps({"gv_key": GV, "sr_key": SR}), encoding="utf-8")
    settings = Settings(
        database_url=clean_db,
        test_database_url=clean_db,
        base_url="http://test",
        tenant_keys_file=str(keys_path),
    )
    with TestClient(create_app(settings), raise_server_exceptions=False) as test_client:
        yield test_client


def _auth(tenant=GV):
    return {"X-Api-Key": "gv_key" if tenant == GV else "sr_key"}


def _id_col(source: str, meaning: str = "student_id", typ: str = "text") -> dict:
    return {"source_name": source, "meaning": meaning, "type": typ, "can_be_empty": False, "part_of_id": True, "empty_values": []}


def _val_col(source: str, meaning: str, typ: str = "text") -> dict:
    return {"source_name": source, "meaning": meaning, "type": typ, "can_be_empty": True, "part_of_id": False, "empty_values": []}


def _create_version(db_url, *, tenant, dataset, version, columns):
    with connect(db_url) as conn:
        row = conn.execute(
            """
            INSERT INTO dataset_schema_versions (tenant_id, dataset, version, change_type)
            VALUES (%s, %s, %s, 'first_version') RETURNING id
            """,
            (tenant, dataset, version),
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


def _insert_raw(db_url, *, tenant, dataset, rows):
    with connect(db_url) as conn:
        for source_file, source_row, row_data in rows:
            conn.execute(
                """
                INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (tenant, dataset, source_file, source_row, Jsonb(row_data)),
            )


def _build(db_url, *, tenant, dataset, version):
    with connect(db_url) as conn:
        job_id = create_build_job(conn, tenant=tenant, dataset=dataset, version=version)
        conn.commit()
    process_build_job(db_url, job_id)


def _seed_built(db_url, *, tenant, dataset, version, columns, rows):
    _insert_raw(db_url, tenant=tenant, dataset=dataset, rows=rows)
    _create_version(db_url, tenant=tenant, dataset=dataset, version=version, columns=columns)
    _build(db_url, tenant=tenant, dataset=dataset, version=version)


def test_join_check_happy_path_contract(client, clean_db):
    _seed_built(clean_db, tenant=GV, dataset="marks", version=1, columns=[_id_col("Row", "other"), _val_col("SID", "student_id"), _val_col("Score", "marks", "integer")], rows=[("m.csv", 1, {"Row": "r1", "SID": "S1", "Score": "10"}), ("m.csv", 2, {"Row": "r2", "SID": "S1", "Score": "20"})])
    _seed_built(clean_db, tenant=GV, dataset="students", version=1, columns=[_id_col("SID"), _val_col("Name", "student_name")], rows=[("s.csv", 1, {"SID": "S1", "Name": "A"})])

    r = client.post(
        "/v1/tenants/green_valley/joins/check",
        headers=_auth(),
        json={"left": {"dataset": "marks", "column": "student_id"}, "right": {"dataset": "students", "column": "student_id"}},
    )
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"left_rows", "right_rows", "left_unique", "right_unique", "match_rate", "kind", "double_counts", "decision"}
    assert body["left_rows"] == 2
    assert body["right_rows"] == 1
    assert body["left_unique"] is False
    assert body["right_unique"] is True
    assert body["match_rate"] == pytest.approx(1.0)
    assert body["kind"] == "many_to_one"
    assert body["double_counts"] is False
    assert body["decision"] == "safe"


def test_join_check_uses_requested_version(client, clean_db):
    _seed_built(clean_db, tenant=GV, dataset="left", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "S1"})])
    _seed_built(clean_db, tenant=GV, dataset="right", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "S1"})])
    # version 2 exists but is not built; requesting it must not fall back to v1
    _create_version(clean_db, tenant=GV, dataset="right", version=2, columns=[_id_col("SID")])

    ok = client.post(
        "/v1/tenants/green_valley/joins/check",
        headers=_auth(),
        json={"left": {"dataset": "left", "column": "student_id", "version": 1}, "right": {"dataset": "right", "column": "student_id", "version": 1}},
    )
    assert ok.status_code == 200
    assert ok.json()["match_rate"] == pytest.approx(1.0)

    unbuilt_v2 = client.post(
        "/v1/tenants/green_valley/joins/check",
        headers=_auth(),
        json={"left": {"dataset": "left", "column": "student_id", "version": 1}, "right": {"dataset": "right", "column": "student_id", "version": 2}},
    )
    assert unbuilt_v2.status_code == 409
    assert unbuilt_v2.headers["content-type"].startswith(PROBLEM)
    assert unbuilt_v2.json()["type"] == "urn:schoolsync:error:not_built"


def test_join_check_validation_and_not_built_errors(client, clean_db):
    _seed_built(clean_db, tenant=GV, dataset="built", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "1"})])
    _insert_raw(clean_db, tenant=GV, dataset="unbuilt", rows=[("a.csv", 1, {"SID": "1"})])
    _create_version(clean_db, tenant=GV, dataset="unbuilt", version=1, columns=[_id_col("SID")])

    missing_col = client.post("/v1/tenants/green_valley/joins/check", headers=_auth(), json={"left": {"dataset": "built", "column": "nope"}, "right": {"dataset": "built", "column": "student_id"}})
    assert missing_col.status_code == 422
    assert missing_col.headers["content-type"].startswith(PROBLEM)

    bad_type = client.post("/v1/tenants/green_valley/joins/check", headers=_auth(), json={"left": {"dataset": "built"}, "right": {"dataset": "built", "column": "student_id"}})
    assert bad_type.status_code == 422

    mismatch = client.post("/v1/tenants/green_valley/joins/check", headers=_auth(), json={"left": "x", "right": {"dataset": "built", "column": "student_id"}})
    assert mismatch.status_code == 422

    unbuilt = client.post("/v1/tenants/green_valley/joins/check", headers=_auth(), json={"left": {"dataset": "built", "column": "student_id"}, "right": {"dataset": "unbuilt", "column": "student_id"}})
    assert unbuilt.status_code == 409
    assert unbuilt.json()["type"] == "urn:schoolsync:error:not_built"


def test_join_check_auth_and_tenant_isolation(client, clean_db):
    _seed_built(clean_db, tenant=GV, dataset="students", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "1"})])

    payload = {"left": {"dataset": "students", "column": "student_id"}, "right": {"dataset": "students", "column": "student_id"}}

    missing = client.post("/v1/tenants/green_valley/joins/check", json=payload)
    assert missing.status_code == 401
    assert missing.headers["content-type"].startswith(PROBLEM)

    unknown = client.post("/v1/tenants/green_valley/joins/check", headers={"X-Api-Key": "bad"}, json=payload)
    assert unknown.status_code == 401

    cross = client.post("/v1/tenants/green_valley/joins/check", headers=_auth(SR), json=payload)
    assert cross.status_code == 404
    assert cross.headers["content-type"].startswith(PROBLEM)
    assert cross.json() == {
        "type": "urn:schoolsync:error:not_found",
        "title": "Not Found",
        "status": 404,
        "detail": "Resource not found.",
    }

    # valid key but dataset belongs to another tenant => 404
    missing_for_sr = client.post("/v1/tenants/sunrise/joins/check", headers=_auth(SR), json=payload)
    assert missing_for_sr.status_code == 404


def test_join_check_missing_version_is_404(client, clean_db):
    _seed_built(clean_db, tenant=GV, dataset="students", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "1"})])
    r = client.post(
        "/v1/tenants/green_valley/joins/check",
        headers=_auth(),
        json={"left": {"dataset": "students", "column": "student_id", "version": 99}, "right": {"dataset": "students", "column": "student_id"}},
    )
    assert r.status_code == 404
    assert r.headers["content-type"].startswith(PROBLEM)

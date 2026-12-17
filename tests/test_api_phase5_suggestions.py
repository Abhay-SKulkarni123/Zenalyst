import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.connection import connect
from app.db.migrate import apply_migrations
from app.main import create_app


@pytest.fixture()
def client(clean_db, tmp_path):
    apply_migrations(clean_db)
    keys_path = tmp_path / "tenants.json"
    keys_path.write_text(
        json.dumps({"gv_test_key": "green_valley", "sr_test_key": "sunrise"}),
        encoding="utf-8",
    )
    settings = Settings(
        database_url=clean_db,
        test_database_url=clean_db,
        base_url="http://test",
        tenant_keys_file=str(keys_path),
    )
    return TestClient(create_app(settings), raise_server_exceptions=False)


def _insert_raw(db_url, tenant="green_valley", dataset="students", rows=None):
    rows = rows or [("f.csv", 1, {"Roll_No": "0001", "Name": "Ada"}), ("f.csv", 2, {"Roll_No": "0002", "Name": "Bob"})]
    with connect(db_url) as conn:
        for sf, sr, rd in rows:
            conn.execute(
                "INSERT INTO raw_records (tenant_id,dataset,source_file,source_row,row_data) VALUES (%s,%s,%s,%s,%s::jsonb)",
                (tenant, dataset, sf, sr, json.dumps(rd)),
            )


def _auth(tenant="green_valley"):
    return {"X-Api-Key": "gv_test_key" if tenant == "green_valley" else "sr_test_key"}


def _cols_ok():
    return [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True, "confidence": 0.9},
        {"source_name": "Name", "meaning": "student_name", "type": "text", "can_be_empty": False, "part_of_id": False, "confidence": 0.9},
    ]


def test_create_suggestion_approved(client, clean_db):
    _insert_raw(clean_db)
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": _cols_ok()})
    assert r.status_code == 201
    body = r.json()
    assert body["decision"] == "approved"
    assert body["version"] == 1
    assert body["change_type"] == "first_version"
    assert body["dataset"] == "students"
    assert isinstance(body["checks"], list) and body["checks"]


def test_create_suggestion_needs_review(client, clean_db):
    _insert_raw(clean_db, rows=[("f.csv", 1, {"Roll_No": "0001"}), ("f.csv", 2, {"Roll_No": "0001"})])
    cols = [{"source_name": "Roll_No", "meaning": "student_id", "type": "integer", "can_be_empty": False, "part_of_id": True}]
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": cols})
    assert r.status_code == 201
    body = r.json()
    assert body["decision"] == "needs_review"
    assert body["version"] is None
    checks = {(c["check"], c["column"]): c for c in body["checks"]}
    assert checks[("leading_zeros", "Roll_No")]["passed"] is False
    assert checks[("id_unique", None)]["passed"] is False


def test_create_suggestion_rejected_when_column_missing(client, clean_db):
    _insert_raw(clean_db)
    cols = [{"source_name": "Missing", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True}]
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": cols})
    assert r.status_code == 201
    body = r.json()
    assert body["decision"] == "rejected"
    assert body["version"] is None


def test_get_suggestion_and_cross_tenant_404(client, clean_db):
    _insert_raw(clean_db)
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": _cols_ok()})
    sid = r.json()["suggestion_id"]
    g = client.get(f"/v1/tenants/green_valley/suggestions/{sid}", headers=_auth())
    assert g.status_code == 200
    assert g.json()["suggestion_id"] == sid

    other = client.get(f"/v1/tenants/green_valley/suggestions/{sid}", headers=_auth("sunrise"))
    assert other.status_code == 404
    assert other.headers["content-type"].startswith("application/problem+json")


def test_approve_with_overrides(client, clean_db):
    _insert_raw(clean_db, rows=[("f.csv", 1, {"Roll_No": "0001", "Section": "A"}), ("f.csv", 2, {"Roll_No": "0001", "Section": "B"})])
    cols = [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "integer", "can_be_empty": False, "part_of_id": True},
        {"source_name": "Section", "meaning": "section", "type": "text", "can_be_empty": False, "part_of_id": False},
    ]
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": cols})
    assert r.json()["decision"] == "needs_review"
    sid = r.json()["suggestion_id"]

    a = client.post(f"/v1/tenants/green_valley/suggestions/{sid}/approve", headers=_auth(), json={
        "approved_by": "teacher",
        "columns": [
            {"source_name": "Roll_No", "type": "text"},
            {"source_name": "Section", "part_of_id": True},
        ],
    })
    assert a.status_code == 200
    body = a.json()
    assert body["decision"] == "approved"
    assert body["version"] == 1

    v = client.get("/v1/tenants/green_valley/datasets/students/versions/1", headers=_auth())
    assert v.status_code == 200
    detail = v.json()
    roll = next(c for c in detail["columns"] if c["source_name"] == "Roll_No")
    sec = next(c for c in detail["columns"] if c["source_name"] == "Section")
    assert roll["type"] == "text"
    assert sec["part_of_id"] is True


def test_approve_fails_when_data_checks_fail_returns_409_with_result(client, clean_db):
    _insert_raw(clean_db, rows=[("f.csv", 1, {"Roll_No": "A1"}), ("f.csv", 2, {"Roll_No": "A2"})])
    cols = [{"source_name": "Roll_No", "meaning": "student_id", "type": "integer", "can_be_empty": False, "part_of_id": True}]
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": cols})
    sid = r.json()["suggestion_id"]
    a = client.post(f"/v1/tenants/green_valley/suggestions/{sid}/approve", headers=_auth(), json={})
    assert a.status_code == 409
    assert a.headers["content-type"].startswith("application/problem+json")
    body = a.json()
    assert "result" in body
    assert body["result"]["suggestion_id"] == sid
    assert body["result"]["version"] is None


def test_missing_or_unknown_api_key(client):
    r = client.post("/v1/tenants/green_valley/suggestions", json={"dataset": "students", "columns": _cols_ok()})
    assert r.status_code == 401
    r2 = client.post("/v1/tenants/green_valley/suggestions", headers={"X-Api-Key": "nope"}, json={"dataset": "students", "columns": _cols_ok()})
    assert r2.status_code == 401


def test_invalid_payload_422(client):
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "Bad-Dataset", "columns": _cols_ok()})
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/problem+json")


def test_version_list_and_cross_tenant(client, clean_db):
    _insert_raw(clean_db)
    client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": _cols_ok()})
    r = client.get("/v1/tenants/green_valley/datasets/students/versions", headers=_auth())
    assert r.status_code == 200
    body = r.json()
    assert body["dataset"] == "students"
    assert body["versions"][0]["version"] == 1

    cross = client.get("/v1/tenants/green_valley/datasets/students/versions", headers=_auth("sunrise"))
    assert cross.status_code == 404

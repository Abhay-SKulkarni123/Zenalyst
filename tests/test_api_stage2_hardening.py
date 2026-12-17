from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.connection import connect
from app.db.migrate import apply_migrations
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


def _insert_raw(db_url, tenant=GV, dataset="students", rows=None):
    rows = rows or [("f.csv", 1, {"Roll_No": "0001", "Name": "Ada"}), ("f.csv", 2, {"Roll_No": "0002", "Name": "Bob"})]
    with connect(db_url) as conn:
        for sf, sr, rd in rows:
            conn.execute(
                "INSERT INTO raw_records (tenant_id,dataset,source_file,source_row,row_data) VALUES (%s,%s,%s,%s,%s::jsonb)",
                (tenant, dataset, sf, sr, json.dumps(rd)),
            )


def _cols_ok():
    return [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True, "confidence": 0.9},
        {"source_name": "Name", "meaning": "student_name", "type": "text", "can_be_empty": False, "part_of_id": False, "confidence": 0.9},
    ]


def test_suggestion_rejects_tenant_id_mismatch(client, clean_db):
    _insert_raw(clean_db)
    r = client.post(
        "/v1/tenants/green_valley/suggestions",
        headers=_auth(),
        json={"tenant_id": "sunrise", "dataset": "students", "columns": _cols_ok()},
    )
    assert r.status_code == 422
    assert r.headers["content-type"].startswith(PROBLEM)
    body = r.json()
    assert body["type"].endswith("invalid_suggestion")
    assert "tenant_id" in body["detail"]


def test_suggestion_rejects_unknown_extra_fields(client, clean_db):
    _insert_raw(clean_db)
    payload = {"dataset": "students", "columns": _cols_ok(), "extra": "nope"}
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json=payload)
    assert r.status_code == 422
    assert r.headers["content-type"].startswith(PROBLEM)

    col = _cols_ok()[0] | {"bogus": True}
    r2 = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": [col, _cols_ok()[1]]})
    assert r2.status_code == 422


def test_approve_already_approved_returns_409(client, clean_db):
    _insert_raw(clean_db)
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": _cols_ok()})
    sid = r.json()["suggestion_id"]
    assert r.json()["decision"] == "approved"

    again = client.post(f"/v1/tenants/green_valley/suggestions/{sid}/approve", headers=_auth(), json={})
    assert again.status_code == 409
    assert again.headers["content-type"].startswith(PROBLEM)
    assert again.json()["type"].endswith("already_approved")


def test_cross_tenant_suggestion_approve_and_get_are_404(client, clean_db):
    _insert_raw(clean_db)
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": _cols_ok()})
    sid = r.json()["suggestion_id"]

    get_cross = client.get(f"/v1/tenants/green_valley/suggestions/{sid}", headers=_auth(SR))
    assert get_cross.status_code == 404
    assert get_cross.headers["content-type"].startswith(PROBLEM)

    approve_cross = client.post(f"/v1/tenants/green_valley/suggestions/{sid}/approve", headers=_auth(SR), json={})
    assert approve_cross.status_code == 404
    assert approve_cross.headers["content-type"].startswith(PROBLEM)

def test_human_required_suggestion_can_be_approved_when_data_checks_pass(client, clean_db):
    # leading_zeros is a judgement check (person-required) but data checks pass.
    _insert_raw(clean_db, rows=[
        ("f.csv", 1, {"Roll_No": "0001", "Name": "Ada"}),
        ("f.csv", 2, {"Roll_No": "0002", "Name": "Bob"}),
    ])
    cols = [
        {"source_name": "Roll_No", "meaning": "student_id", "type": "integer", "can_be_empty": False, "part_of_id": True, "confidence": 0.9},
        {"source_name": "Name", "meaning": "student_name", "type": "text", "can_be_empty": False, "part_of_id": False, "confidence": 0.9},
    ]
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": cols})
    assert r.status_code == 201
    body = r.json()
    assert body["decision"] == "needs_review"
    # leading_zeros is a judgement check; first-version save is still a first_version change
    assert body["change_type"] == "first_version"
    assert any(c["check"] == "leading_zeros" and not c["passed"] for c in body["checks"])
    assert all(c["passed"] for c in body["checks"] if c["check"] != "leading_zeros")
    sid = body["suggestion_id"]

    approved = client.post(f"/v1/tenants/green_valley/suggestions/{sid}/approve", headers=_auth(), json={})
    assert approved.status_code == 200
    ab = approved.json()
    assert ab["decision"] == "approved"
    assert ab["version"] == 1
    assert ab["change_type"] == "first_version"


def test_cross_tenant_resources_are_404(client, clean_db):
    # seed a version/build under GV
    _insert_raw(clean_db)
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": _cols_ok()})
    assert r.status_code == 201
    # create build
    b = client.post("/v1/tenants/green_valley/datasets/students/builds", headers=_auth(), json={"version": 1})
    assert b.status_code == 202
    job_id = b.json()["job_id"]
    # wait for completion
    import time
    for _ in range(50):
        j = client.get(f"/v1/tenants/green_valley/jobs/{job_id}", headers=_auth())
        if j.json()["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.1)
    assert j.json()["status"] == "succeeded"

    # sunrise cannot see GV resources
    assert client.get("/v1/tenants/green_valley/datasets/students/versions", headers=_auth(SR)).status_code == 404
    assert client.get("/v1/tenants/green_valley/datasets/students/versions/1", headers=_auth(SR)).status_code == 404
    assert client.get(f"/v1/tenants/green_valley/jobs/{job_id}", headers=_auth(SR)).status_code == 404
    assert client.get("/v1/tenants/green_valley/datasets/students/rows?version=1", headers=_auth(SR)).status_code == 404
    assert client.get("/v1/tenants/green_valley/datasets/students/rejected?version=1", headers=_auth(SR)).status_code == 404
    join_payload = {"left":{"dataset":"students","column":"student_id","version":1},"right":{"dataset":"students","column":"student_id","version":1}}
    assert client.post("/v1/tenants/green_valley/joins/check", headers=_auth(SR), json=join_payload).status_code == 404


def test_hostile_names_do_not_cause_sql_injection(client, clean_db):
    _insert_raw(clean_db)
    hostile = "x\"; DROP TABLE raw_records; --"
    cols = [
        {"source_name": hostile, "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True},
        {"source_name": "Name", "meaning": "student_name", "type": "text", "can_be_empty": False, "part_of_id": False},
    ]
    # source_name not present in raw rows -> should be a normal rejected suggestion, not SQL error
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": cols})
    assert r.status_code == 201
    body = r.json()
    assert body["decision"] == "rejected"
    # table still exists and API still works
    r2 = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": _cols_ok()})
    assert r2.status_code == 201

    # hostile meaning used as join key should be safe (422 missing column), not SQL error
    b = client.post("/v1/tenants/green_valley/datasets/students/builds", headers=_auth(), json={"version": r2.json()["version"]})
    job_id = b.json()["job_id"]
    import time
    for _ in range(50):
        j = client.get(f"/v1/tenants/green_valley/jobs/{job_id}", headers=_auth())
        if j.json()["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.1)
    payload = {"left":{"dataset":"students","column":"student_id;--","version":1},"right":{"dataset":"students","column":"student_id","version":1}}
    jr = client.post("/v1/tenants/green_valley/joins/check", headers=_auth(), json=payload)
    assert jr.status_code == 422
    assert jr.headers["content-type"].startswith(PROBLEM)


def test_invalid_join_payloads_return_422(client, clean_db):
    _insert_raw(clean_db)
    r = client.post("/v1/tenants/green_valley/suggestions", headers=_auth(), json={"dataset": "students", "columns": _cols_ok()})
    client.post("/v1/tenants/green_valley/datasets/students/builds", headers=_auth(), json={"version": 1})
    bads = [
        {},
        {"left": {"dataset":"students","column":"student_id"}},
        {"left":{"dataset":"students","column":"student_id"}, "right":{"dataset":"students"}},
        {"left":{"dataset":"students","column":"student_id"}, "right":{"dataset":"students","column":"student_id"}, "extra":1},
        {"left":{"dataset":"students","column":"student_id","version":0}, "right":{"dataset":"students","column":"student_id"}},
        {"left":{"dataset":"students","column":"student_id","version":True}, "right":{"dataset":"students","column":"student_id"}},
        {"left":{"dataset":"students","column":" "}, "right":{"dataset":"students","column":"student_id"}},
        {"left":{"dataset":"","column":"student_id"}, "right":{"dataset":"students","column":"student_id"}},
    ]
    for payload in bads:
        resp = client.post("/v1/tenants/green_valley/joins/check", headers=_auth(), json=payload)
        assert resp.status_code == 422, (payload, resp.status_code, resp.text)
        assert resp.headers["content-type"].startswith(PROBLEM)

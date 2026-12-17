from __future__ import annotations

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.core.config import Settings
from app.db.migrate import apply_migrations
from app.domain.schema_diff import normalize_columns
from app.main import create_app

TENANT = "green_valley"
DATASET = "marks"
KEY = "gv_live_7f3a9c51e2"


def _insert_raw(conn, rows):
    for source_file, source_row, row_data in rows:
        conn.execute(
            "INSERT INTO raw_records (tenant_id,dataset,source_file,source_row,row_data) VALUES (%s,%s,%s,%s,%s)",
            (TENANT, DATASET, source_file, source_row, Jsonb(row_data)),
        )


def _create_version(conn, columns, version):
    row = conn.execute(
        "INSERT INTO dataset_schema_versions (tenant_id,dataset,version,change_type) VALUES (%s,%s,%s,%s) RETURNING id",
        (TENANT, DATASET, version, "first_version" if version == 1 else "columns_added"),
    ).fetchone()
    vid = int(row[0])
    for ordinal, col in enumerate(normalize_columns(columns), start=1):
        conn.execute(
            """INSERT INTO dataset_schema_columns (schema_version_id,ordinal,source_name,meaning,type,format,can_be_empty,part_of_id,empty_values,confidence)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (vid, ordinal, col["source_name"], col["meaning"], col["type"], col.get("format"), bool(col["can_be_empty"]), bool(col["part_of_id"]), Jsonb(col.get("empty_values") or []), col.get("confidence")),
        )


def _cols(t="integer"):
    return [
        {"source_name": "ID", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "Marks", "meaning": "marks", "type": t, "can_be_empty": False, "part_of_id": False, "empty_values": []},
    ]


@pytest.fixture()
def client(clean_db):
    settings = Settings(database_url=clean_db, tenant_keys_file="seed/tenants.json")
    with TestClient(create_app(settings), raise_server_exceptions=False) as c:
        yield c


def test_activate_and_rollback_routes(clean_db, client):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, [("f.csv",1,{"ID":"S1","Marks":"10"}),("f.csv",2,{"ID":"S2","Marks":"20"})])
            _create_version(conn, _cols("integer"), 1)

    r = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/1/activate", headers={"X-Api-Key": KEY})
    assert r.status_code == 200
    assert r.json() == {"dataset": DATASET, "active_version": 1}

    # idempotent
    r = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/1/activate", headers={"X-Api-Key": KEY})
    assert r.status_code == 200
    assert r.json()["active_version"] == 1

    # add v2
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols("decimal"), 2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE source_row=1", (Jsonb({"ID":"S1","Marks":"10.0"}),))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE source_row=2", (Jsonb({"ID":"S2","Marks":"20.0"}),))

    r = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/2/activate", headers={"X-Api-Key": KEY})
    assert r.status_code == 200
    assert r.json() == {"dataset": DATASET, "active_version": 2}

    # rollback
    r = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/2/rollback", headers={"X-Api-Key": KEY})
    assert r.status_code == 200
    assert r.json() == {"dataset": DATASET, "active_version": 1}

    # rollback non-active -> 409
    r = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/2/rollback", headers={"X-Api-Key": KEY})
    assert r.status_code == 409
    assert r.headers["content-type"].startswith("application/problem+json")


def test_activate_wrong_tenant_404(clean_db, client):
    apply_migrations(clean_db)
    r = client.post(f"/v1/tenants/sunrise/datasets/{DATASET}/versions/1/activate", headers={"X-Api-Key": KEY})
    assert r.status_code == 404

def test_activate_rejects_missing_key_and_cross_tenant(clean_db, client):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, [("f.csv", 1, {"ID": "S1", "Marks": "10"})])
            _create_version(conn, _cols("integer"), 1)

    no_key = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/1/activate")
    assert no_key.status_code == 401
    assert no_key.headers["content-type"].startswith("application/problem+json")

    wrong_tenant = client.post(
        f"/v1/tenants/sunrise/datasets/{DATASET}/versions/1/activate",
        headers={"X-Api-Key": KEY},
    )
    assert wrong_tenant.status_code == 404
    assert wrong_tenant.headers["content-type"].startswith("application/problem+json")

    unknown = client.post(
        f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/99/activate",
        headers={"X-Api-Key": KEY},
    )
    assert unknown.status_code == 404

    rollback_unknown = client.post(
        f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/99/rollback",
        headers={"X-Api-Key": KEY},
    )
    assert rollback_unknown.status_code == 404

    rollback_no_key = client.post(
        f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/1/rollback"
    )
    assert rollback_no_key.status_code == 401
    assert rollback_no_key.headers["content-type"].startswith("application/problem+json")

    rollback_wrong_tenant = client.post(
        f"/v1/tenants/sunrise/datasets/{DATASET}/versions/1/rollback",
        headers={"X-Api-Key": KEY},
    )
    assert rollback_wrong_tenant.status_code == 404
    assert rollback_wrong_tenant.headers["content-type"].startswith("application/problem+json")


def test_rollback_without_previous_version_returns_409(clean_db, client):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, [("f.csv", 1, {"ID": "S1", "Marks": "10"})])
            _create_version(conn, _cols("integer"), 1)

    activated = client.post(
        f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/1/activate",
        headers={"X-Api-Key": KEY},
    )
    assert activated.status_code == 200

    rollback = client.post(
        f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/1/rollback",
        headers={"X-Api-Key": KEY},
    )
    assert rollback.status_code == 409
    assert rollback.headers["content-type"].startswith("application/problem+json")

    rows = client.get(f"/v1/tenants/{TENANT}/datasets/{DATASET}/rows", headers={"X-Api-Key": KEY})
    assert rows.status_code == 200
    assert rows.json()["version"] == 1


def test_activate_validation_failure_returns_409_and_keeps_active(clean_db, client):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, [("f.csv", 1, {"ID": "S1", "Marks": "10"}), ("f.csv", 2, {"ID": "S2", "Marks": "20"})])
            _create_version(conn, _cols("integer"), 1)

    first = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/1/activate", headers={"X-Api-Key": KEY})
    assert first.status_code == 200

    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols("decimal"), 2)
            # Global total stays 30, but per-student totals swap.
            conn.execute("UPDATE raw_records SET row_data = %s WHERE source_row = 1", (Jsonb({"ID": "S1", "Marks": "20.0"}),))
            conn.execute("UPDATE raw_records SET row_data = %s WHERE source_row = 2", (Jsonb({"ID": "S2", "Marks": "10.0"}),))

    failed = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/2/activate", headers={"X-Api-Key": KEY})
    assert failed.status_code == 409
    assert failed.headers["content-type"].startswith("application/problem+json")

    rows = client.get(f"/v1/tenants/{TENANT}/datasets/{DATASET}/rows", headers={"X-Api-Key": KEY})
    assert rows.status_code == 200
    assert rows.json()["version"] == 1
    assert [r["marks"] for r in rows.json()["rows"]] == [10, 20]

    # Restore data, rebuild v2, and activation can now succeed.
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            conn.execute("UPDATE raw_records SET row_data = %s WHERE source_row = 1", (Jsonb({"ID": "S1", "Marks": "10.0"}),))
            conn.execute("UPDATE raw_records SET row_data = %s WHERE source_row = 2", (Jsonb({"ID": "S2", "Marks": "20.0"}),))

    build = client.post(
        f"/v1/tenants/{TENANT}/datasets/{DATASET}/builds",
        headers={"X-Api-Key": KEY},
        json={"version": 2},
    )
    assert build.status_code == 202
    import time
    job_id = build.json()["job_id"]
    deadline = time.time() + 30
    while time.time() < deadline:
        job = client.get(f"/v1/tenants/{TENANT}/jobs/{job_id}", headers={"X-Api-Key": KEY}).json()
        if job["status"] in ("succeeded", "failed"):
            assert job["status"] == "succeeded"
            break
        time.sleep(0.05)
    else:
        raise AssertionError("build did not finish")

    again = client.post(f"/v1/tenants/{TENANT}/datasets/{DATASET}/versions/2/activate", headers={"X-Api-Key": KEY})
    assert again.status_code == 200
    assert again.json() == {"dataset": DATASET, "active_version": 2}

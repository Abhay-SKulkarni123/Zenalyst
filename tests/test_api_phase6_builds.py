from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.core.config import Settings
from app.db.connection import connect
from app.db.migrate import apply_migrations
from app.domain import build_service
from app.domain.schema_diff import normalize_columns
from app.main import create_app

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


def _insert_raw(db_url, tenant, dataset, rows):
    with connect(db_url) as conn:
        for source_file, source_row, row_data in rows:
            conn.execute(
                """
                INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (tenant, dataset, source_file, source_row, Jsonb(row_data)),
            )


def _create_version(db_url, tenant, dataset, columns, version=1):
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
    return version


def _basic_columns():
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
            "source_name": "Marks",
            "meaning": "marks",
            "type": "integer",
            "can_be_empty": True,
            "part_of_id": False,
            "empty_values": ["AB"],
        },
    ]


def _seed(client, clean_db, rows, *, tenant=GV, dataset="students", columns=None):
    _insert_raw(clean_db, tenant, dataset, rows)
    return _create_version(clean_db, tenant, dataset, columns or _basic_columns())


def _start_build(client, version=1, dataset="students", tenant=GV):
    r = client.post(
        f"/v1/tenants/{tenant}/datasets/{dataset}/builds",
        headers=_auth(tenant),
        json={"version": version},
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    assert isinstance(job_id, str) and job_id
    return job_id


def _wait_for_job(client, job_id, *, tenant=GV, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/v1/tenants/{tenant}/jobs/{job_id}", headers=_auth(tenant))
        assert r.status_code == 200, r.text
        job = r.json()
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in {timeout}s")


def _all_rows(client, path, *, tenant=GV, dataset="students", version=None, key="rows"):
    out, cursor = [], None
    while True:
        params = {"limit": 2}
        if version is not None:
            params["version"] = version
        if cursor:
            params["cursor"] = cursor
        r = client.get(
            f"/v1/tenants/{tenant}/datasets/{dataset}/{path}",
            headers=_auth(tenant),
            params=params,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        out.extend(body[key])
        cursor = body["next_cursor"]
        if not cursor:
            return out


def test_build_lifecycle_and_paginated_typed_rows(client, clean_db):
    _seed(
        client,
        clean_db,
        [
            ("b.csv", 1, {"Code": "B1", "Marks": "x"}),
            ("a.csv", 2, {"Code": "A2", "Marks": "20"}),
            ("a.csv", 1, {"Code": "A1", "Marks": "10"}),
            ("b.csv", 2, {"Code": "B2", "Marks": "AB"}),
        ],
    )

    job_id = _start_build(client)
    queued = client.get(f"/v1/tenants/{GV}/jobs/{job_id}", headers=_auth()).json()
    assert queued["status"] in ("queued", "running")
    assert queued["rows_received"] is None

    job = _wait_for_job(client, job_id)
    assert job["status"] == "succeeded"
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (4, 3, 1)
    assert job["rows_received"] == job["rows_loaded"] + job["rows_rejected"]

    page = client.get(
        f"/v1/tenants/{GV}/datasets/students/rows",
        headers=_auth(),
        params={"version": 1, "limit": 2},
    )
    assert page.status_code == 200
    body = page.json()
    assert body["dataset"] == "students" and body["version"] == 1
    assert [(r["source_file"], r["source_row"]) for r in body["rows"]] == [("a.csv", 1), ("a.csv", 2)]
    assert body["rows"][0] == {"source_file": "a.csv", "source_row": 1, "student_id": "A1", "marks": 10}
    assert body["next_cursor"]

    next_page = client.get(
        f"/v1/tenants/{GV}/datasets/students/rows",
        headers=_auth(),
        params={"version": 1, "limit": 2, "cursor": body["next_cursor"]},
    ).json()
    assert [(r["source_file"], r["source_row"]) for r in next_page["rows"]] == [("b.csv", 2)]
    assert next_page["rows"][0]["marks"] is None
    assert next_page["next_cursor"] is None

    rejected = _all_rows(client, "rejected", version=1, key="items")
    assert rejected == [
        {
            "source_file": "b.csv",
            "source_row": 1,
            "column": "Marks",
            "value": "x",
            "reason": "cannot_convert",
        }
    ]


def test_build_twice_does_not_duplicate(client, clean_db):
    _seed(
        client,
        clean_db,
        [
            ("a.csv", 1, {"Code": "A1", "Marks": "10"}),
            ("a.csv", 2, {"Code": "A2", "Marks": "20"}),
            ("a.csv", 3, {"Code": "A3", "Marks": "30"}),
        ],
    )

    first = _wait_for_job(client, _start_build(client))
    second = _wait_for_job(client, _start_build(client))
    assert (second["rows_received"], second["rows_loaded"], second["rows_rejected"]) == (3, 3, 0)
    assert first["rows_loaded"] == second["rows_loaded"]
    assert len(_all_rows(client, "rows", version=1)) == 3


def test_unbuilt_version_and_unknown_resources_return_problems(client, clean_db):
    _seed(client, clean_db, [("f.csv", 1, {"Code": "A1", "Marks": "10"})])

    rows = client.get(
        f"/v1/tenants/{GV}/datasets/students/rows", headers=_auth(), params={"version": 1}
    )
    assert rows.status_code == 409
    assert rows.headers["content-type"].startswith(PROBLEM)
    assert rows.json()["type"].endswith("not_built")

    rejected = client.get(
        f"/v1/tenants/{GV}/datasets/students/rejected", headers=_auth(), params={"version": 1}
    )
    assert rejected.status_code == 409 and rejected.json()["type"].endswith("not_built")

    unknown_version = client.post(
        f"/v1/tenants/{GV}/datasets/students/builds", headers=_auth(), json={"version": 99}
    )
    assert unknown_version.status_code == 404
    assert unknown_version.headers["content-type"].startswith(PROBLEM)

    unknown_job = client.get(f"/v1/tenants/{GV}/jobs/nope", headers=_auth())
    assert unknown_job.status_code == 404
    assert unknown_job.headers["content-type"].startswith(PROBLEM)

    unknown_dataset = client.get(
        f"/v1/tenants/{GV}/datasets/missing/rows", headers=_auth(), params={"version": 1}
    )
    assert unknown_dataset.status_code == 404


def test_auth_and_cross_tenant_isolation(client, clean_db):
    _seed(client, clean_db, [("f.csv", 1, {"Code": "A1", "Marks": "10"})])
    _seed(
        client,
        clean_db,
        [("s.csv", 1, {"Code": "S1", "Marks": "10"})],
        tenant=SR,
        dataset="students",
    )
    job_id = _start_build(client)
    assert _wait_for_job(client, job_id)["status"] == "succeeded"

    no_key = client.get(f"/v1/tenants/{GV}/datasets/students/rows", params={"version": 1})
    assert no_key.status_code == 401 and no_key.headers["content-type"].startswith(PROBLEM)

    wrong_key = client.get(
        f"/v1/tenants/{GV}/jobs/{job_id}", headers=_auth(SR)
    )
    assert wrong_key.status_code == 404 and wrong_key.headers["content-type"].startswith(PROBLEM)

    cross_build = client.post(
        f"/v1/tenants/{SR}/datasets/students/builds",
        headers=_auth(GV),
        json={"version": 1},
    )
    assert cross_build.status_code == 404

    sunrise_rows = client.get(
        f"/v1/tenants/{SR}/datasets/students/rows", headers=_auth(SR), params={"version": 1}
    )
    assert sunrise_rows.status_code == 409 and sunrise_rows.json()["type"].endswith("not_built")


def test_invalid_requests_return_validation_problems(client, clean_db):
    _seed(client, clean_db, [("f.csv", 1, {"Code": "A1", "Marks": "10"})])
    _wait_for_job(client, _start_build(client))

    missing_version = client.post(
        f"/v1/tenants/{GV}/datasets/students/builds", headers=_auth(), json={}
    )
    assert missing_version.status_code == 422
    assert missing_version.headers["content-type"].startswith(PROBLEM)

    bad_cursor = client.get(
        f"/v1/tenants/{GV}/datasets/students/rows",
        headers=_auth(),
        params={"version": 1, "cursor": "not-a-cursor"},
    )
    assert bad_cursor.status_code == 422 and bad_cursor.headers["content-type"].startswith(PROBLEM)

    bad_limit = client.get(
        f"/v1/tenants/{GV}/datasets/students/rows",
        headers=_auth(),
        params={"version": 1, "limit": 5000},
    )
    assert bad_limit.status_code == 422

    missing_rejected_version = client.get(
        f"/v1/tenants/{GV}/datasets/students/rejected", headers=_auth()
    )
    assert missing_rejected_version.status_code == 422


def test_failed_build_exposes_only_a_generic_error(client, clean_db, monkeypatch):
    _seed(client, clean_db, [("f.csv", 1, {"Code": "A1", "Marks": "10"})])

    def explode(rows, columns):
        raise RuntimeError("SECRET-DETAIL must not reach a client")

    monkeypatch.setattr(build_service, "transform_rows", explode)
    job = _wait_for_job(client, _start_build(client))
    assert job["status"] == "failed"
    assert job["error"] == "The build could not be completed."
    assert "SECRET" not in json.dumps(job)

    rows = client.get(
        f"/v1/tenants/{GV}/datasets/students/rows", headers=_auth(), params={"version": 1}
    )
    assert rows.status_code == 409 and rows.json()["type"].endswith("not_built")


def test_rebuild_is_atomic_and_keeps_previous_rows_visible(client, clean_db, monkeypatch):
    _seed(client, clean_db, [("f.csv", 1, {"Code": "A1", "Marks": "10"})])
    first = _wait_for_job(client, _start_build(client))
    assert first["status"] == "succeeded"

    _insert_raw(clean_db, GV, "students", [("g.csv", 1, {"Code": "A2", "Marks": "20"})])

    started = threading.Event()
    release = threading.Event()
    real_transform = build_service.transform_rows

    def blocking_transform(rows, columns):
        started.set()
        assert release.wait(10), "rebuild worker did not reach the transform step"
        return real_transform(rows, columns)

    monkeypatch.setattr(build_service, "transform_rows", blocking_transform)
    second_job_id = _start_build(client)
    assert started.wait(10), "rebuild worker did not start"

    visible = client.get(
        f"/v1/tenants/{GV}/datasets/students/rows", headers=_auth(), params={"version": 1}
    ).json()
    assert [r["student_id"] for r in visible["rows"]] == ["A1"]

    release.set()
    second = _wait_for_job(client, second_job_id)
    assert second["status"] == "succeeded"
    assert (second["rows_received"], second["rows_loaded"]) == (2, 2)
    assert len(_all_rows(client, "rows", version=1)) == 2

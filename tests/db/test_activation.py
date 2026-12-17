from __future__ import annotations

import threading

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.db.migrate import apply_migrations
from app.domain.activation_service import activate_version, rollback_version
from app.domain.build_service import ServiceError, create_build_job, get_rows_page, process_build_job
from app.domain.schema_diff import normalize_columns

TENANT = "green_valley"
DATASET = "marks"


def _insert_raw(conn, rows, *, tenant=TENANT, dataset=DATASET):
    for source_file, source_row, row_data in rows:
        conn.execute(
            "INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data) VALUES (%s,%s,%s,%s,%s)",
            (tenant, dataset, source_file, source_row, Jsonb(row_data)),
        )


def _create_version(conn, columns, *, tenant=TENANT, dataset=DATASET, version=1):
    row = conn.execute(
        "INSERT INTO dataset_schema_versions (tenant_id, dataset, version, change_type) VALUES (%s,%s,%s,%s) RETURNING id",
        (tenant, dataset, version, "first_version" if version == 1 else "columns_added"),
    ).fetchone()
    version_id = int(row[0])
    for ordinal, col in enumerate(normalize_columns(columns), start=1):
        conn.execute(
            """INSERT INTO dataset_schema_columns (
                schema_version_id, ordinal, source_name, meaning, type, format,
                can_be_empty, part_of_id, empty_values, confidence
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (version_id, ordinal, col["source_name"], col["meaning"], col["type"], col.get("format"),
             bool(col["can_be_empty"]), bool(col["part_of_id"]), Jsonb(col.get("empty_values") or []), col.get("confidence")),
        )
    return version


def _cols_int():
    return [
        {"source_name": "ID", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "Marks", "meaning": "marks", "type": "integer", "can_be_empty": False, "part_of_id": False, "empty_values": []},
    ]


def _cols_decimal(*, marks_can_be_empty=False, marks_empty=None):
    return [
        {"source_name": "ID", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "Marks", "meaning": "marks", "type": "decimal", "can_be_empty": marks_can_be_empty, "part_of_id": False, "empty_values": marks_empty or []},
    ]


def _seed_v1(conn, *, tenant=TENANT, dataset=DATASET, rows=None):
    rows = rows or [("f.csv", 1, {"ID": "S1", "Marks": "10"}), ("f.csv", 2, {"ID": "S2", "Marks": "20"})]
    _insert_raw(conn, rows, tenant=tenant, dataset=dataset)
    _create_version(conn, _cols_int(), tenant=tenant, dataset=dataset, version=1)


def _build(db_url, *, tenant=TENANT, dataset=DATASET, version=1):
    with psycopg.connect(db_url) as conn:
        with conn.transaction():
            job_id = create_build_job(conn, tenant=tenant, dataset=dataset, version=version)
    process_build_job(db_url, job_id)
    return job_id


def test_activation_builds_if_needed_and_switches_default(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    res = activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    assert res == {"dataset": DATASET, "active_version": 1}
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert page["version"] == 1
    assert len(page["rows"]) == 2


def test_activation_noop_when_already_active(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    assert activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)["active_version"] == 1
    assert activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)["active_version"] == 1


def test_activation_refused_when_row_would_be_lost_and_old_active_remains(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_int(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data = %s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                         (Jsonb({"ID": "S2", "Marks": "bad"}), TENANT, DATASET))
    with pytest.raises(ServiceError) as exc:
        activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert exc.value.status_code == 409
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert page["version"] == 1 and len(page["rows"]) == 2


def test_activation_refused_when_per_student_total_changes(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                         (Jsonb({"ID": "S1", "Marks": "11"}), TENANT, DATASET))
    with pytest.raises(ServiceError) as exc:
        activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert exc.value.status_code == 409
    with psycopg.connect(clean_db) as conn:
        assert get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)["version"] == 1


def test_activation_refused_when_non_null_count_changes(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(marks_can_be_empty=True, marks_empty=["NA"]), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                         (Jsonb({"ID": "S1", "Marks": "NA"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                         (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET))
    with pytest.raises(ServiceError) as exc:
        activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert exc.value.status_code == 409


def test_decimal_widening_preserves_totals(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                         (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                         (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET))
    res = activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert res["active_version"] == 2
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert page["version"] == 2


def test_rollback_to_previous_version(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1", (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2", (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET))
    activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    res = rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=2)
    assert res == {"dataset": DATASET, "active_version": 1}
    with psycopg.connect(clean_db) as conn:
        assert get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)["version"] == 1


def test_rollback_conflicts(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as exc:
            rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=1)
    assert exc.value.status_code == 409
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1", (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2", (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET))
    activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=2)
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as exc:
            rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=2)
    assert exc.value.status_code == 409
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as exc:
            rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=1)
    assert exc.value.status_code == 409


def test_default_reads_latest_published_before_activation(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    _build(clean_db, version=1)
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert page["version"] == 1


def test_tenant_isolation_activation(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn, tenant="t1", dataset="d1")
            _seed_v1(conn, tenant="t2", dataset="d1")
    activate_version(tenant="t1", dataset="d1", version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as exc:
            get_rows_page(conn, tenant="t2", dataset="d1", version=None, limit=100, cursor=None)
    assert exc.value.status_code == 409
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant="t1", dataset="d1", version=None, limit=100, cursor=None)
    assert page["version"] == 1


def test_reads_during_activation_no_mixed_version(clean_db):
    apply_migrations(clean_db)
    rows = [("f.csv", i, {"ID": f"S{i}", "Marks": str(i)}) for i in range(1, 201)]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, rows, tenant=TENANT, dataset=DATASET)
            _create_version(conn, _cols_int(), tenant=TENANT, dataset=DATASET, version=1)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            for i in range(1, 201):
                conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=%s",
                             (Jsonb({"ID": f"S{i}", "Marks": f"{i}.0"}), TENANT, DATASET, i))

    seen_versions = []
    errors = []
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                with psycopg.connect(clean_db) as c:
                    p = get_rows_page(c, tenant=TENANT, dataset=DATASET, version=None, limit=1000, cursor=None)
                    seen_versions.append(p["version"])
                    if len(p["rows"]) != 200:
                        errors.append(f"row_count={len(p['rows'])}")
            except Exception as e:
                errors.append(str(e))

    t = threading.Thread(target=reader)
    t.start()
    try:
        res = activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
        assert res["active_version"] == 2
    finally:
        stop.set()
        t.join(timeout=5)
    assert not errors, errors
    assert seen_versions
    assert set(seen_versions).issubset({1, 2})
    with psycopg.connect(clean_db) as conn:
        p = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=1000, cursor=None)
    assert p["version"] == 2 and len(p["rows"]) == 200

def test_failed_activation_leaves_previous_active_unchanged(clean_db, monkeypatch):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1", (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2", (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET))

    import app.domain.activation_service as act
    real = act._insert_clean_rows
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(act, "_insert_clean_rows", boom)
    with pytest.raises(ServiceError) as exc:
        activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert exc.value.status_code == 409

    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert page["version"] == 1
    # no active pointer changed
    with psycopg.connect(clean_db) as conn:
        row = conn.execute("SELECT active_version FROM dataset_activation_state WHERE tenant_id=%s AND dataset=%s", (TENANT, DATASET)).fetchone()
        assert int(row[0]) == 1
        failed = conn.execute(
            "SELECT status, error FROM build_jobs WHERE tenant_id=%s AND dataset=%s AND version=2 ORDER BY created_at DESC LIMIT 1",
            (TENANT, DATASET),
        ).fetchone()
    assert failed == ("failed", "The build could not be completed.")

    # The failed job must not permanently block a later retry.
    monkeypatch.undo()
    res = activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert res["active_version"] == 2


def test_explicit_version_reads_still_work_after_activation(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1", (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2", (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET))
    activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        v1 = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)
        v2 = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=2, limit=100, cursor=None)
        default = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert v1["version"] == 1
    assert v2["version"] == 2
    assert default["version"] == 2


def test_concurrent_activation_attempts_one_wins(clean_db):
    apply_migrations(clean_db)
    rows = [("f.csv", i, {"ID": f"S{i}", "Marks": str(i)}) for i in range(1, 101)]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, rows, tenant=TENANT, dataset=DATASET)
            _create_version(conn, _cols_int(), tenant=TENANT, dataset=DATASET, version=1)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            for i in range(1, 101):
                conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=%s",
                             (Jsonb({"ID": f"S{i}", "Marks": f"{i}.0"}), TENANT, DATASET, i))

    results = []
    errors = []
    def worker():
        try:
            results.append(activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db))
        except Exception as e:
            errors.append(e)
    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert not errors
    assert all(r["active_version"] == 2 for r in results)
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=200, cursor=None)
    assert page["version"] == 2

def test_concurrent_activation_and_rollback_remains_consistent(clean_db):
    apply_migrations(clean_db)
    rows = [("f.csv", i, {"ID": f"S{i}", "Marks": str(i)}) for i in range(1, 101)]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, rows, tenant=TENANT, dataset=DATASET)
            _create_version(conn, _cols_int(), tenant=TENANT, dataset=DATASET, version=1)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            for i in range(1, 101):
                conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=%s",
                             (Jsonb({"ID": f"S{i}", "Marks": f"{i}.0"}), TENANT, DATASET, i))

    errors = []
    def activate():
        try:
            activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
        except ServiceError:
            pass
        except Exception as e:
            errors.append(e)
    def rollback():
        try:
            rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=2)
        except ServiceError:
            pass
        except Exception as e:
            errors.append(e)
    t1 = threading.Thread(target=activate)
    t2 = threading.Thread(target=rollback)
    t1.start(); t2.start(); t1.join(); t2.join()
    assert not errors

    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=200, cursor=None)
    assert len(page["rows"]) == 100

def test_activation_refused_when_per_student_totals_swap_global_same(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)  # S1=10, S2=20 global=30
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            # swap values: global same (30) but per-student differs
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1", (Jsonb({"ID": "S1", "Marks": "20.0"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2", (Jsonb({"ID": "S2", "Marks": "10.0"}), TENANT, DATASET))
    with pytest.raises(ServiceError) as exc:
        activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert exc.value.status_code == 409


def test_reads_during_rollback_no_mixed_version(clean_db):
    apply_migrations(clean_db)
    rows = [("f.csv", i, {"ID": f"S{i}", "Marks": str(i)}) for i in range(1, 201)]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, rows, tenant=TENANT, dataset=DATASET)
            _create_version(conn, _cols_int(), tenant=TENANT, dataset=DATASET, version=1)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            for i in range(1, 201):
                conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=%s",
                             (Jsonb({"ID": f"S{i}", "Marks": f"{i}.0"}), TENANT, DATASET, i))
    activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)

    seen_versions = []
    errors = []
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                with psycopg.connect(clean_db) as c:
                    p = get_rows_page(c, tenant=TENANT, dataset=DATASET, version=None, limit=1000, cursor=None)
                    seen_versions.append(p["version"])
                    if len(p["rows"]) != 200:
                        errors.append(f"row_count={len(p['rows'])}")
            except Exception as e:
                errors.append(str(e))

    t = threading.Thread(target=reader)
    t.start()
    try:
        res = rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=2)
        assert res["active_version"] == 1
    finally:
        stop.set()
        t.join(timeout=5)
    assert not errors, errors
    assert seen_versions
    assert set(seen_versions).issubset({1, 2})
    with psycopg.connect(clean_db) as conn:
        p = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=1000, cursor=None)
    assert p["version"] == 1 and len(p["rows"]) == 200

def test_activation_allows_new_rows_loaded_by_candidate(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                         (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                         (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET))
            _insert_raw(conn, [("g.csv", 1, {"ID": "S3", "Marks": "30.0"})], tenant=TENANT, dataset=DATASET)
    res = activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert res["active_version"] == 2
    with psycopg.connect(clean_db) as conn:
        default = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
        old = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)
    assert default["version"] == 2 and len(default["rows"]) == 3
    assert old["version"] == 1 and len(old["rows"]) == 2


def test_join_defaults_follow_active_version(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                         (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET))
            conn.execute("UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                         (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET))
            _insert_raw(conn, [("g.csv", 1, {"ID": "S3", "Marks": "30.0"})], tenant=TENANT, dataset=DATASET)
    activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)

    from app.domain.join_service import check_join
    with psycopg.connect(clean_db) as conn:
        payload = {"left": {"dataset": DATASET, "column": "student_id"}, "right": {"dataset": DATASET, "column": "student_id"}}
        active = check_join(conn, tenant=TENANT, payload=payload)
        explicit = check_join(
            conn,
            tenant=TENANT,
            payload={
                "left": {"dataset": DATASET, "column": "student_id", "version": 1},
                "right": {"dataset": DATASET, "column": "student_id", "version": 1},
            },
        )
    assert active["left_rows"] == 3 and active["right_rows"] == 3
    assert explicit["left_rows"] == 2 and explicit["right_rows"] == 2


def test_activation_rebuild_of_active_version_uses_current_publication(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)

    # Rebuild the active version after its rows change. The old activation-state
    # job id is stale and its staged artifacts are replaced by the rebuild.
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                (Jsonb({"ID": "S1", "Marks": "99"}), TENANT, DATASET),
            )
    _build(clean_db, version=1)

    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                (Jsonb({"ID": "S1", "Marks": "100.0"}), TENANT, DATASET),
            )
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET),
            )

    # v1's current publication has S1=99; v2 has S1=100, so activation must fail.
    with pytest.raises(ServiceError) as exc:
        activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert exc.value.status_code == 409
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert page["version"] == 1
    assert [int(float(r["marks"])) for r in page["rows"]] == [99, 20]


def test_activation_null_vs_zero_changes_non_null_count(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(
                conn,
                rows=[
                    ("f.csv", 1, {"ID": "S1", "Marks": "0"}),
                    ("f.csv", 2, {"ID": "S2", "Marks": "0"}),
                ],
            )
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(
                conn,
                _cols_decimal(marks_can_be_empty=True, marks_empty=["NA"]),
                tenant=TENANT,
                dataset=DATASET,
                version=2,
            )
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                (Jsonb({"ID": "S1", "Marks": "NA"}), TENANT, DATASET),
            )
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                (Jsonb({"ID": "S2", "Marks": "0.0"}), TENANT, DATASET),
            )
    # Both groups have numeric sum 0, but S1 changed from one non-null value to none.
    with pytest.raises(ServiceError) as exc:
        activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert exc.value.status_code == 409


def test_activation_composite_id_totals_are_grouped_by_all_id_columns(clean_db):
    apply_migrations(clean_db)
    cols_v1 = [
        {"source_name": "ID", "meaning": "student_id", "type": "text", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "Subject", "meaning": "subject", "type": "text", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "Marks", "meaning": "marks", "type": "integer", "can_be_empty": False, "part_of_id": False, "empty_values": []},
    ]
    cols_v2 = [dict(c, type="decimal") if c["source_name"] == "Marks" else dict(c) for c in cols_v1]
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(
                conn,
                [
                    ("f.csv", 1, {"ID": "S1", "Subject": "Maths", "Marks": "10"}),
                    ("f.csv", 2, {"ID": "S1", "Subject": "Science", "Marks": "20"}),
                ],
                tenant=TENANT,
                dataset=DATASET,
            )
            _create_version(conn, cols_v1, tenant=TENANT, dataset=DATASET, version=1)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, cols_v2, tenant=TENANT, dataset=DATASET, version=2)
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                (Jsonb({"ID": "S1", "Subject": "Maths", "Marks": "20.0"}), TENANT, DATASET),
            )
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                (Jsonb({"ID": "S1", "Subject": "Science", "Marks": "10.0"}), TENANT, DATASET),
            )
    # Same per-student and global totals, but swapped across the composite ID groups.
    with pytest.raises(ServiceError) as exc:
        activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    assert exc.value.status_code == 409


def test_active_pointer_without_publication_does_not_fall_back(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    _build(clean_db, version=1)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET),
            )
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET),
            )
    _build(clean_db, version=2)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            conn.execute(
                "DELETE FROM build_publications WHERE tenant_id=%s AND dataset=%s AND version=1",
                (TENANT, DATASET),
            )
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as exc:
            get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
        assert exc.value.status_code == 409
        assert exc.value.type_.endswith("not_built")
        # v2 is still published and explicitly readable; only the active default is refused.
        assert get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=2, limit=100, cursor=None)["version"] == 2


def test_rollback_preserves_historical_rows_and_does_not_rebuild(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET),
            )
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET),
            )
    activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        jobs_before = conn.execute(
            "SELECT count(*) FROM build_jobs WHERE tenant_id=%s AND dataset=%s", (TENANT, DATASET)
        ).fetchone()[0]
    res = rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=2)
    assert res == {"dataset": DATASET, "active_version": 1}
    with psycopg.connect(clean_db) as conn:
        jobs_after = conn.execute(
            "SELECT count(*) FROM build_jobs WHERE tenant_id=%s AND dataset=%s", (TENANT, DATASET)
        ).fetchone()[0]
        default = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
        v2 = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=2, limit=100, cursor=None)
        v1 = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=1, limit=100, cursor=None)
    assert jobs_after == jobs_before
    assert default["version"] == 1 and v1["version"] == 1 and v2["version"] == 2
    assert [float(r["marks"]) for r in v2["rows"]] == [10.0, 20.0]
    assert [int(r["marks"]) for r in v1["rows"]] == [10, 20]


def test_rollback_conflicts_when_previous_publication_missing(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _create_version(conn, _cols_decimal(), tenant=TENANT, dataset=DATASET, version=2)
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=1",
                (Jsonb({"ID": "S1", "Marks": "10.0"}), TENANT, DATASET),
            )
            conn.execute(
                "UPDATE raw_records SET row_data=%s WHERE tenant_id=%s AND dataset=%s AND source_row=2",
                (Jsonb({"ID": "S2", "Marks": "20.0"}), TENANT, DATASET),
            )
    activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            conn.execute(
                "DELETE FROM build_publications WHERE tenant_id=%s AND dataset=%s AND version=1",
                (TENANT, DATASET),
            )
    with pytest.raises(ServiceError) as exc:
        rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=2)
    assert exc.value.status_code == 409
    with psycopg.connect(clean_db) as conn:
        state = conn.execute(
            "SELECT active_version FROM dataset_activation_state WHERE tenant_id=%s AND dataset=%s",
            (TENANT, DATASET),
        ).fetchone()
        history = conn.execute(
            "SELECT count(*) FROM dataset_activation_history WHERE tenant_id=%s AND dataset=%s",
            (TENANT, DATASET),
        ).fetchone()
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert int(state[0]) == 2
    assert int(history[0]) == 1
    assert page["version"] == 2


def test_rollback_stack_walks_back_one_activation_at_a_time(clean_db):
    apply_migrations(clean_db)
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _seed_v1(conn)
            _create_version(conn, _cols_int(), tenant=TENANT, dataset=DATASET, version=2)
            _create_version(conn, _cols_int(), tenant=TENANT, dataset=DATASET, version=3)
    activate_version(tenant=TENANT, dataset=DATASET, version=1, database_url=clean_db)
    activate_version(tenant=TENANT, dataset=DATASET, version=2, database_url=clean_db)
    activate_version(tenant=TENANT, dataset=DATASET, version=3, database_url=clean_db)

    assert rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=3)["active_version"] == 2
    assert rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=2)["active_version"] == 1
    with pytest.raises(ServiceError) as exc:
        rollback_version(clean_db, tenant=TENANT, dataset=DATASET, version=1)
    assert exc.value.status_code == 409
    with psycopg.connect(clean_db) as conn:
        page = get_rows_page(conn, tenant=TENANT, dataset=DATASET, version=None, limit=100, cursor=None)
    assert page["version"] == 1 and len(page["rows"]) == 2

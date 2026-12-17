from __future__ import annotations

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.db.migrate import apply_migrations
from app.domain.build_service import ServiceError, create_build_job, process_build_job
from app.domain.join_service import check_join
from app.domain.schema_diff import normalize_columns

TENANT = "green_valley"
OTHER = "sunrise"


def _create_version(conn, *, tenant=TENANT, dataset: str, version: int, columns: list[dict]) -> int:
    row = conn.execute(
        """
        INSERT INTO dataset_schema_versions (tenant_id, dataset, version, change_type)
        VALUES (%s, %s, %s, 'first_version')
        RETURNING id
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


def _insert_raw(conn, *, tenant=TENANT, dataset: str, rows: list[tuple[str, int, dict]]):
    for source_file, source_row, row_data in rows:
        conn.execute(
            """
            INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (tenant, dataset, source_file, source_row, Jsonb(row_data)),
        )


def _id_col(source: str, meaning: str = "student_id", typ: str = "text") -> dict:
    return {
        "source_name": source,
        "meaning": meaning,
        "type": typ,
        "can_be_empty": False,
        "part_of_id": True,
        "empty_values": [],
    }


def _val_col(source: str, meaning: str, typ: str = "text", *, empty=True) -> dict:
    return {
        "source_name": source,
        "meaning": meaning,
        "type": typ,
        "can_be_empty": empty,
        "part_of_id": False,
        "empty_values": [],
    }


def _build(db_url: str, *, tenant=TENANT, dataset: str, version: int):
    with psycopg.connect(db_url) as conn:
        with conn.transaction():
            job_id = create_build_job(conn, tenant=tenant, dataset=dataset, version=version)
    process_build_job(db_url, job_id)


def _seed_built(
    db_url: str,
    *,
    tenant=TENANT,
    dataset: str,
    version: int,
    columns: list[dict],
    rows: list[tuple[str, int, dict]],
):
    with psycopg.connect(db_url) as conn:
        with conn.transaction():
            _insert_raw(conn, tenant=tenant, dataset=dataset, rows=rows)
            _create_version(conn, tenant=tenant, dataset=dataset, version=version, columns=columns)
    _build(db_url, tenant=tenant, dataset=dataset, version=version)


def test_one_to_one_safe_join(clean_db):
    apply_migrations(clean_db)
    _seed_built(
        clean_db,
        dataset="left",
        version=1,
        columns=[_id_col("ID"), _val_col("Name", "student_name")],
        rows=[("a.csv", 1, {"ID": "1", "Name": "A"}), ("a.csv", 2, {"ID": "2", "Name": "B"})],
    )
    _seed_built(
        clean_db,
        dataset="right",
        version=1,
        columns=[_id_col("ID"), _val_col("House", "house")],
        rows=[("b.csv", 1, {"ID": "1", "House": "Red"}), ("b.csv", 2, {"ID": "2", "House": "Blue"})],
    )

    with psycopg.connect(clean_db) as conn:
        result = check_join(
            conn,
            tenant=TENANT,
            payload={
                "left": {"dataset": "left", "column": "student_id", "version": 1},
                "right": {"dataset": "right", "column": "student_id", "version": 1},
            },
        )

    assert result == {
        "left_rows": 2,
        "right_rows": 2,
        "left_unique": True,
        "right_unique": True,
        "match_rate": pytest.approx(1.0),
        "kind": "one_to_one",
        "double_counts": False,
        "decision": "safe",
    }


def test_many_to_one_safe_join(clean_db):
    apply_migrations(clean_db)
    _seed_built(
        clean_db,
        dataset="marks",
        version=1,
        columns=[_id_col("Row", "other"), _val_col("SID", "student_id"), _val_col("Score", "marks", "integer")],
        rows=[
            ("m.csv", 1, {"Row": "r1", "SID": "S1", "Score": "10"}),
            ("m.csv", 2, {"Row": "r2", "SID": "S1", "Score": "20"}),
            ("m.csv", 3, {"Row": "r3", "SID": "S2", "Score": "30"}),
        ],
    )
    _seed_built(
        clean_db,
        dataset="students",
        version=1,
        columns=[_id_col("SID"), _val_col("Name", "student_name")],
        rows=[("s.csv", 1, {"SID": "S1", "Name": "A"}), ("s.csv", 2, {"SID": "S2", "Name": "B"})],
    )

    with psycopg.connect(clean_db) as conn:
        result = check_join(
            conn,
            tenant=TENANT,
            payload={"left": {"dataset": "marks", "column": "student_id"}, "right": {"dataset": "students", "column": "student_id"}},
        )

    assert result["kind"] == "many_to_one"
    assert result["left_unique"] is False
    assert result["right_unique"] is True
    assert result["double_counts"] is False
    assert result["match_rate"] == pytest.approx(1.0)
    assert result["decision"] == "safe"


def test_one_to_many_and_many_to_many_double_count(clean_db):
    apply_migrations(clean_db)
    _seed_built(
        clean_db,
        dataset="students",
        version=1,
        columns=[_id_col("RID", "other"), _val_col("SID", "student_id")],
        rows=[("s.csv", 1, {"RID": "1", "SID": "S1"}), ("s.csv", 2, {"RID": "2", "SID": "S2"})],
    )
    _seed_built(
        clean_db,
        dataset="dups",
        version=1,
        columns=[_id_col("RID", "other"), _val_col("SID", "student_id")],
        rows=[
            ("d.csv", 1, {"RID": "1", "SID": "S1"}),
            ("d.csv", 2, {"RID": "2", "SID": "S1"}),
            ("d.csv", 3, {"RID": "3", "SID": "S2"}),
        ],
    )

    with psycopg.connect(clean_db) as conn:
        one_to_many = check_join(
            conn,
            tenant=TENANT,
            payload={"left": {"dataset": "students", "column": "student_id"}, "right": {"dataset": "dups", "column": "student_id"}},
        )
        many_to_many = check_join(
            conn,
            tenant=TENANT,
            payload={"left": {"dataset": "dups", "column": "student_id"}, "right": {"dataset": "dups", "column": "student_id"}},
        )

    assert one_to_many["kind"] == "one_to_many"
    assert one_to_many["double_counts"] is True
    assert one_to_many["decision"] == "unsafe"
    assert many_to_many["kind"] == "many_to_many"
    assert many_to_many["double_counts"] is True
    assert many_to_many["decision"] == "unsafe"


def test_partial_match_no_match_and_empty_keys(clean_db):
    apply_migrations(clean_db)
    _seed_built(
        clean_db,
        dataset="left",
        version=1,
        columns=[_id_col("RID", "other"), _val_col("SID", "student_id")],
        rows=[
            ("l.csv", 1, {"RID": "1", "SID": "S1"}),
            ("l.csv", 2, {"RID": "2", "SID": "S2"}),
            ("l.csv", 3, {"RID": "3", "SID": ""}),   # empty key: never matches, excluded from denominator
            ("l.csv", 4, {"RID": "4", "SID": None}),
        ],
    )
    _seed_built(
        clean_db,
        dataset="right_some",
        version=1,
        columns=[_id_col("SID")],
        rows=[("r.csv", 1, {"SID": "S1"})],
    )
    _seed_built(
        clean_db,
        dataset="right_none",
        version=1,
        columns=[_id_col("SID")],
        rows=[("r.csv", 1, {"SID": "Z9"})],
    )
    _seed_built(
        clean_db,
        dataset="right_empty",
        version=1,
        columns=[_id_col("RID", "other"), _val_col("SID", "student_id")],
        rows=[("r.csv", 1, {"RID": "1", "SID": ""}), ("r.csv", 2, {"RID": "2", "SID": None})],
    )

    with psycopg.connect(clean_db) as conn:
        partial = check_join(conn, tenant=TENANT, payload={"left": {"dataset": "left", "column": "student_id"}, "right": {"dataset": "right_some", "column": "student_id"}})
        none = check_join(conn, tenant=TENANT, payload={"left": {"dataset": "left", "column": "student_id"}, "right": {"dataset": "right_none", "column": "student_id"}})
        empty_right = check_join(conn, tenant=TENANT, payload={"left": {"dataset": "left", "column": "student_id"}, "right": {"dataset": "right_empty", "column": "student_id"}})

    assert partial["left_rows"] == 4
    assert partial["match_rate"] == pytest.approx(0.5)  # S1 matches, S2 doesn't; 2 empty excluded
    assert partial["decision"] == "unsafe"
    assert partial["double_counts"] is False

    assert none["match_rate"] == 0.0
    assert none["decision"] == "unsafe"
    assert empty_right["match_rate"] == 0.0
    assert empty_right["right_unique"] is True  # no non-empty values repeat
    assert empty_right["decision"] == "unsafe"


def test_empty_datasets_and_zero_denominator(clean_db):
    apply_migrations(clean_db)
    _seed_built(clean_db, dataset="empty_left", version=1, columns=[_id_col("SID")], rows=[])
    _seed_built(clean_db, dataset="empty_right", version=1, columns=[_id_col("SID")], rows=[])

    with psycopg.connect(clean_db) as conn:
        result = check_join(conn, tenant=TENANT, payload={"left": {"dataset": "empty_left", "column": "student_id", "version": 1}, "right": {"dataset": "empty_right", "column": "student_id", "version": 1}})

    assert result["left_rows"] == 0
    assert result["right_rows"] == 0
    assert result["left_unique"] is True
    assert result["right_unique"] is True
    assert result["match_rate"] == 0.0
    assert result["double_counts"] is False
    assert result["decision"] == "unsafe"


def test_missing_column_and_type_mismatch(clean_db):
    apply_migrations(clean_db)
    _seed_built(clean_db, dataset="a", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "1"})])
    _seed_built(clean_db, dataset="b", version=1, columns=[_id_col("SID", typ="integer")], rows=[("b.csv", 1, {"SID": "1"})])

    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as missing:
            check_join(conn, tenant=TENANT, payload={"left": {"dataset": "a", "column": "missing"}, "right": {"dataset": "a", "column": "student_id"}})
        assert missing.value.status_code == 422
        assert "column" in missing.value.detail.lower()

        with pytest.raises(ServiceError) as mismatch:
            check_join(conn, tenant=TENANT, payload={"left": {"dataset": "a", "column": "student_id"}, "right": {"dataset": "b", "column": "student_id"}})
        assert mismatch.value.status_code == 422
        assert "type" in mismatch.value.detail.lower()


def test_unbuilt_missing_version_and_dataset_errors(clean_db):
    apply_migrations(clean_db)
    _seed_built(clean_db, dataset="built", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "1"})])
    # version exists but no build
    with psycopg.connect(clean_db) as conn:
        with conn.transaction():
            _insert_raw(conn, dataset="unbuilt", rows=[("a.csv", 1, {"SID": "1"})])
            _create_version(conn, dataset="unbuilt", version=1, columns=[_id_col("SID")])

        with pytest.raises(ServiceError) as unbuilt:
            check_join(conn, tenant=TENANT, payload={"left": {"dataset": "built", "column": "student_id"}, "right": {"dataset": "unbuilt", "column": "student_id"}})
        assert unbuilt.value.status_code == 409
        assert unbuilt.value.type_ == "urn:schoolsync:error:not_built"

        with pytest.raises(ServiceError) as missing_version:
            check_join(conn, tenant=TENANT, payload={"left": {"dataset": "built", "column": "student_id", "version": 99}, "right": {"dataset": "built", "column": "student_id"}})
        assert missing_version.value.status_code == 404

        with pytest.raises(ServiceError) as missing_dataset:
            check_join(conn, tenant=TENANT, payload={"left": {"dataset": "nope", "column": "student_id"}, "right": {"dataset": "built", "column": "student_id"}})
        assert missing_dataset.value.status_code == 404


def test_tenant_isolation(clean_db):
    apply_migrations(clean_db)
    _seed_built(clean_db, tenant=TENANT, dataset="students", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "1"})])
    _seed_built(clean_db, tenant=OTHER, dataset="students", version=1, columns=[_id_col("SID")], rows=[("a.csv", 1, {"SID": "1"})])

    with psycopg.connect(clean_db) as conn:
        with pytest.raises(ServiceError) as cross:
            check_join(conn, tenant=OTHER, payload={"left": {"dataset": "students", "column": "student_id"}, "right": {"dataset": "students", "column": "student_id", "version": 99}})
        assert cross.value.status_code == 404

        # requesting GV-built dataset from SR tenant should not resolve it
        with pytest.raises(ServiceError) as other_tenant_dataset:
            check_join(conn, tenant=OTHER, payload={"left": {"dataset": "students", "column": "student_id"}, "right": {"dataset": "left", "column": "student_id"}})
        assert other_tenant_dataset.value.status_code == 404

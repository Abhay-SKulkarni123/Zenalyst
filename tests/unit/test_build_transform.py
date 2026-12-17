from __future__ import annotations

import base64

import pytest

from app.domain.build_transform import (
    decode_cursor,
    encode_cursor,
    rejection_sort_key,
    transform_rows,
)


def col(
    source: str,
    meaning: str,
    typ: str = "text",
    *,
    fmt=None,
    can_be_empty=False,
    part_of_id=False,
    empty_values=None,
):
    return {
        "source_name": source,
        "meaning": meaning,
        "type": typ,
        "format": fmt,
        "can_be_empty": can_be_empty,
        "part_of_id": part_of_id,
        "empty_values": empty_values or [],
    }


def row(source_file: str, source_row: int, **values):
    return {"source_file": source_file, "source_row": source_row, "row_data": values}


def test_clean_value_conversion_and_optional_empty_values():
    columns = [
        col("Code", "student_id", part_of_id=True),
        col("Marks", "marks", "decimal"),
        col("Present", "attendance_status", "boolean"),
        col("Date", "date", "date", fmt="DD/MM/YYYY"),
        col("Note", "remarks", can_be_empty=True, empty_values=["N/A"]),
    ]
    rows = [
        row("b.csv", 2, Code=" S1 ", Marks=" 78.5 ", Present="YES", Date="05/07/2026", Note="N/A"),
    ]
    result = transform_rows(rows, columns)
    assert result.rows_received == 1
    assert result.rows_loaded == 1
    assert result.rows_rejected == 0
    assert result.clean_rows[0].values == {
        "student_id": "S1",
        "marks": 78.5,
        "attendance_status": True,
        "date": "2026-07-05",
        "remarks": None,
    }


def test_invalid_conversion_records_every_failing_value_but_counts_one_row():
    columns = [
        col("Code", "student_id", part_of_id=True),
        col("Marks", "marks", "integer"),
        col("Score", "other", "integer"),
    ]
    rows = [row("f.csv", 1, Code="A1", Marks="x", Score="y")]
    result = transform_rows(rows, columns)
    assert (result.rows_received, result.rows_loaded, result.rows_rejected) == (1, 0, 1)
    assert [(r.column, r.reason, r.value) for r in result.rejections] == [
        ("Marks", "cannot_convert", "x"),
        ("Score", "cannot_convert", "y"),
    ]


def test_required_and_id_empty_values_are_rejected():
    columns = [
        col("Code", "student_id", part_of_id=True, can_be_empty=True, empty_values=["NA"]),
        col("Name", "student_name"),
    ]
    rows = [row("f.csv", 1, Code=" NA ", Name="   ")]
    result = transform_rows(rows, columns)
    assert result.rows_loaded == 0 and result.rows_rejected == 1
    assert [(r.column, r.reason) for r in result.rejections] == [
        ("Code", "empty_not_allowed"),
        ("Name", "empty_not_allowed"),
    ]


def test_composite_id_allows_same_component_when_other_component_differs():
    columns = [
        col("Code", "student_id", part_of_id=True),
        col("Subject", "subject", part_of_id=True),
    ]
    rows = [
        row("f.csv", 1, Code="A1", Subject="Maths"),
        row("f.csv", 2, Code="A1", Subject="Science"),
    ]
    result = transform_rows(rows, columns)
    assert result.rows_loaded == 2 and result.rows_rejected == 0
    assert len({r.id_key for r in result.clean_rows}) == 2


def test_duplicate_id_keeps_lowest_source_file_then_row_regardless_of_input_order():
    columns = [col("Code", "student_id", part_of_id=True)]
    rows = [
        row("b.csv", 1, Code="DUP"),
        row("a.csv", 9, Code="DUP"),
        row("a.csv", 2, Code="DUP"),
    ]
    result = transform_rows(rows, columns)
    kept = [(r.source_file, r.source_row) for r in result.clean_rows]
    assert kept == [("a.csv", 2)]
    assert [(r.source_file, r.source_row, r.column, r.reason) for r in result.rejections] == [
        ("a.csv", 9, None, "duplicate_id"),
        ("b.csv", 1, None, "duplicate_id"),
    ]


def test_rejections_are_sorted_by_file_row_and_column_with_null_first():
    columns = [
        col("Code", "student_id", part_of_id=True),
        col("B", "other"),
        col("A", "remarks"),
    ]
    rows = [
        row("f.csv", 1, Code="A1", B="ok", A="ok"),
        row("f.csv", 2, Code="A2", B="", A=""),
        row("f.csv", 3, Code="A1", B="ok", A="ok"),
    ]
    result = transform_rows(rows, columns)
    assert [rejection_sort_key(r) for r in result.rejections] == sorted(
        rejection_sort_key(r) for r in result.rejections
    )
    # Rejections are ordered by source row, then column alphabetically.
    assert [(r.source_row, r.column, r.reason) for r in result.rejections] == [
        (2, "A", "empty_not_allowed"),
        (2, "B", "empty_not_allowed"),
        (3, None, "duplicate_id"),
    ]
    assert (result.rows_received, result.rows_loaded, result.rows_rejected) == (3, 1, 2)


def test_build_stats_invariant_and_transform_is_deterministic():
    columns = [
        col("Code", "student_id", part_of_id=True),
        col("Marks", "marks", "integer", can_be_empty=True, empty_values=["AB"]),
    ]
    rows = [
        row("f.csv", 1, Code="A1", Marks="10"),
        row("f.csv", 2, Code="A2", Marks="AB"),
        row("f.csv", 3, Code="A3", Marks="oops"),
        row("f.csv", 4, Code="A1", Marks="20"),
    ]
    first = transform_rows(rows, columns)
    second = transform_rows(list(reversed(rows)), columns)
    assert first == second
    assert first.rows_received == first.rows_loaded + first.rows_rejected == 4
    assert (first.rows_loaded, first.rows_rejected) == (2, 2)


def test_cursor_round_trip_and_validation():
    assert decode_cursor(None) is None
    assert decode_cursor("") is None
    for value in (1, 42, 999999):
        assert decode_cursor(encode_cursor(value)) == value
    bool_cursor = base64.urlsafe_b64encode(b'{"id":true}').decode("ascii").rstrip("=")
    for bad in ("not-base64", encode_cursor(-1), bool_cursor):
        with pytest.raises(ValueError):
            decode_cursor(bad)

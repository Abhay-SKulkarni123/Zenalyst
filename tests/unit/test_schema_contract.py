import pytest

from app.domain.schema_diff import change_requires_person, classify_change, columns_identical
from app.domain.suggestion_contract import (
    ContractValidationError,
    merge_overrides,
    normalize_approval_payload,
    normalize_suggestion_payload,
)


def col(source_name, meaning, typ="text", *, can_be_empty=False, part_of_id=False, **extra):
    return {
        "source_name": source_name,
        "meaning": meaning,
        "type": typ,
        "can_be_empty": can_be_empty,
        "part_of_id": part_of_id,
        "empty_values": [],
        **extra,
    }


def test_classify_change_covers_contract_types():
    v1 = [col("Code", "student_id", part_of_id=True), col("Marks", "marks", "integer")]
    assert classify_change(None, v1) == "first_version"

    added = v1 + [col("House", "house", can_be_empty=True)]
    assert classify_change(v1, added) == "column_added"

    assert classify_change(added, v1) == "column_removed"

    renamed_v1 = [col("Roll_No", "student_id", part_of_id=True), col("Name", "student_name")]
    renamed_v2 = [col("Student_ID", "student_id", part_of_id=True), col("Name", "student_name")]
    assert classify_change(renamed_v1, renamed_v2) == "column_renamed"

    widened = [col("Code", "student_id", part_of_id=True), col("Marks", "marks", "decimal")]
    assert classify_change(v1, widened) == "type_widened"

    other = [col("Code", "student_id", part_of_id=True), col("Marks", "marks", "boolean")]
    assert classify_change(v1, other) == "other"


def test_classify_change_rejects_reordered_existing_columns_when_adding():
    old = [col("A", "student_id", part_of_id=True), col("B", "student_name")]
    reordered_with_addition = [
        old[1],
        old[0],
        col("C", "other", can_be_empty=True),
    ]
    assert classify_change(old, reordered_with_addition) == "other"


def test_classify_change_rejects_reordered_remaining_columns_when_removing():
    old = [
        col("A", "student_id", part_of_id=True),
        col("B", "student_name"),
        col("C", "house", can_be_empty=True),
    ]
    assert classify_change(old, [old[2], old[0]]) == "other"


def test_classify_change_rejects_reordered_columns_when_widening():
    old = [col("A", "student_id", part_of_id=True), col("B", "marks", "integer")]
    widened_and_reordered = [col("B", "marks", "decimal"), old[0]]
    assert classify_change(old, widened_and_reordered) == "other"


def test_classify_change_rejects_reordered_rename():
    old = [
        col("A", "student_id", part_of_id=True),
        col("Roll_No", "house", can_be_empty=True),
        col("B", "remarks", can_be_empty=True),
    ]
    reordered_rename = [
        col("House", "house", can_be_empty=True),
        old[0],
        old[2],
    ]
    assert classify_change(old, reordered_rename) == "other"


def test_classify_change_keeps_named_types_without_reorder():
    v1 = [col("Code", "student_id", part_of_id=True), col("Marks", "marks", "integer")]
    added = v1 + [col("House", "house", can_be_empty=True)]
    assert classify_change(v1, added) == "column_added"
    assert classify_change(added, v1) == "column_removed"

    widened = [v1[0], col("Marks", "marks", "decimal")]
    assert classify_change(v1, widened) == "type_widened"


def test_columns_identical_includes_order_and_all_fields():
    a = [col("A", "student_id", part_of_id=True), col("B", "student_name")]
    assert columns_identical(a, [dict(c) for c in a])
    assert not columns_identical(a, list(reversed(a)))
    assert not columns_identical(a, [col("A", "student_id", part_of_id=False), col("B", "student_name")])


def test_change_requires_person_follows_contract_rules():
    v1 = [col("Code", "student_id", part_of_id=True)]
    added = v1 + [col("Extra", "other", can_be_empty=True)]
    assert not change_requires_person(v1, added, "column_added")

    with_required = v1 + [col("Required", "other")]
    assert change_requires_person(with_required, v1, "column_removed")

    with_second_id = v1 + [col("Section", "section", part_of_id=True)]
    assert change_requires_person(v1, with_second_id, "column_added")

    renamed_id = [col("Student_ID", "student_id", part_of_id=True)]
    assert not change_requires_person(v1, renamed_id, "column_renamed")

    changed_type = [col("Code", "student_id", "integer", part_of_id=True)]
    assert change_requires_person(v1, changed_type, "other")


def test_suggestion_payload_validation_rejects_contract_violations():
    valid = [col("Roll_No", "student_id", part_of_id=True)]
    bad_payloads = [
        {"dataset": "Bad-Name", "columns": valid},
        {"dataset": "students", "columns": [col("id", "student_id", "number")]},
        {"dataset": "students", "columns": [col("id", "student_id"), col("id", "student_name")]},
        {"dataset": "students", "columns": [col("id", "student_id"), col("id2", "student_id")]},
        {"dataset": "students", "tenant_id": "sunrise", "columns": valid},
        {"dataset": "students", "columns": []},
    ]
    for payload in bad_payloads:
        with pytest.raises(ContractValidationError):
            normalize_suggestion_payload(payload, path_tenant="green_valley")

    normalized = normalize_suggestion_payload(
        {"dataset": "students", "tenant_id": "green_valley", "columns": valid},
        path_tenant="green_valley",
    )
    assert normalized["dataset"] == "students"
    assert normalized["columns"][0]["empty_values"] == []


def test_date_column_requires_a_valid_format():
    with pytest.raises(ContractValidationError):
        normalize_suggestion_payload(
            {"dataset": "students", "columns": [col("Date", "date", "date")]},
            path_tenant="green_valley",
        )


def test_approval_overrides_merge_by_source_name_only():
    base = [
        col("Roll_No", "student_id", "integer", part_of_id=True),
        col("Section", "section"),
    ]
    approval = normalize_approval_payload(
        {
            "approved_by": "teacher",
            "columns": [
                {"source_name": "Roll_No", "type": "text"},
                {"source_name": "Section", "part_of_id": True},
            ],
        }
    )
    merged = merge_overrides(base, approval["columns"])
    assert [c["source_name"] for c in merged] == ["Roll_No", "Section"]
    assert merged[0]["type"] == "text"
    assert merged[0]["meaning"] == "student_id"
    assert merged[1]["part_of_id"] is True

    with pytest.raises(ContractValidationError):
        merge_overrides(base, [{"source_name": "Missing", "type": "text"}])

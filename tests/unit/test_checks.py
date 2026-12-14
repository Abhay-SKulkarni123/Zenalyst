import pytest

from app.domain.checks import (
    check_column_exists,
    check_date_ambiguous,
    check_id_not_empty,
    check_id_present,
    check_id_unique,
    check_leading_zeros,
    check_not_empty,
    check_type_cast,
)


def rows(values, source_name="v", source_file="f.csv"):
    return [
        {"source_file": source_file, "source_row": i + 1, "row_data": {source_name: v}}
        for i, v in enumerate(values)
    ]


def test_column_exists_pass_and_fail():
    r = rows(["1", "2"])
    ok = check_column_exists(r, "v")
    bad = check_column_exists(r, "missing")
    assert ok["check"] == "column_exists" and ok["column"] == "v"
    assert ok["passed"] is True and ok["checked"] == 1 and ok["failed"] == 0
    assert bad["passed"] is False and bad["failed"] == 1
    assert bad["sample_rows"] == []


def test_type_cast_integer_counts_non_empty_and_threshold():
    # 1 bad of 1000 => exactly 0.001 passes
    values = ["1"] * 999 + ["AB"]
    r = rows(values)
    res = check_type_cast(r, source_name="v", col_type="integer")
    assert res["checked"] == 1000
    assert res["failed"] == 1
    assert res["failure_rate"] == pytest.approx(0.001)
    assert res["passed"] is True


def test_type_cast_above_threshold_fails():
    # 2 bad of 1000 => 0.002 fails
    values = ["1"] * 998 + ["AB", "x"]
    r = rows(values)
    res = check_type_cast(r, source_name="v", col_type="integer")
    assert res["failure_rate"] == pytest.approx(0.002)
    assert res["passed"] is False


def test_type_cast_ignores_empty_and_respects_empty_values():
    r = rows(["1", "", "  ", None, "AB", "NA", "2"])
    res = check_type_cast(r, source_name="v", col_type="integer", empty_values=["NA"])
    # non-empty checked are 1, AB, 2 => 3 checked, AB fails
    assert res["checked"] == 3
    assert res["failed"] == 1
    assert res["passed"] is False


def test_type_cast_samples_are_ordered_and_limited_to_10():
    # failing rows at 20,19,...,1 out of order insertion
    r = [
        {"source_file": "b.csv", "source_row": 5, "row_data": {"v": "bad"}},
        {"source_file": "a.csv", "source_row": 20, "row_data": {"v": "bad"}},
        {"source_file": "a.csv", "source_row": 2, "row_data": {"v": "bad"}},
    ] + [
        {"source_file": "a.csv", "source_row": i, "row_data": {"v": "bad"}}
        for i in range(3, 12)
    ]
    res = check_type_cast(r, source_name="v", col_type="integer")
    assert res["failed"] == 12
    assert len(res["sample_rows"]) == 10
    assert res["sample_rows"][0] == {"source_file": "a.csv", "source_row": 2}
    assert res["sample_rows"][-1] == {"source_file": "a.csv", "source_row": 11}


def test_type_cast_date_uses_format_and_trim():
    r = rows([" 05/07/2026 ", "2026-07-05", "31/04/2026", ""])
    res = check_type_cast(r, source_name="v", col_type="date", fmt="DD/MM/YYYY")
    assert res["checked"] == 3
    assert res["failed"] == 2


def test_leading_zeros_check():
    r = rows(["000123", "0", "0.5", "7.5", "001", ""])
    res = check_leading_zeros(r, source_name="v")
    assert res["checked"] == 5
    assert res["failed"] == 2
    assert res["passed"] is False
    assert res["sample_rows"] == [
        {"source_file": "f.csv", "source_row": 1},
        {"source_file": "f.csv", "source_row": 5},
    ]


def test_date_ambiguous_fails_when_all_checked_ambiguous():
    r = rows(["01/02/2026", "03/04/2026", "05/06/2026"], source_name="Date")
    res = check_date_ambiguous(r, source_name="Date", fmt="DD/MM/YYYY")
    assert res["checked"] == 3
    assert res["failed"] == 3
    assert res["passed"] is False


def test_date_ambiguous_passes_when_some_unambiguous():
    # 13/07 is unambiguous for DD/MM/YYYY
    r = rows(["01/02/2026", "13/07/2026"], source_name="Date")
    res = check_date_ambiguous(r, source_name="Date", fmt="DD/MM/YYYY")
    assert res["checked"] == 2
    assert res["failed"] == 1
    assert res["passed"] is True


def test_date_ambiguous_ignores_values_not_convertible_by_suggested_format():
    # second value is not convertible by DD/MM/YYYY, so it is not checked
    r = rows(["01/02/2026", "2026-02-01", ""], source_name="Date")
    res = check_date_ambiguous(r, source_name="Date", fmt="DD/MM/YYYY")
    assert res["checked"] == 1
    assert res["failed"] == 1
    assert res["passed"] is False


def test_date_ambiguous_same_day_month_is_not_ambiguous_when_swap_is_same_date():
    # 07/07/2026 parses under both DD/MM and MM/DD, but the calendar date is identical.
    r = rows(["07/07/2026"], source_name="Date")
    res = check_date_ambiguous(r, source_name="Date", fmt="DD/MM/YYYY")
    assert res["checked"] == 1
    assert res["failed"] == 0
    assert res["passed"] is True


def test_date_ambiguous_no_checked_values_passes():
    r = rows(["not-a-date", ""], source_name="Date")
    res = check_date_ambiguous(r, source_name="Date", fmt="DD/MM/YYYY")
    assert res["checked"] == 0
    assert res["failed"] == 0
    assert res["passed"] is True


def test_not_empty_reports_missing_none_whitespace_and_empty_values():
    r = [
        {"source_file": "f.csv", "source_row": 1, "row_data": {"v": "ok"}},
        {"source_file": "f.csv", "source_row": 2, "row_data": {"v": ""}},
        {"source_file": "f.csv", "source_row": 3, "row_data": {"v": "   "}},
        {"source_file": "f.csv", "source_row": 4, "row_data": {"v": None}},
        {"source_file": "f.csv", "source_row": 5, "row_data": {}},
        {"source_file": "f.csv", "source_row": 6, "row_data": {"v": "AB"}},
    ]
    res = check_not_empty(r, source_name="v", empty_values=["AB"])
    assert res["checked"] == 6
    assert res["failed"] == 5
    assert res["passed"] is False
    assert [s["source_row"] for s in res["sample_rows"]] == [2, 3, 4, 5, 6]


def test_id_present():
    assert check_id_present([{"part_of_id": False}])["passed"] is False
    assert check_id_present([{"part_of_id": True}])["passed"] is True


def test_id_not_empty_and_unique_only_when_id_exists():
    cols = [{"source_name": "a", "part_of_id": False}]
    assert check_id_not_empty([], cols) is None
    assert check_id_unique([], cols) is None


def test_id_not_empty_composite():
    cols = [
        {"source_name": "a", "part_of_id": True, "empty_values": []},
        {"source_name": "b", "part_of_id": True, "empty_values": ["NA"]},
    ]
    r = [
        {"source_file": "f", "source_row": 1, "row_data": {"a": "1", "b": "2"}},
        {"source_file": "f", "source_row": 2, "row_data": {"a": "", "b": "2"}},
        {"source_file": "f", "source_row": 3, "row_data": {"a": "1", "b": "NA"}},
        {"source_file": "f", "source_row": 4, "row_data": {"a": "1"}},
    ]
    res = check_id_not_empty(r, cols)
    assert res["checked"] == 4
    assert res["failed"] == 3
    assert [s["source_row"] for s in res["sample_rows"]] == [2, 3, 4]


def test_id_unique_ignores_empty_ids_and_uses_source_order():
    cols = [
        {"source_name": "a", "part_of_id": True, "empty_values": []},
        {"source_name": "b", "part_of_id": True, "empty_values": []},
    ]
    r = [
        {"source_file": "b.csv", "source_row": 1, "row_data": {"a": "1", "b": "x"}},
        {"source_file": "a.csv", "source_row": 2, "row_data": {"a": "1", "b": "x"}},
        {"source_file": "a.csv", "source_row": 1, "row_data": {"a": "1", "b": "x"}},  # earliest
        {"source_file": "a.csv", "source_row": 3, "row_data": {"a": "", "b": "x"}},  # empty id excluded
        {"source_file": "a.csv", "source_row": 4, "row_data": {"a": "1", "b": "y"}},
    ]
    res = check_id_unique(r, cols)
    assert res["checked"] == 4  # empty excluded
    assert res["failed"] == 2
    # first in source order is a.csv row 1; duplicates are a.csv row 2 and b.csv row 1
    assert res["sample_rows"] == [
        {"source_file": "a.csv", "source_row": 2},
        {"source_file": "b.csv", "source_row": 1},
    ]


def test_id_unique_composite_key_uses_trimmed_values():
    cols = [
        {"source_name": "a", "part_of_id": True, "empty_values": []},
        {"source_name": "b", "part_of_id": True, "empty_values": []},
    ]
    r = [
        {"source_file": "f", "source_row": 1, "row_data": {"a": " 001 ", "b": "A"}},
        {"source_file": "f", "source_row": 2, "row_data": {"a": "001", "b": "A"}},
    ]
    res = check_id_unique(r, cols)
    assert res["failed"] == 1
    assert res["sample_rows"] == [{"source_file": "f", "source_row": 2}]

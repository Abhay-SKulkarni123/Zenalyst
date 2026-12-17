from app.domain.validation import data_checks_pass, decide, evaluate_suggestion


def row(source_row, row_data, source_file="f.csv"):
    return {"source_file": source_file, "source_row": source_row, "row_data": row_data}


def test_evaluate_suggestion_orders_column_checks_then_table_checks():
    rows = [row(1, {"id": "1", "name": "Ada"})]
    columns = [
        {"source_name": "id", "meaning": "student_id", "type": "integer", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "name", "meaning": "student_name", "type": "text", "can_be_empty": False, "part_of_id": False, "empty_values": []},
    ]
    result = evaluate_suggestion(rows, columns)
    names = [(c["check"], c["column"]) for c in result["checks"]]
    assert names == [
        ("column_exists", "id"),
        ("type_cast", "id"),
        ("leading_zeros", "id"),
        ("not_empty", "id"),
        ("column_exists", "name"),
        ("not_empty", "name"),
        ("id_present", None),
        ("id_not_empty", None),
        ("id_unique", None),
    ]


def test_evaluate_suggestion_includes_date_ambiguous_for_ambiguous_formats_only():
    rows = [row(1, {"d": "01/02/2026", "d2": "2026-02-01"})]
    columns = [
        {"source_name": "d", "type": "date", "format": "DD/MM/YYYY", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "d2", "type": "date", "format": "YYYY-MM-DD", "can_be_empty": True, "part_of_id": False, "empty_values": []},
    ]
    result = evaluate_suggestion(rows, columns)
    names = [(c["check"], c["column"]) for c in result["checks"]]
    assert ("date_ambiguous", "d") in names
    assert ("date_ambiguous", "d2") not in names


def test_decide_rejected_when_column_missing():
    checks = [
        {"check": "column_exists", "column": "x", "passed": False},
        {"check": "not_empty", "column": "x", "passed": False},
    ]
    assert decide(checks) == "rejected"


def test_decide_needs_review_on_failed_judgement_or_person_required():
    checks = [
        {"check": "column_exists", "column": "x", "passed": True},
        {"check": "leading_zeros", "column": "x", "passed": False},
    ]
    assert decide(checks) == "needs_review"
    passing = [{"check": "column_exists", "column": "x", "passed": True}]
    assert decide(passing, person_required=True) == "needs_review"


def test_decide_approved_when_all_pass():
    checks = [
        {"check": "column_exists", "column": "x", "passed": True},
        {"check": "type_cast", "column": "x", "passed": True},
        {"check": "id_present", "column": None, "passed": True},
        {"check": "id_unique", "column": None, "passed": True},
    ]
    assert decide(checks) == "approved"


def test_data_checks_pass_ignores_judgement_failures():
    checks = [
        {"check": "column_exists", "column": "x", "passed": True},
        {"check": "type_cast", "column": "x", "passed": True},
        {"check": "leading_zeros", "column": "x", "passed": False},
        {"check": "date_ambiguous", "column": "d", "passed": False},
        {"check": "not_empty", "column": "x", "passed": True},
        {"check": "id_present", "column": None, "passed": True},
        {"check": "id_not_empty", "column": None, "passed": True},
        {"check": "id_unique", "column": None, "passed": True},
    ]
    assert data_checks_pass(checks) is True
    checks_bad = checks + [{"check": "id_unique", "column": None, "passed": False}]
    assert data_checks_pass(checks_bad) is False


def test_evaluate_suggestion_overall_result():
    rows = [
        row(1, {"id": "0001", "age": "10"}),
        row(2, {"id": "0002", "age": "bad"}),
    ]
    columns = [
        {"source_name": "id", "type": "integer", "can_be_empty": False, "part_of_id": True, "empty_values": []},
        {"source_name": "age", "type": "integer", "can_be_empty": True, "part_of_id": False, "empty_values": []},
    ]
    result = evaluate_suggestion(rows, columns)
    assert result["decision"] == "needs_review"
    by_key = {(c["check"], c["column"]): c for c in result["checks"]}
    assert by_key[("leading_zeros", "id")]["failed"] == 2
    assert by_key[("type_cast", "age")]["failed"] == 1

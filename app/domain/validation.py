"""Suggestion validation orchestration.

This module composes pure check functions into the full check list and an
overall decision. It does not perform persistence or HTTP handling.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .checks import (
    check_column_exists,
    check_date_ambiguous,
    check_id_not_empty,
    check_id_present,
    check_id_unique,
    check_leading_zeros,
    check_not_empty,
    check_type_cast,
)

DATA_CHECKS = {
    "column_exists",
    "type_cast",
    "not_empty",
    "id_unique",
    "id_not_empty",
    "id_present",
}
JUDGEMENT_CHECKS = {"leading_zeros", "date_ambiguous"}
AMBIGUOUS_DATE_FORMATS = {"DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY"}


def evaluate_suggestion(
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Run all applicable checks and return checks + decision.

    Check ordering follows OpenAPI:
    - column checks in suggestion column order
    - then table-level checks
    """
    checks: list[dict[str, Any]] = []

    for col in columns:
        source_name = col["source_name"]
        col_type = col["type"]
        fmt = col.get("format")
        empty_values = col.get("empty_values") or []
        can_be_empty = bool(col.get("can_be_empty"))

        checks.append(check_column_exists(rows, source_name))

        if col_type != "text":
            checks.append(
                check_type_cast(
                    rows,
                    source_name=source_name,
                    col_type=col_type,
                    fmt=fmt,
                    empty_values=empty_values,
                )
            )

        if col_type in {"integer", "decimal"}:
            checks.append(
                check_leading_zeros(
                    rows,
                    source_name=source_name,
                    empty_values=empty_values,
                )
            )

        if col_type == "date" and fmt in AMBIGUOUS_DATE_FORMATS:
            checks.append(
                check_date_ambiguous(
                    rows,
                    source_name=source_name,
                    fmt=fmt,
                    empty_values=empty_values,
                )
            )

        if not can_be_empty:
            checks.append(
                check_not_empty(
                    rows,
                    source_name=source_name,
                    empty_values=empty_values,
                )
            )

    checks.append(check_id_present(columns))
    id_not_empty = check_id_not_empty(rows, columns)
    if id_not_empty is not None:
        checks.append(id_not_empty)
    id_unique = check_id_unique(rows, columns)
    if id_unique is not None:
        checks.append(id_unique)

    return {
        "checks": checks,
        "decision": decide(checks),
    }


def decide(checks: Sequence[Mapping[str, Any]], *, person_required: bool = False) -> str:
    """Return approved/needs_review/rejected per contract rules.

    - rejected if a suggested column appears in none of the dataset's raw rows
      (column_exists fails)
    - needs_review if any other check fails, or if the change needs a person
    - approved otherwise
    """
    for check in checks:
        if check["check"] == "column_exists" and not check["passed"]:
            return "rejected"

    if person_required:
        return "needs_review"

    for check in checks:
        if not check["passed"]:
            return "needs_review"

    return "approved"


def data_checks_pass(checks: Sequence[Mapping[str, Any]]) -> bool:
    """Used by approval flow: only data checks must pass on approval."""
    return all(check["passed"] for check in checks if check["check"] in DATA_CHECKS)

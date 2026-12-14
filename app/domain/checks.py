"""Check implementations for SchoolSync suggestion validation.

The functions here are pure/deterministic and operate on in-memory rows.
Row inputs are mappings with at least `source_file`, `source_row`, and
`row_data` (mapping of source column names to raw string values).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .casting import (
    AMBIGUOUS_DATE_FORMATS,
    cast_value,
    has_leading_zero,
    is_ambiguous_date_value,
)
from .normalization import get_raw_value, is_empty, normalize_text

TYPE_CAST_THRESHOLD = 0.001
MAX_SAMPLE_ROWS = 10


@dataclass(frozen=True)
class RowRef:
    source_file: str
    source_row: int

    def as_dict(self) -> dict[str, Any]:
        return {"source_file": self.source_file, "source_row": self.source_row}


def _row_ref(row: Mapping[str, Any]) -> RowRef:
    return RowRef(str(row["source_file"]), int(row["source_row"]))


def _sample_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted((_row_ref(r) for r in rows), key=lambda r: (r.source_file, r.source_row))
    return [r.as_dict() for r in ordered[:MAX_SAMPLE_ROWS]]


def _check(
    *,
    check: str,
    column: str | None,
    checked: int,
    failed: int,
    passed: bool,
    failing_rows: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    failing_rows = failing_rows or []
    failure_rate = (failed / checked) if checked > 0 else 0.0
    return {
        "check": check,
        "column": column,
        "passed": passed,
        "checked": checked,
        "failed": failed,
        "failure_rate": failure_rate,
        "sample_rows": _sample_rows(failing_rows),
    }


def check_column_exists(rows: Sequence[Mapping[str, Any]], source_name: str) -> dict[str, Any]:
    exists = any(source_name in (row.get("row_data") or {}) for row in rows)
    return _check(
        check="column_exists",
        column=source_name,
        checked=1,
        failed=0 if exists else 1,
        passed=exists,
        failing_rows=[],
    )


def _iter_non_empty_values(
    rows: Sequence[Mapping[str, Any]],
    source_name: str,
    empty_values: list[str] | None,
):
    for row in rows:
        raw = get_raw_value(row.get("row_data") or {}, source_name)
        if is_empty(raw, empty_values):
            continue
        yield row, raw


def check_type_cast(
    rows: Sequence[Mapping[str, Any]],
    *,
    source_name: str,
    col_type: str,
    fmt: str | None = None,
    empty_values: list[str] | None = None,
) -> dict[str, Any]:
    """Type cast check. Applies to non-text types per assignment/OpenAPI."""
    checked = 0
    failing: list[Mapping[str, Any]] = []
    for row, raw in _iter_non_empty_values(rows, source_name, empty_values):
        checked += 1
        result = cast_value(raw, col_type, fmt)
        if not result.ok:
            failing.append(row)
    failed = len(failing)
    failure_rate = (failed / checked) if checked > 0 else 0.0
    # OpenAPI: "passes if failure_rate <= 0.001"
    passed = failure_rate <= TYPE_CAST_THRESHOLD
    return _check(
        check="type_cast",
        column=source_name,
        checked=checked,
        failed=failed,
        passed=passed,
        failing_rows=failing,
    )


def check_leading_zeros(
    rows: Sequence[Mapping[str, Any]],
    *,
    source_name: str,
    empty_values: list[str] | None = None,
) -> dict[str, Any]:
    checked = 0
    failing: list[Mapping[str, Any]] = []
    for row, raw in _iter_non_empty_values(rows, source_name, empty_values):
        checked += 1
        if has_leading_zero(raw):
            failing.append(row)
    failed = len(failing)
    return _check(
        check="leading_zeros",
        column=source_name,
        checked=checked,
        failed=failed,
        passed=failed == 0,
        failing_rows=failing,
    )


def check_date_ambiguous(
    rows: Sequence[Mapping[str, Any]],
    *,
    source_name: str,
    fmt: str,
    empty_values: list[str] | None = None,
) -> dict[str, Any]:
    """Date ambiguity check.

    Looks only at values that convert with the suggested format (checked).
    A value is ambiguous if it is also a valid date with day and month swapped.
    Fails if checked > 0 and every checked value is ambiguous.
    """
    checked = 0
    failing: list[Mapping[str, Any]] = []
    for row, raw in _iter_non_empty_values(rows, source_name, empty_values):
        normalized = normalize_text(raw)
        # normalize_text returns None only for missing; missing was filtered.
        if normalized is None:
            continue
        ambiguous = is_ambiguous_date_value(normalized, fmt)
        if ambiguous is None:
            # Does not convert with suggested format; not checked.
            continue
        checked += 1
        if ambiguous:
            failing.append(row)
    failed = len(failing)
    passed = not (checked > 0 and failed == checked)
    return _check(
        check="date_ambiguous",
        column=source_name,
        checked=checked,
        failed=failed,
        passed=passed,
        failing_rows=failing,
    )


def check_not_empty(
    rows: Sequence[Mapping[str, Any]],
    *,
    source_name: str,
    empty_values: list[str] | None = None,
) -> dict[str, Any]:
    failing: list[Mapping[str, Any]] = []
    for row in rows:
        raw = get_raw_value(row.get("row_data") or {}, source_name)
        if is_empty(raw, empty_values):
            failing.append(row)
    checked = len(rows)
    failed = len(failing)
    return _check(
        check="not_empty",
        column=source_name,
        checked=checked,
        failed=failed,
        passed=failed == 0,
        failing_rows=failing,
    )


def check_id_present(columns: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    has_id = any(bool(col.get("part_of_id")) for col in columns)
    return _check(
        check="id_present",
        column=None,
        checked=1,
        failed=0 if has_id else 1,
        passed=has_id,
        failing_rows=[],
    )


def _id_columns(columns: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [c for c in columns if bool(c.get("part_of_id"))]


def check_id_not_empty(
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Rows where any ID column is empty. Reported only when an ID exists."""
    id_cols = _id_columns(columns)
    if not id_cols:
        return None
    failing: list[Mapping[str, Any]] = []
    for row in rows:
        row_data = row.get("row_data") or {}
        row_has_empty_id = False
        for col in id_cols:
            raw = get_raw_value(row_data, col["source_name"])
            if is_empty(raw, col.get("empty_values")):
                row_has_empty_id = True
                break
        if row_has_empty_id:
            failing.append(row)
    checked = len(rows)
    failed = len(failing)
    return _check(
        check="id_not_empty",
        column=None,
        checked=checked,
        failed=failed,
        passed=failed == 0,
        failing_rows=failing,
    )


def _composite_id_key(
    row: Mapping[str, Any],
    id_cols: Sequence[Mapping[str, Any]],
) -> tuple[str, ...] | None:
    """Return composite ID tuple, or None if any ID value is empty."""
    row_data = row.get("row_data") or {}
    parts: list[str] = []
    for col in id_cols:
        raw = get_raw_value(row_data, col["source_name"])
        if is_empty(raw, col.get("empty_values")):
            return None
        normalized = normalize_text(raw)
        # normalize_text only None for missing; missing is empty and handled above.
        parts.append("" if normalized is None else normalized)
    return tuple(parts)


def check_id_unique(
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Duplicate ID rows in source_file, source_row order.

    Rows with an empty ID value are left out (id_not_empty counts them).
    checked = rows with a full ID.
    """
    id_cols = _id_columns(columns)
    if not id_cols:
        return None

    # Evaluate in source order as specified.
    ordered_rows = sorted(rows, key=lambda r: (_row_ref(r).source_file, _row_ref(r).source_row))
    seen: set[tuple[str, ...]] = set()
    checked = 0
    failing: list[Mapping[str, Any]] = []
    for row in ordered_rows:
        key = _composite_id_key(row, id_cols)
        if key is None:
            continue
        checked += 1
        if key in seen:
            failing.append(row)
        else:
            seen.add(key)
    failed = len(failing)
    return _check(
        check="id_unique",
        column=None,
        checked=checked,
        failed=failed,
        passed=failed == 0,
        failing_rows=failing,
    )

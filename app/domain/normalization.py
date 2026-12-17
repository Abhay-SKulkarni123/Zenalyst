"""Normalization helpers for SchoolSync schema validation.

Rules (from OpenAPI / assignment):
- "Empty" means a value that is missing from the row, is only whitespace,
  or (after trimming) equals one of the column's `empty_values`.
- Text values are trimmed of surrounding whitespace.
- Converting values (casting), used by checks and builds alike. Values are
  trimmed first.
"""

from __future__ import annotations

from typing import Any, Mapping

MISSING = object()


def is_missing(raw_value: Any) -> bool:
    """True when a row_data value is considered missing."""
    return raw_value is MISSING or raw_value is None


def normalize_text(raw_value: Any) -> str | None:
    """Trim surrounding whitespace; return None for missing values.

    Non-string values are converted to string before trimming so the engine can
    operate on already-decoded JSON values, but real raw_records values are
    strings.
    """
    if is_missing(raw_value):
        return None
    if isinstance(raw_value, str):
        return raw_value.strip()
    # Defensive: preserve a stable string form for unexpected types.
    return str(raw_value).strip()


def is_empty(raw_value: Any, empty_values: list[str] | None = None) -> bool:
    """Return True when the value is empty under the assignment rules."""
    normalized = normalize_text(raw_value)
    if normalized is None:
        return True
    if normalized == "":
        return True
    if empty_values:
        return normalized in empty_values
    return False


def get_raw_value(row_data: Mapping[str, Any] | None, source_name: str) -> Any:
    """Return the raw value for source_name, or MISSING when absent."""
    if row_data is None:
        return MISSING
    if source_name not in row_data:
        return MISSING
    return row_data[source_name]


def get_normalized_value(
    row_data: Mapping[str, Any] | None,
    source_name: str,
) -> str | None:
    """Return trimmed string value, or None when missing."""
    return normalize_text(get_raw_value(row_data, source_name))

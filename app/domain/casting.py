"""Type conversion/casting rules for SchoolSync.

All rules follow OpenAPI exactly. Values are trimmed before conversion.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import re
from typing import Any

from .normalization import normalize_text

SUPPORTED_TYPES = {"text", "integer", "decimal", "date", "boolean"}
SUPPORTED_DATE_FORMATS = {
    "DD/MM/YYYY": "%d/%m/%Y",
    "MM/DD/YYYY": "%m/%d/%Y",
    "DD-MM-YYYY": "%d-%m-%Y",
    "MM-DD-YYYY": "%m-%d-%Y",
    "YYYY-MM-DD": "%Y-%m-%d",
    "DD-Mon-YYYY": "%d-%b-%Y",
}
AMBIGUOUS_DATE_FORMATS = {
    "DD/MM/YYYY": "MM/DD/YYYY",
    "MM/DD/YYYY": "DD/MM/YYYY",
    "DD-MM-YYYY": "MM-DD-YYYY",
    "MM-DD-YYYY": "DD-MM-YYYY",
}

_INTEGER_RE = re.compile(r"^[+-]?\d+$")
# Optional sign, digits with optional fractional part, e.g. 78.5, .5, 100
_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_LEADING_ZERO_RE = re.compile(r"^[+-]?0\d")
_BOOLEAN_TRUE = {"y", "yes", "true", "t", "1"}
_BOOLEAN_FALSE = {"n", "no", "false", "f", "0"}


@dataclass(frozen=True)
class CastResult:
    ok: bool
    value: Any = None
    normalized: str | None = None
    reason: str | None = None


def cast_text(raw_value: Any) -> CastResult:
    normalized = normalize_text(raw_value)
    if normalized is None:
        return CastResult(False, None, None, "missing")
    return CastResult(True, normalized, normalized, None)


def cast_integer(raw_value: Any) -> CastResult:
    normalized = normalize_text(raw_value)
    if normalized is None:
        return CastResult(False, None, None, "missing")
    if normalized == "":
        return CastResult(False, None, normalized, "empty")
    if not _INTEGER_RE.fullmatch(normalized):
        return CastResult(False, None, normalized, "invalid_integer")
    try:
        value = int(normalized, 10)
    except ValueError:
        return CastResult(False, None, normalized, "invalid_integer")
    return CastResult(True, value, normalized, None)


def cast_decimal(raw_value: Any) -> CastResult:
    normalized = normalize_text(raw_value)
    if normalized is None:
        return CastResult(False, None, None, "missing")
    if normalized == "":
        return CastResult(False, None, normalized, "empty")
    if not _DECIMAL_RE.fullmatch(normalized):
        return CastResult(False, None, normalized, "invalid_decimal")
    try:
        value = Decimal(normalized)
    except InvalidOperation:
        return CastResult(False, None, normalized, "invalid_decimal")
    return CastResult(True, value, normalized, None)


def cast_boolean(raw_value: Any) -> CastResult:
    normalized = normalize_text(raw_value)
    if normalized is None:
        return CastResult(False, None, None, "missing")
    if normalized == "":
        return CastResult(False, None, normalized, "empty")
    lowered = normalized.lower()
    if lowered in _BOOLEAN_TRUE:
        return CastResult(True, True, normalized, None)
    if lowered in _BOOLEAN_FALSE:
        return CastResult(True, False, normalized, None)
    return CastResult(False, None, normalized, "invalid_boolean")


def _parse_date_with_format(normalized: str, fmt: str) -> date | None:
    pattern = SUPPORTED_DATE_FORMATS.get(fmt)
    if pattern is None:
        return None
    # strptime is permissive about some cases on some platforms; enforce strict
    # round-trip to require an exact format and a real calendar date.
    from datetime import datetime

    try:
        parsed = datetime.strptime(normalized, pattern)
    except ValueError:
        return None
    # Round-trip check rejects values that parse loosely (e.g. missing
    # zero-padding). For DD-Mon-YYYY we also require the exact month
    # abbreviation casing/format produced by strftime (e.g. "05-Jul-2026").
    if parsed.strftime(pattern) != normalized:
        return None
    return parsed.date()


def cast_date(raw_value: Any, fmt: str | None) -> CastResult:
    normalized = normalize_text(raw_value)
    if normalized is None:
        return CastResult(False, None, None, "missing")
    if normalized == "":
        return CastResult(False, None, normalized, "empty")
    if fmt is None or fmt not in SUPPORTED_DATE_FORMATS:
        return CastResult(False, None, normalized, "invalid_date_format")
    parsed = _parse_date_with_format(normalized, fmt)
    if parsed is None:
        return CastResult(False, None, normalized, "invalid_date")
    return CastResult(True, parsed, normalized, None)


def cast_value(raw_value: Any, col_type: str, fmt: str | None = None) -> CastResult:
    if col_type == "text":
        return cast_text(raw_value)
    if col_type == "integer":
        return cast_integer(raw_value)
    if col_type == "decimal":
        return cast_decimal(raw_value)
    if col_type == "boolean":
        return cast_boolean(raw_value)
    if col_type == "date":
        return cast_date(raw_value, fmt)
    return CastResult(False, None, normalize_text(raw_value), "unsupported_type")


def has_leading_zero(raw_value: Any) -> bool:
    """True for values like 000123 or 07.5; false for 0 or 0.5.

    The check applies to non-empty values as defined by the caller.
    """
    normalized = normalize_text(raw_value)
    if normalized is None:
        return False
    return bool(_LEADING_ZERO_RE.match(normalized))


def is_ambiguous_date_value(normalized: str, fmt: str) -> bool | None:
    """Return True/False when convertible under fmt; None when not convertible.

    A value is genuinely ambiguous only when it parses with the suggested
    format, also parses with the swapped day/month format, and the two parses
    produce different calendar dates. Same day/month values (e.g. 07/07/2026)
    are not ambiguous.
    """
    parsed = _parse_date_with_format(normalized, fmt)
    if parsed is None:
        return None
    swapped_fmt = AMBIGUOUS_DATE_FORMATS.get(fmt)
    if swapped_fmt is None:
        return False
    swapped = _parse_date_with_format(normalized, swapped_fmt)
    if swapped is None:
        return False
    return swapped != parsed

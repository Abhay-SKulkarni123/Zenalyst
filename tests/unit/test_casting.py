from datetime import date
from decimal import Decimal

import pytest

from app.domain.casting import cast_boolean, cast_date, cast_decimal, cast_integer, cast_text, cast_value, has_leading_zero, is_ambiguous_date_value


def test_cast_text_trims_and_allows_empty_string():
    assert cast_text("  hello  ").ok is True
    assert cast_text("  hello  ").value == "hello"
    assert cast_text("").ok is True
    assert cast_text("   ").value == ""
    assert cast_text(None).ok is False


@pytest.mark.parametrize("raw,expected", [
    ("0", 0),
    ("0078", 78),
    ("-12", -12),
    ("+7", 7),
    ("  42  ", 42),
])
def test_cast_integer_valid(raw, expected):
    res = cast_integer(raw)
    assert res.ok is True
    assert res.value == expected


@pytest.mark.parametrize("raw", ["", "  ", "1.0", "1,000", "AB", "--1", "+", "12a", None])
def test_cast_integer_invalid(raw):
    assert cast_integer(raw).ok is False


@pytest.mark.parametrize("raw,expected", [
    ("78.5", Decimal("78.5")),
    (".5", Decimal(".5")),
    ("100", Decimal("100")),
    ("-0.25", Decimal("-0.25")),
    ("+3.0", Decimal("3.0")),
    ("  1.20  ", Decimal("1.20")),
])
def test_cast_decimal_valid(raw, expected):
    res = cast_decimal(raw)
    assert res.ok is True
    assert res.value == expected


@pytest.mark.parametrize("raw", ["", " ", "1,000", "1.2.3", ".", "+.", "AB", None])
def test_cast_decimal_invalid(raw):
    assert cast_decimal(raw).ok is False


@pytest.mark.parametrize("raw,expected", [
    ("Y", True), ("y", True), ("yes", True), ("TRUE", True), ("t", True), ("1", True),
    ("N", False), ("n", False), ("no", False), ("FALSE", False), ("f", False), ("0", False),
    ("  Yes  ", True), ("  n  ", False),
])
def test_cast_boolean_valid(raw, expected):
    res = cast_boolean(raw)
    assert res.ok is True
    assert res.value is expected


@pytest.mark.parametrize("raw", ["", " ", "2", "yep", "nope", "10", None])
def test_cast_boolean_invalid(raw):
    assert cast_boolean(raw).ok is False


@pytest.mark.parametrize("fmt,raw,expected", [
    ("DD/MM/YYYY", "05/07/2026", date(2026, 7, 5)),
    ("MM/DD/YYYY", "07/05/2026", date(2026, 7, 5)),
    ("DD-MM-YYYY", "05-07-2026", date(2026, 7, 5)),
    ("MM-DD-YYYY", "07-05-2026", date(2026, 7, 5)),
    ("YYYY-MM-DD", "2026-07-05", date(2026, 7, 5)),
    ("DD-Mon-YYYY", "05-Jul-2026", date(2026, 7, 5)),
])
def test_cast_date_supported_formats(fmt, raw, expected):
    res = cast_date(raw, fmt)
    assert res.ok is True
    assert res.value == expected


@pytest.mark.parametrize("fmt,raw", [
    ("DD/MM/YYYY", "31/04/2026"),  # invalid calendar date
    ("DD/MM/YYYY", "2026-07-05"),  # wrong format
    ("MM/DD/YYYY", "31/04/2026"),
    ("YYYY-MM-DD", "05/07/2026"),
    ("DD-Mon-YYYY", "05-July-2026"),
    ("DD-Mon-YYYY", "05-jul-2026"),  # wrong month abbreviation casing
    ("DD-Mon-YYYY", "05-JUL-2026"),  # wrong month abbreviation casing
    ("DD/MM/YYYY", "5/7/2026"),
    ("DD/MM/YYYY", ""),
    (None, "05/07/2026"),
    ("BAD", "05/07/2026"),
])
def test_cast_date_invalid(fmt, raw):
    assert cast_date(raw, fmt).ok is False


def test_cast_value_dispatch_and_unsupported():
    assert cast_value("x", "text").ok is True
    assert cast_value("1", "integer").value == 1
    assert cast_value("1.5", "decimal").value == Decimal("1.5")
    assert cast_value("Y", "boolean").value is True
    assert cast_value("05/07/2026", "date", "DD/MM/YYYY").value == date(2026, 7, 5)
    bad = cast_value("x", "unknown")
    assert bad.ok is False
    assert bad.reason == "unsupported_type"


@pytest.mark.parametrize("raw,expected", [
    ("000123", True),
    ("0078", True),
    ("07.5", True),
    ("-012", True),
    ("0", False),
    ("0.5", False),
    ("000", True),  # leading zero followed by digit? "000" has 0 then 0 -> matches pattern
    ("123", False),
])
def test_has_leading_zero(raw, expected):
    assert has_leading_zero(raw) is expected


def test_has_leading_zero_none_and_blank():
    assert has_leading_zero(None) is False


def test_date_ambiguity_helper():
    assert is_ambiguous_date_value("05/07/2026", "DD/MM/YYYY") is True
    assert is_ambiguous_date_value("13/07/2026", "DD/MM/YYYY") is False
    assert is_ambiguous_date_value("31/04/2026", "DD/MM/YYYY") is None  # invalid under suggested format
    assert is_ambiguous_date_value("2026-07-05", "YYYY-MM-DD") is False
    assert is_ambiguous_date_value("07/07/2026", "DD/MM/YYYY") is False  # swapped parse gives same date

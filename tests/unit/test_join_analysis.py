from __future__ import annotations

import pytest

from app.domain.join_service import classify_kind, compute_match_rate, is_safe


def test_classify_kind_from_uniqueness_flags():
    assert classify_kind(left_unique=True, right_unique=True) == "one_to_one"
    assert classify_kind(left_unique=True, right_unique=False) == "one_to_many"
    assert classify_kind(left_unique=False, right_unique=True) == "many_to_one"
    assert classify_kind(left_unique=False, right_unique=False) == "many_to_many"


def test_match_rate_uses_left_non_empty_denominator():
    assert compute_match_rate(matched_left_rows=95, left_non_empty_rows=100) == pytest.approx(0.95)
    assert compute_match_rate(matched_left_rows=1, left_non_empty_rows=2) == pytest.approx(0.5)
    assert compute_match_rate(matched_left_rows=0, left_non_empty_rows=10) == 0.0


def test_match_rate_zero_denominator_is_deterministic():
    assert compute_match_rate(matched_left_rows=0, left_non_empty_rows=0) == 0.0


def test_safety_rule_requires_no_double_counting_and_95_percent_match():
    assert is_safe(double_counts=False, match_rate=0.95) == "safe"
    assert is_safe(double_counts=False, match_rate=1.0) == "safe"
    assert is_safe(double_counts=False, match_rate=0.9499) == "unsafe"
    assert is_safe(double_counts=True, match_rate=1.0) == "unsafe"
    assert is_safe(double_counts=True, match_rate=0.2) == "unsafe"

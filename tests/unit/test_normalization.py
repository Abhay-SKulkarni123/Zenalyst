from app.domain.normalization import MISSING, get_normalized_value, get_raw_value, is_empty, normalize_text


def test_normalize_text_trims_and_handles_missing():
    assert normalize_text("  hello  ") == "hello"
    assert normalize_text("") == ""
    assert normalize_text("   ") == ""
    assert normalize_text(None) is None
    assert normalize_text(MISSING) is None


def test_is_empty_rules():
    assert is_empty(None) is True
    assert is_empty(MISSING) is True
    assert is_empty("") is True
    assert is_empty("   ") is True
    assert is_empty("AB", ["AB", "NA"]) is True
    assert is_empty(" AB ", ["AB"]) is True
    assert is_empty("A B", ["AB"]) is False
    assert is_empty("0", ["AB"]) is False


def test_get_raw_and_normalized_value():
    row = {"Name": "  Ada  ", "Age": " 10 "}
    assert get_raw_value(row, "Name") == "  Ada  "
    assert get_raw_value(row, "Missing") is MISSING
    assert get_normalized_value(row, "Name") == "Ada"
    assert get_normalized_value(row, "Missing") is None
    assert get_normalized_value(None, "Name") is None

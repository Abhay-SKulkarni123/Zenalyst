"""Request validation / normalization for suggestion and approval payloads.

This enforces OpenAPI contract constraints that FastAPI/Pydantic schema alone
should not be trusted to enforce implicitly. It returns normalized structures.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from app.api.problems import TYPE_VALIDATION

DATASET_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
MEANINGS = {
    "student_id", "student_name", "class", "section", "date_of_birth", "admission_date", "house", "class_teacher",
    "room", "class_strength", "date", "attendance_status", "subject", "exam", "exam_date", "marks", "max_marks", "remarks",
    "other",
}
TYPES = {"text", "integer", "decimal", "date", "boolean"}
DATE_FORMATS = {"DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY", "YYYY-MM-DD", "DD-Mon-YYYY"}


class ContractValidationError(ValueError):
    def __init__(self, detail: str):
        self.detail = detail
        super().__init__(detail)


def _err(detail: str) -> None:
    raise ContractValidationError(detail)


def _expect_object(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        _err(f"{name} must be an object.")
    return value


def _expect_list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        _err(f"{name} must be an array.")
    return value


def _expect_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        _err(f"{name} must be a boolean.")
    return value


def _expect_string(value: Any, name: str) -> str:
    if not isinstance(value, str):
        _err(f"{name} must be a string.")
    return value


def normalize_column_input(col: Any, *, allow_partial: bool = False) -> dict[str, Any]:
    data = _expect_object(col, "column")
    allowed = {"source_name", "meaning", "type", "format", "can_be_empty", "part_of_id", "empty_values", "confidence"}
    unknown = set(data.keys()) - allowed
    if unknown:
        _err(f"Unknown column field(s): {', '.join(sorted(unknown))}.")

    if "source_name" not in data:
        _err("column.source_name is required.")
    source_name = _expect_string(data["source_name"], "source_name")
    if not (1 <= len(source_name) <= 200):
        _err("source_name must be between 1 and 200 characters.")

    out: dict[str, Any] = {"source_name": source_name}

    def has(name: str) -> bool:
        return name in data

    required = [] if allow_partial else ["meaning", "type", "can_be_empty", "part_of_id"]
    for name in required:
        if name not in data:
            _err(f"column.{name} is required.")

    if has("meaning"):
        meaning = _expect_string(data["meaning"], "meaning")
        if meaning not in MEANINGS:
            _err("meaning is invalid.")
        out["meaning"] = meaning
    if has("type"):
        typ = _expect_string(data["type"], "type")
        if typ not in TYPES:
            _err("type is invalid.")
        out["type"] = typ
    if has("format"):
        if data["format"] is None:
            out["format"] = None
        else:
            fmt = _expect_string(data["format"], "format")
            if fmt not in DATE_FORMATS:
                _err("format is invalid.")
            out["format"] = fmt
    if has("can_be_empty"):
        out["can_be_empty"] = _expect_bool(data["can_be_empty"], "can_be_empty")
    if has("part_of_id"):
        out["part_of_id"] = _expect_bool(data["part_of_id"], "part_of_id")
    if has("empty_values"):
        ev = _expect_list(data["empty_values"], "empty_values")
        if not all(isinstance(v, str) for v in ev):
            _err("empty_values must contain strings.")
        out["empty_values"] = list(ev)
    elif not allow_partial:
        out["empty_values"] = []
    if has("confidence"):
        conf = data["confidence"]
        if conf is None:
            out["confidence"] = None
        else:
            if not isinstance(conf, (int, float)) or isinstance(conf, bool):
                _err("confidence must be a number.")
            if conf < 0 or conf > 1:
                _err("confidence must be between 0 and 1.")
            out["confidence"] = float(conf)

    # date format rule: for full column definitions, date requires valid format.
    if not allow_partial:
        if out.get("type") == "date":
            fmt = out.get("format")
            if not isinstance(fmt, str) or fmt not in DATE_FORMATS:
                _err("Date columns require a valid format.")
        else:
            # format is allowed only/meaningful for date? keep as-is but harmless; contract says required for date.
            pass
    else:
        # partial override: if format present and not None must be valid (checked above)
        # if type is being set to date, format may be set in same override or pre-existing; checked after merge.
        pass

    return out


def validate_columns(columns: list[dict[str, Any]], *, allow_partial: bool = False) -> None:
    seen_source: set[str] = set()
    seen_meaning: set[str] = set()
    for col in columns:
        source = col["source_name"]
        if source in seen_source:
            _err("Duplicate source_name.")
        seen_source.add(source)
        if not allow_partial:
            meaning = col["meaning"]
            if meaning in seen_meaning:
                _err("Duplicate meaning.")
            seen_meaning.add(meaning)


def normalize_suggestion_payload(payload: Any, *, path_tenant: str) -> dict[str, Any]:
    data = _expect_object(payload, "body")
    allowed = {"tenant_id", "dataset", "columns"}
    unknown = set(data.keys()) - allowed
    if unknown:
        _err(f"Unknown field(s): {', '.join(sorted(unknown))}.")

    if "dataset" not in data or "columns" not in data:
        _err("dataset and columns are required.")

    tenant_id = data.get("tenant_id")
    if tenant_id is not None:
        tenant_id = _expect_string(tenant_id, "tenant_id")
        if tenant_id != path_tenant:
            # do not reveal other tenant existence; treat as invalid request
            _err("tenant_id does not match path tenant.")

    dataset = _expect_string(data["dataset"], "dataset")
    if not DATASET_RE.fullmatch(dataset):
        _err("dataset is invalid.")

    cols_in = _expect_list(data["columns"], "columns")
    if len(cols_in) < 1:
        _err("columns must not be empty.")
    columns = [normalize_column_input(c, allow_partial=False) for c in cols_in]
    validate_columns(columns, allow_partial=False)
    # date columns must have valid format (already enforced per column)

    return {"tenant_id": path_tenant, "dataset": dataset, "columns": columns}


def normalize_approval_payload(payload: Any) -> dict[str, Any]:
    data = _expect_object(payload, "body")
    allowed = {"approved_by", "columns"}
    unknown = set(data.keys()) - allowed
    if unknown:
        _err(f"Unknown field(s): {', '.join(sorted(unknown))}.")

    out: dict[str, Any] = {}
    if "approved_by" in data and data["approved_by"] is not None:
        out["approved_by"] = _expect_string(data["approved_by"], "approved_by")
    columns = []
    if "columns" in data and data["columns"] is not None:
        cols_in = _expect_list(data["columns"], "columns")
        columns = [normalize_column_input(c, allow_partial=True) for c in cols_in]
        # no duplicate source_name in overrides
        seen: set[str] = set()
        for c in columns:
            if c["source_name"] in seen:
                _err("Duplicate source_name in overrides.")
            seen.add(c["source_name"])
    out["columns"] = columns
    return out


def merge_overrides(existing_columns: list[dict[str, Any]], overrides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_name = {c["source_name"]: dict(c) for c in existing_columns}
    order = [c["source_name"] for c in existing_columns]
    for ov in overrides:
        name = ov["source_name"]
        if name not in by_name:
            _err(f"Override source_name not found: {name}")
        base = by_name[name]
        for k, v in ov.items():
            if k == "source_name":
                continue
            base[k] = v
        by_name[name] = base
    merged = [by_name[name] for name in order]
    # validate merged full columns
    merged_full = [normalize_column_input(c, allow_partial=False) for c in merged]
    validate_columns(merged_full, allow_partial=False)
    return merged_full

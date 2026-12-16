"""Schema comparison / change-type logic for SchoolSync.

Rules follow openapi.yaml (VersionDetail.change_type description).
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

CHANGE_TYPES = {
    "first_version",
    "column_added",
    "column_removed",
    "column_renamed",
    "type_widened",
    "other",
}


def normalize_column(col: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical column shape used for identity, diffing, and storage."""
    return {
        "source_name": col["source_name"],
        "meaning": col["meaning"],
        "type": col["type"],
        "format": col.get("format"),
        "can_be_empty": bool(col["can_be_empty"]),
        "part_of_id": bool(col["part_of_id"]),
        "empty_values": list(col.get("empty_values") or []),
        "confidence": col.get("confidence"),
    }


def normalize_columns(columns: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [normalize_column(c) for c in columns]


def _structural(col: Mapping[str, Any]) -> dict[str, Any]:
    """Schema-structural fields used for change classification.

    Confidence is metadata (LLM hint) and is not a schema-contract field;
    it is preserved in storage but does not by itself change schema meaning.
    """
    c = normalize_column(col)
    c.pop("confidence", None)
    return c


def _structural_columns(columns: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [_structural(c) for c in columns]


def columns_identical(a: Sequence[Mapping[str, Any]], b: Sequence[Mapping[str, Any]]) -> bool:
    """Identical means the schema design is unchanged.

    Confidence is metadata and does not define schema design.
    """
    return _structural_columns(a) == _structural_columns(b)


def id_source_names(columns: Sequence[Mapping[str, Any]]) -> set[str]:
    return {c["source_name"] for c in columns if bool(c.get("part_of_id"))}


def classify_change(
    old_columns: Sequence[Mapping[str, Any]] | None,
    new_columns: Sequence[Mapping[str, Any]],
) -> str:
    """Return change_type compared with the latest saved version."""
    new_cols = _structural_columns(new_columns)
    if old_columns is None:
        return "first_version"
    old_cols = _structural_columns(old_columns)

    old_by_name = {c["source_name"]: c for c in old_cols}
    new_by_name = {c["source_name"]: c for c in new_cols}
    old_names = set(old_by_name)
    new_names = set(new_by_name)

    added = [new_by_name[n] for n in new_names if n not in old_names]
    removed = [old_by_name[n] for n in old_names if n not in new_names]
    old_order = [c["source_name"] for c in old_cols]
    new_order = [c["source_name"] for c in new_cols]

    # Only additions: existing columns must appear unchanged, in the same relative order.
    kept_in_new_order = [c for c in new_cols if c["source_name"] in old_names]
    if not removed and added and kept_in_new_order == old_cols:
        return "column_added"

    # Only removals: remaining columns must appear unchanged, in the same relative order.
    kept_in_old_order = [c for c in old_cols if c["source_name"] in new_names]
    if not added and removed and new_cols == kept_in_old_order:
        return "column_removed"

    # Exactly one removed and one added, same meaning and type, in the same position.
    if len(added) == 1 and len(removed) == 1 and len(old_cols) == len(new_cols):
        removed_col = removed[0]
        added_col = added[0]
        expected_new = [
            added_col if c["source_name"] == removed_col["source_name"] else c
            for c in old_cols
        ]
        if expected_new == new_cols:
            if removed_col["meaning"] == added_col["meaning"] and removed_col["type"] == added_col["type"]:
                return "column_renamed"

    # Type widened: same columns in the same order; only changes are integer -> decimal.
    if old_order == new_order:
        any_change = False
        for old_col, new_col in zip(old_cols, new_cols):
            if old_col == new_col:
                continue
            any_change = True
            old_fields = dict(old_col)
            new_fields = dict(new_col)
            if old_fields.pop("type") == "integer" and new_fields.pop("type") == "decimal" and old_fields == new_fields:
                continue
            return "other"
        if any_change:
            return "type_widened"

    # Identical is not a named change type for "compared..." except it should be handled by caller.
    if old_cols == new_cols:
        return "other"  # caller should detect identical before/handle as null change_type
    return "other"


def change_requires_person(
    old_columns: Sequence[Mapping[str, Any]] | None,
    new_columns: Sequence[Mapping[str, Any]],
    change_type: str,
) -> bool:
    """Whether the change needs a person per OpenAPI contract."""
    if change_type == "first_version":
        return False
    if old_columns is None:
        return False

    old_cols = _structural_columns(old_columns)
    new_cols = _structural_columns(new_columns)
    old_by_name = {c["source_name"]: c for c in old_cols}
    old_names = set(old_by_name)
    new_names = {c["source_name"] for c in new_cols}

    # other always needs person
    if change_type == "other":
        return True

    removed_names = old_names - new_names
    added_names = new_names - old_names
    renamed_pair = None
    if change_type == "column_renamed" and len(removed_names) == 1 and len(added_names) == 1:
        renamed_pair = (next(iter(removed_names)), next(iter(added_names)))

    # Removing a column whose can_be_empty was false. A classified rename is not a removal.
    for name in removed_names:
        if renamed_pair is not None and name == renamed_pair[0]:
            continue
        if not bool(old_by_name[name].get("can_be_empty")):
            return True

    # ID column set changes (a rename of an ID column keeps the ID unchanged)
    old_ids = id_source_names(old_cols)
    new_ids = id_source_names(new_cols)
    if old_ids != new_ids:
        if renamed_pair is not None:
            removed_name, added_name = renamed_pair
            if (removed_name in old_ids) and (added_name in new_ids):
                swapped = (old_ids - {removed_name}) | {added_name}
                if swapped == new_ids and (old_ids - {removed_name}) == (new_ids - {added_name}):
                    return False
        return True

    return False

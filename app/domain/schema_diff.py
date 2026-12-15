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


def columns_identical(a: Sequence[Mapping[str, Any]], b: Sequence[Mapping[str, Any]]) -> bool:
    return normalize_columns(a) == normalize_columns(b)


def id_source_names(columns: Sequence[Mapping[str, Any]]) -> set[str]:
    return {c["source_name"] for c in columns if bool(c.get("part_of_id"))}


def classify_change(
    old_columns: Sequence[Mapping[str, Any]] | None,
    new_columns: Sequence[Mapping[str, Any]],
) -> str:
    """Return change_type compared with the latest saved version."""
    new_cols = normalize_columns(new_columns)
    if old_columns is None:
        return "first_version"
    old_cols = normalize_columns(old_columns)

    old_by_name = {c["source_name"]: c for c in old_cols}
    new_by_name = {c["source_name"]: c for c in new_cols}
    old_names = set(old_by_name)
    new_names = set(new_by_name)

    added = [new_by_name[n] for n in new_names if n not in old_names]
    removed = [old_by_name[n] for n in old_names if n not in new_names]
    common = [c["source_name"] for c in new_cols if c["source_name"] in old_names]  # preserve new order for common checks

    # Unchanged common columns + only additions.
    if not removed and added and all(old_by_name[n] == new_by_name[n] for n in common):
        # also ensure no other changes (common are identical)
        return "column_added"

    # Unchanged common columns + only removals.
    if not added and removed and all(old_by_name[n] == new_by_name[n] for n in [c["source_name"] for c in old_cols if c["source_name"] in new_names]):
        # ensure nothing else changed among remaining
        return "column_removed"

    # Exactly one removed and one added, same meaning and type.
    if len(added) == 1 and len(removed) == 1 and len(old_cols) == len(new_cols):
        # all other columns must be identical
        removed_name = removed[0]["source_name"]
        added_name = added[0]["source_name"]
        others_old = [c for c in old_cols if c["source_name"] != removed_name]
        others_new = [c for c in new_cols if c["source_name"] != added_name]
        if others_old == others_new:
            if removed[0]["meaning"] == added[0]["meaning"] and removed[0]["type"] == added[0]["type"]:
                return "column_renamed"

    # Type widened: same columns; only changes are integer -> decimal.
    if old_names == new_names and len(old_cols) == len(new_cols):
        only_widening = True
        any_change = False
        for name in old_names:
            o = old_by_name[name]
            n = new_by_name[name]
            if o == n:
                continue
            any_change = True
            # only allowed change: type integer -> decimal, everything else same
            o2 = dict(o)
            n2 = dict(n)
            if o2.pop("type") == "integer" and n2.pop("type") == "decimal" and o2 == n2:
                continue
            only_widening = False
            break
        if any_change and only_widening:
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

    old_cols = normalize_columns(old_columns)
    new_cols = normalize_columns(new_columns)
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

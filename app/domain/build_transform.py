"""Pure clean-table transformation rules for Phase 6.

No database or HTTP concerns live here. The service layer feeds rows from
`raw_records` and an immutable schema version into `transform_rows`, then
persists the returned artifacts.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping, Sequence

from .casting import cast_value
from .normalization import get_raw_value, is_empty, normalize_text


@dataclass(frozen=True)
class CleanRow:
    source_file: str
    source_row: int
    values: dict[str, Any]
    id_key: str | None


@dataclass(frozen=True)
class Rejection:
    source_file: str
    source_row: int
    column: str | None
    value: str | None
    reason: str


@dataclass(frozen=True)
class BuildArtifacts:
    clean_rows: list[CleanRow]
    rejections: list[Rejection]
    rows_received: int
    rows_loaded: int
    rows_rejected: int


def _json_value(value: Any) -> Any:
    """Return a JSON-serializable form of a successfully cast value."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _row_ref(row: Mapping[str, Any]) -> tuple[str, int]:
    return (str(row["source_file"]), int(row["source_row"]))


def id_key_from_parts(parts: Sequence[str]) -> str:
    """Collision-free, deterministic representation of a composite ID."""
    return json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"))


def rejection_sort_key(rejection: Rejection) -> tuple[str, int, bool, str]:
    """Contract order: source_file, source_row, column (null first)."""
    return (
        rejection.source_file,
        rejection.source_row,
        rejection.column is not None,
        rejection.column or "",
    )


def transform_rows(
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
) -> BuildArtifacts:
    """Convert raw rows using an immutable schema version.

    A row is loaded only when every value converts and every required/ID value
    is present. Every failing value is recorded. A row is rejected once even if
    several of its values fail. Duplicate IDs are decided in source order; the
    first row wins.
    """
    ordered_rows = sorted(rows, key=_row_ref)
    id_columns = [c for c in columns if bool(c.get("part_of_id"))]

    clean_rows: list[CleanRow] = []
    rejections: list[Rejection] = []
    seen_ids: set[str] = set()

    for row in ordered_rows:
        source_file, source_row = _row_ref(row)
        row_data = row.get("row_data") or {}
        values: dict[str, Any] = {}
        id_parts: list[str] = []
        row_rejections: list[Rejection] = []
        id_complete = True

        for col in columns:
            source_name = str(col["source_name"])
            meaning = str(col["meaning"])
            raw = get_raw_value(row_data, source_name)
            empty_values = list(col.get("empty_values") or [])
            is_id = bool(col.get("part_of_id"))

            if is_empty(raw, empty_values):
                if is_id or not bool(col.get("can_be_empty")):
                    row_rejections.append(
                        Rejection(
                            source_file=source_file,
                            source_row=source_row,
                            column=source_name,
                            value=normalize_text(raw),
                            reason="empty_not_allowed",
                        )
                    )
                values[meaning] = None
                if is_id:
                    id_complete = False
                continue

            normalized = normalize_text(raw)
            if is_id and normalized is not None:
                id_parts.append(normalized)

            converted = cast_value(raw, str(col["type"]), col.get("format"))
            if not converted.ok:
                row_rejections.append(
                    Rejection(
                        source_file=source_file,
                        source_row=source_row,
                        column=source_name,
                        value=normalized,
                        reason="cannot_convert",
                    )
                )
                values[meaning] = None
                continue
            values[meaning] = _json_value(converted.value)

        if row_rejections:
            rejections.extend(row_rejections)
            continue

        row_id_key: str | None = None
        if id_columns and id_complete and len(id_parts) == len(id_columns):
            row_id_key = id_key_from_parts(id_parts)
            if row_id_key in seen_ids:
                rejections.append(
                    Rejection(
                        source_file=source_file,
                        source_row=source_row,
                        column=None,
                        value=None,
                        reason="duplicate_id",
                    )
                )
                continue
            seen_ids.add(row_id_key)

        clean_rows.append(
            CleanRow(
                source_file=source_file,
                source_row=source_row,
                values=values,
                id_key=row_id_key,
            )
        )

    rejections.sort(key=rejection_sort_key)
    rows_rejected = len({(r.source_file, r.source_row) for r in rejections})
    artifacts = BuildArtifacts(
        clean_rows=clean_rows,
        rejections=rejections,
        rows_received=len(ordered_rows),
        rows_loaded=len(clean_rows),
        rows_rejected=rows_rejected,
    )
    assert artifacts.rows_received == artifacts.rows_loaded + artifacts.rows_rejected
    return artifacts


def encode_cursor(last_id: int) -> str:
    """Encode the last seen artifact id as an opaque cursor."""
    raw = json.dumps({"id": int(last_id)}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> int | None:
    """Decode an opaque cursor; raise ValueError for malformed input."""
    if cursor is None or cursor == "":
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Malformed cursor.") from exc
    if not isinstance(payload, dict):
        raise ValueError("Malformed cursor.")
    value = payload.get("id")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("Malformed cursor.")
    return value

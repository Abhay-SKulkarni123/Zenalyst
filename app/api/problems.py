"""RFC 9457 problem+json helpers.

All error responses use application/problem+json and a consistent structure.
"""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

PROBLEM_MEDIA_TYPE = "application/problem+json"

# Stable short error type codes (URIs/tags per contract convention).
TYPE_UNAUTHORIZED = "urn:schoolsync:error:unauthorized"
TYPE_NOT_FOUND = "urn:schoolsync:error:not_found"
TYPE_VALIDATION = "urn:schoolsync:error:validation_error"
TYPE_INTERNAL = "urn:schoolsync:error:internal_error"


def problem_response(
    *,
    status_code: int,
    title: str,
    detail: str,
    type_: str,
    result: dict[str, Any] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": type_,
        "title": title,
        "status": status_code,
        "detail": detail,
    }
    # `result` is included only when explicitly provided (used by approval 409 in later phases).
    if result is not None:
        body["result"] = result
    return JSONResponse(status_code=status_code, content=body, media_type=PROBLEM_MEDIA_TYPE)

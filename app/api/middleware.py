"""HTTP middleware: request logging + centralized tenant-path authentication."""

from __future__ import annotations

import time
import uuid
from typing import Callable

from fastapi import Request
from fastapi.responses import JSONResponse

from app.api.auth import AuthError, authenticate_request
from app.api.logging import log_request
from app.api.problems import PROBLEM_MEDIA_TYPE


async def request_middleware(request: Request, call_next: Callable):
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = request_id
    request.state.tenant_id = None
    start = time.perf_counter()

    try:
        # Centralized auth for tenant-scoped routes.
        if request.url.path.startswith("/v1/tenants/"):
            authenticate_request(request)

        response = await call_next(request)
    except AuthError as exc:
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        response = JSONResponse(
            status_code=exc.status_code,
            content={
                "type": exc.type_,
                "title": exc.title,
                "status": exc.status_code,
                "detail": exc.detail,
            },
            media_type=PROBLEM_MEDIA_TYPE,
        )
        response.headers["X-Request-ID"] = request_id
        log_request(request=request, request_id=request_id, status_code=exc.status_code, duration_ms=duration_ms)
        return response
    except Exception:
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        log_request(request=request, request_id=request_id, status_code=500, duration_ms=duration_ms)
        raise

    duration_ms = round((time.perf_counter() - start) * 1000, 2)
    response.headers["X-Request-ID"] = request_id
    log_request(request=request, request_id=request_id, status_code=response.status_code, duration_ms=duration_ms)
    return response

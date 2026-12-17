"""Application error handlers returning RFC 9457 problem+json responses."""

from __future__ import annotations

import logging

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.auth import AuthError
from app.api.logging import LOGGER_NAME
from app.api.problems import (
    TYPE_INTERNAL,
    TYPE_NOT_FOUND,
    TYPE_UNAUTHORIZED,
    TYPE_VALIDATION,
    problem_response,
)
from app.domain.suggestions_service import ServiceError


async def auth_error_handler(request: Request, exc: AuthError):
    return problem_response(
        status_code=exc.status_code,
        title=exc.title,
        detail=exc.detail,
        type_=exc.type_,
    )


async def validation_error_handler(request: Request, exc: RequestValidationError):
    return problem_response(
        status_code=422,
        title="Unprocessable Entity",
        detail="Request validation failed.",
        type_=TYPE_VALIDATION,
    )


async def http_exception_handler(request: Request, exc: HTTPException | StarletteHTTPException):
    if exc.status_code == 401:
        return problem_response(
            status_code=401,
            title="Unauthorized",
            detail="Authentication required.",
            type_=TYPE_UNAUTHORIZED,
        )
    if exc.status_code == 404:
        return problem_response(
            status_code=404,
            title="Not Found",
            detail="Resource not found.",
            type_=TYPE_NOT_FOUND,
        )
    if exc.status_code == 422:
        return problem_response(
            status_code=422,
            title="Unprocessable Entity",
            detail="Request validation failed.",
            type_=TYPE_VALIDATION,
        )
    # Generic fallback; do not expose internal details.
    return problem_response(
        status_code=exc.status_code,
        title="Request Error",
        detail="The request could not be processed.",
        type_="urn:schoolsync:error:request_error",
    )


async def service_error_handler(request: Request, exc: ServiceError):
    return problem_response(
        status_code=exc.status_code,
        title=exc.title,
        detail=exc.detail,
        type_=exc.type_,
        result=exc.result,
    )


async def unhandled_error_handler(request: Request, exc: Exception):
    # Log exception details server-side; return safe problem response to client.
    logging.getLogger(LOGGER_NAME).exception(
        "Unhandled error request_id=%s path=%s",
        getattr(request.state, "request_id", None),
        request.url.path,
    )
    return problem_response(
        status_code=500,
        title="Internal Server Error",
        detail="An unexpected error occurred.",
        type_=TYPE_INTERNAL,
    )

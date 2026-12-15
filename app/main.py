"""FastAPI application entry point for SchoolSync."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.auth import AuthError
from app.api.errors import (
    auth_error_handler,
    http_exception_handler,
    service_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.api.middleware import request_middleware
from app.api.routes.suggestions import router as suggestions_router
from app.api.routes.versions import router as versions_router
from app.core.config import Settings
from app.domain.suggestions_service import ServiceError


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the FastAPI application.

    No database connections are opened during app creation/import.
    """
    app_settings = settings or Settings.from_env(require_database_url=False)

    app = FastAPI(
        title="SchoolSync schema registry and clean-table service",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = app_settings

    app.middleware("http")(request_middleware)

    app.add_exception_handler(AuthError, auth_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(ServiceError, service_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(suggestions_router)
    app.include_router(versions_router)

    return app


app = create_app()

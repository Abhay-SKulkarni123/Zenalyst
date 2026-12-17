"""FastAPI application entry point for SchoolSync."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.auth import AuthError
from app.api.routes.builds import router as builds_router
from app.api.errors import (
    auth_error_handler,
    http_exception_handler,
    service_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.api.middleware import request_middleware
from app.api.routes.activation import router as activation_router
from app.api.routes.joins import router as joins_router
from app.api.routes.suggestions import router as suggestions_router
from app.api.routes.versions import router as versions_router
from app.core.config import Settings
from app.domain.suggestions_service import ServiceError

API_KEY_SCHEME = "ApiKey"
TENANT_PATH_PREFIX = "/v1/tenants/"
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})


def _add_api_key_security_to_openapi(schema: dict[str, Any]) -> dict[str, Any]:
    """Document the existing middleware auth without changing runtime behavior."""
    schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
    schemes[API_KEY_SCHEME] = {"type": "apiKey", "in": "header", "name": "X-Api-Key"}

    for path, path_item in schema.get("paths", {}).items():
        if not path.startswith(TENANT_PATH_PREFIX):
            continue
        for method, operation in path_item.items():
            if method in _HTTP_METHODS and isinstance(operation, dict):
                operation["security"] = [{API_KEY_SCHEME: []}]
    return schema


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the FastAPI application.

    No database connections are opened during app creation/import.
    """
    app_settings = settings or Settings.from_env(require_database_url=False)
    build_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="schoolsync-build")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        build_executor.shutdown(wait=True)

    app = FastAPI(
        title="SchoolSync schema registry and clean-table service",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.build_executor = build_executor

    app.middleware("http")(request_middleware)

    app.add_exception_handler(AuthError, auth_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(ServiceError, service_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/docs")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(suggestions_router)
    app.include_router(versions_router)
    app.include_router(builds_router)
    app.include_router(joins_router)
    app.include_router(activation_router)

    original_openapi = app.openapi

    def openapi_with_api_key_auth() -> dict[str, Any]:
        return _add_api_key_security_to_openapi(original_openapi())

    app.openapi = openapi_with_api_key_auth

    return app


app = create_app()

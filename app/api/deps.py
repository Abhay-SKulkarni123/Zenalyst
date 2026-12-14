"""Shared FastAPI dependencies."""

from __future__ import annotations

from typing import Annotated, Iterator

from fastapi import Depends, Request

import psycopg

from app.api.auth import get_authenticated_tenant, require_tenant_access
from app.db.connection import connection

AuthenticatedTenant = Annotated[str, Depends(get_authenticated_tenant)]


async def get_authorized_tenant(request: Request, authenticated_tenant: AuthenticatedTenant) -> str:
    """Ensure authenticated tenant matches {tenant} path param when present.

    Routes without a tenant path param can depend on `AuthenticatedTenant` only.
    """
    path_tenant = request.path_params.get("tenant")
    if path_tenant is None:
        return authenticated_tenant
    return require_tenant_access(path_tenant, authenticated_tenant)


AuthorizedTenant = Annotated[str, Depends(get_authorized_tenant)]


def get_db_connection(request: Request) -> Iterator[psycopg.Connection]:
    """Yield a DB connection using app settings.

    This is a foundation pattern for future tenant-scoped repositories/routes.
    No connection is opened at import/app-creation time.
    """
    settings = request.app.state.settings
    database_url = getattr(settings, "database_url", None)
    with connection(database_url) as conn:
        yield conn


DbConnection = Annotated[psycopg.Connection, Depends(get_db_connection)]

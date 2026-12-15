from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from app.api.deps import AuthorizedTenant, DbConnection
from app.api.problems import problem_response
from app.domain.suggestions_service import (
    ServiceError,
    approve_suggestion,
    create_suggestion,
    get_suggestion,
)

router = APIRouter()


def _raise_service_error(exc: ServiceError):
    return problem_response(
        status_code=exc.status_code,
        title=exc.title,
        detail=exc.detail,
        type_=exc.type_,
        result=exc.result,
    )


@router.post("/v1/tenants/{tenant}/suggestions", status_code=201)
async def post_suggestion(tenant: str, _authorized: AuthorizedTenant, db: DbConnection, payload: Any = Body(...)):
    try:
        return create_suggestion(db, tenant=tenant, payload=payload)
    except ServiceError as exc:
        return _raise_service_error(exc)


@router.get("/v1/tenants/{tenant}/suggestions/{suggestion_id}")
async def get_suggestion_route(tenant: str, suggestion_id: str, _authorized: AuthorizedTenant, db: DbConnection):
    try:
        return get_suggestion(db, tenant=tenant, suggestion_id=suggestion_id)
    except ServiceError as exc:
        return _raise_service_error(exc)


@router.post("/v1/tenants/{tenant}/suggestions/{suggestion_id}/approve")
async def approve_suggestion_route(tenant: str, suggestion_id: str, _authorized: AuthorizedTenant, db: DbConnection, payload: Any = Body(...)):
    try:
        return approve_suggestion(db, tenant=tenant, suggestion_id=suggestion_id, payload=payload)
    except ServiceError as exc:
        return _raise_service_error(exc)

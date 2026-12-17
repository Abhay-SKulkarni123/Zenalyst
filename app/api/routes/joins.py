from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body

from app.api.deps import AuthorizedTenant, DbConnection
from app.api.problems import problem_response
from app.domain.join_service import check_join
from app.domain.suggestions_service import ServiceError

router = APIRouter()


def _problem(exc: ServiceError):
    return problem_response(
        status_code=exc.status_code,
        title=exc.title,
        detail=exc.detail,
        type_=exc.type_,
        result=exc.result,
    )


@router.post("/v1/tenants/{tenant}/joins/check")
async def post_join_check(
    tenant: str,
    _authorized: AuthorizedTenant,
    db: DbConnection,
    payload: Any = Body(...),
):
    try:
        return check_join(db, tenant=tenant, payload=payload)
    except ServiceError as exc:
        return _problem(exc)

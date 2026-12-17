from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import AuthorizedTenant
from app.api.problems import problem_response
from app.domain.activation_service import activate_version, rollback_version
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


@router.post("/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/activate")
def activate_version_route(
    request: Request,
    tenant: str,
    dataset: str,
    version: int,
    _authorized: AuthorizedTenant,
):
    try:
        return activate_version(
            tenant=tenant,
            dataset=dataset,
            version=version,
            database_url=getattr(request.app.state.settings, "database_url", ""),
            executor=getattr(request.app.state, "build_executor", None),
        )
    except ServiceError as exc:
        return _problem(exc)


@router.post("/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/rollback")
def rollback_version_route(
    request: Request,
    tenant: str,
    dataset: str,
    version: int,
    _authorized: AuthorizedTenant,
):
    try:
        return rollback_version(
            getattr(request.app.state.settings, "database_url", ""),
            tenant=tenant,
            dataset=dataset,
            version=version,
        )
    except ServiceError as exc:
        return _problem(exc)

from __future__ import annotations

import logging

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthorizedTenant, DbConnection
from app.api.problems import TYPE_INTERNAL, problem_response
from app.domain.build_service import (
    create_build_job,
    get_job,
    get_rejected_page,
    get_rows_page,
    process_build_job,
)
from app.domain.suggestions_service import ServiceError

LOGGER = logging.getLogger("schoolsync.builds")
router = APIRouter()


class BuildRequest(BaseModel):
    version: int = Field(gt=0)


def _problem(exc: ServiceError):
    return problem_response(
        status_code=exc.status_code,
        title=exc.title,
        detail=exc.detail,
        type_=exc.type_,
        result=exc.result,
    )


@router.post("/v1/tenants/{tenant}/datasets/{dataset}/builds", status_code=202)
async def post_build(
    request: Request,
    tenant: str,
    dataset: str,
    _authorized: AuthorizedTenant,
    db: DbConnection,
    payload: BuildRequest,
):
    try:
        job_id = create_build_job(db, tenant=tenant, dataset=dataset, version=payload.version)
        # Commit before dispatch so the worker can always see the queued job.
        db.commit()
    except ServiceError as exc:
        return _problem(exc)

    executor = getattr(request.app.state, "build_executor", None)
    database_url = getattr(request.app.state.settings, "database_url", "")
    if executor is not None and database_url:
        try:
            executor.submit(process_build_job, database_url, job_id)
        except Exception:
            LOGGER.exception("Could not dispatch build job_id=%s", job_id)
            with db.transaction():
                db.execute(
                    """
                    UPDATE build_jobs
                    SET status = 'failed', error = 'The build could not be started.', completed_at = now()
                    WHERE job_id = %s AND status = 'queued'
                    """,
                    (job_id,),
                )
            return problem_response(
                status_code=500,
                title="Internal Server Error",
                detail="The build could not be started.",
                type_=TYPE_INTERNAL,
            )
    return {"job_id": job_id}


@router.get("/v1/tenants/{tenant}/jobs/{job_id}")
async def get_job_route(tenant: str, job_id: str, _authorized: AuthorizedTenant, db: DbConnection):
    try:
        return get_job(db, tenant=tenant, job_id=job_id)
    except ServiceError as exc:
        return _problem(exc)


@router.get("/v1/tenants/{tenant}/datasets/{dataset}/rows")
async def get_rows_route(
    tenant: str,
    dataset: str,
    _authorized: AuthorizedTenant,
    db: DbConnection,
    version: int | None = Query(default=None, gt=0),
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: str | None = Query(default=None),
):
    try:
        return get_rows_page(
            db,
            tenant=tenant,
            dataset=dataset,
            version=version,
            limit=limit,
            cursor=cursor,
        )
    except ServiceError as exc:
        return _problem(exc)


@router.get("/v1/tenants/{tenant}/datasets/{dataset}/rejected")
async def get_rejected_route(
    tenant: str,
    dataset: str,
    _authorized: AuthorizedTenant,
    db: DbConnection,
    version: int = Query(..., gt=0),
    limit: int = Query(default=100, ge=1, le=1000),
    cursor: str | None = Query(default=None),
):
    try:
        return get_rejected_page(
            db,
            tenant=tenant,
            dataset=dataset,
            version=version,
            limit=limit,
            cursor=cursor,
        )
    except ServiceError as exc:
        return _problem(exc)

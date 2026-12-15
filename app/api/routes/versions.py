from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import AuthorizedTenant, DbConnection
from app.api.problems import problem_response

router = APIRouter()


def _not_found(detail: str = "Resource not found."):
    return problem_response(status_code=404, title="Not Found", detail=detail, type_="urn:schoolsync:error:not_found")


@router.get("/v1/tenants/{tenant}/datasets/{dataset}/versions")
async def list_versions(tenant: str, dataset: str, _authorized: AuthorizedTenant, db: DbConnection):
    exists = db.execute(
        "SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s LIMIT 1",
        (tenant, dataset),
    ).fetchone()
    if exists is None:
        # if dataset never seen but versions exist? versions imply dataset exists; check versions too
        v = db.execute(
            "SELECT 1 FROM dataset_schema_versions WHERE tenant_id = %s AND dataset = %s LIMIT 1",
            (tenant, dataset),
        ).fetchone()
        if v is None:
            return _not_found("Dataset not found.")

    rows = db.execute(
        """
        SELECT version, change_type, created_at
        FROM dataset_schema_versions
        WHERE tenant_id = %s AND dataset = %s
        ORDER BY version ASC
        """,
        (tenant, dataset),
    ).fetchall()
    return {
        "dataset": dataset,
        "versions": [
            {
                "version": int(r[0]),
                "change_type": r[1],
                "created_at": r[2].isoformat() if hasattr(r[2], "isoformat") else r[2],
            }
            for r in rows
        ],
    }


@router.get("/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}")
async def get_version(tenant: str, dataset: str, version: int, _authorized: AuthorizedTenant, db: DbConnection):
    row = db.execute(
        """
        SELECT id, version, change_type, created_at
        FROM dataset_schema_versions
        WHERE tenant_id = %s AND dataset = %s AND version = %s
        """,
        (tenant, dataset, version),
    ).fetchone()
    if row is None:
        return _not_found("Version not found.")
    version_id, ver, change_type, created_at = row
    cols = db.execute(
        """
        SELECT source_name, meaning, type, format, can_be_empty, part_of_id, empty_values, confidence
        FROM dataset_schema_columns
        WHERE schema_version_id = %s
        ORDER BY ordinal
        """,
        (version_id,),
    ).fetchall()
    return {
        "dataset": dataset,
        "version": int(ver),
        "change_type": change_type,
        "columns": [
            {
                "source_name": c[0],
                "meaning": c[1],
                "type": c[2],
                **({"format": c[3]} if c[3] is not None else {}),
                "can_be_empty": bool(c[4]),
                "part_of_id": bool(c[5]),
                "empty_values": list(c[6] or []),
                **({"confidence": float(c[7])} if c[7] is not None else {}),
            }
            for c in cols
        ],
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
    }

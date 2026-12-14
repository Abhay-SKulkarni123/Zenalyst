"""API key authentication and tenant authorization.

Keys are mapped to tenants using the configured tenant-keys JSON file
(default: seed/tenants.json). This module does not hardcode secrets.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from fastapi import Request

from app.api.problems import TYPE_NOT_FOUND, TYPE_UNAUTHORIZED


class AuthError(Exception):
    def __init__(self, *, status_code: int, type_: str, title: str, detail: str):
        self.status_code = status_code
        self.type_ = type_
        self.title = title
        self.detail = detail
        super().__init__(detail)


def _default_keys_path() -> Path:
    # Default to the assignment-provided mapping in the repo.
    return Path(__file__).resolve().parents[2] / "seed" / "tenants.json"


def get_tenant_keys_path(request: Request | None = None) -> Path:
    # Prefer app settings (testable, no env mutation required).
    if request is not None:
        settings = getattr(request.app.state, "settings", None)
        configured = getattr(settings, "tenant_keys_file", None)
        if configured:
            return Path(configured)
    # Fallback for non-request contexts.
    from app.core.config import Settings

    settings = Settings.from_env(require_database_url=False)
    if settings.tenant_keys_file:
        return Path(settings.tenant_keys_file)
    return _default_keys_path()


@lru_cache(maxsize=8)
def load_tenant_keys(path: str) -> dict[str, str]:
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Tenant keys file must contain a JSON object")
    # file is {api_key: tenant_id}
    out: dict[str, str] = {}
    for key, tenant in data.items():
        if isinstance(key, str) and isinstance(tenant, str) and key and tenant:
            out[key] = tenant
    return out


def resolve_tenant_for_api_key(api_key: str | None, *, keys_path: Path) -> str:
    if not api_key:
        raise AuthError(
            status_code=401,
            type_=TYPE_UNAUTHORIZED,
            title="Unauthorized",
            detail="Missing X-Api-Key header.",
        )
    keys = load_tenant_keys(str(keys_path))
    tenant = keys.get(api_key)
    if tenant is None:
        raise AuthError(
            status_code=401,
            type_=TYPE_UNAUTHORIZED,
            title="Unauthorized",
            detail="Invalid API key.",
        )
    return tenant


def extract_path_tenant(path: str) -> str | None:
    # Expected shape: /v1/tenants/{tenant}/...
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3 and parts[0] == "v1" and parts[1] == "tenants":
        return parts[2]
    return None


def authenticate_request(request: Request) -> str:
    tenant = resolve_tenant_for_api_key(request.headers.get("X-Api-Key"), keys_path=get_tenant_keys_path(request))
    request.state.tenant_id = tenant
    path_tenant = extract_path_tenant(request.url.path)
    if path_tenant is not None:
        require_tenant_access(path_tenant, tenant)
    return tenant


async def get_authenticated_tenant(request: Request) -> str:
    """FastAPI dependency: authenticate request and return tenant id."""
    # If middleware already authenticated, reuse.
    tenant = getattr(request.state, "tenant_id", None)
    if tenant:
        path_tenant = request.path_params.get("tenant") or extract_path_tenant(request.url.path)
        if path_tenant is not None:
            require_tenant_access(path_tenant, tenant)
        return tenant
    return authenticate_request(request)


def require_tenant_access(path_tenant: str, authenticated_tenant: str) -> str:
    """Authorize tenant path access.

    A valid key for a different tenant returns 404 (never reveal existence).
    """
    if path_tenant != authenticated_tenant:
        raise AuthError(
            status_code=404,
            type_=TYPE_NOT_FOUND,
            title="Not Found",
            detail="Resource not found.",
        )
    return authenticated_tenant

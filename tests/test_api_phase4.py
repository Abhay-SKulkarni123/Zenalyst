import json
import logging

from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.api.deps import AuthorizedTenant
from app.api.problems import PROBLEM_MEDIA_TYPE
from app.core.config import Settings
from app.main import create_app


def make_settings(tmp_path, tenant_keys=None):
    keys_path = tmp_path / "tenants.json"
    if tenant_keys is None:
        tenant_keys = {"gv_test_key": "green_valley", "sr_test_key": "sunrise"}
    keys_path.write_text(json.dumps(tenant_keys), encoding="utf-8")
    return Settings(database_url="", test_database_url=None, base_url="http://test", tenant_keys_file=str(keys_path))


def make_client(tmp_path, tenant_keys=None):
    settings = make_settings(tmp_path, tenant_keys=tenant_keys)
    app = create_app(settings)

    router = APIRouter()

    @router.get("/v1/tenants/{tenant}/_protected")
    async def protected(tenant: str, authorized_tenant: AuthorizedTenant):
        return {"tenant": tenant, "authorized_tenant": authorized_tenant}

    @router.get("/v1/_auth_only")
    async def auth_only(authorized_tenant: AuthorizedTenant):
        # route without tenant path param
        return {"authorized_tenant": authorized_tenant}

    @router.get("/_boom")
    async def boom():
        raise RuntimeError("secret sql details")

    @router.get("/_validate")
    async def validate(limit: int):
        return {"limit": limit}

    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


def test_create_app_does_not_require_db(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app = create_app(Settings(database_url="", test_database_url=None))
    assert app.title


def test_health_no_auth(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_missing_api_key_returns_401_problem(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/v1/tenants/green_valley/_protected")
    assert res.status_code == 401
    assert res.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = res.json()
    assert body["status"] == 401
    assert body["title"] == "Unauthorized"
    assert body["type"]
    assert body["detail"]
    assert "missing" in body["detail"].lower()


def test_unknown_api_key_returns_401_problem(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/v1/tenants/green_valley/_protected", headers={"X-Api-Key": "nope"})
    assert res.status_code == 401
    assert res.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = res.json()
    assert body["status"] == 401
    assert body["detail"] == "Invalid API key."


def test_valid_api_key_allows_access(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/v1/tenants/green_valley/_protected", headers={"X-Api-Key": "gv_test_key"})
    assert res.status_code == 200
    assert res.json() == {"tenant": "green_valley", "authorized_tenant": "green_valley"}


def test_cross_tenant_access_returns_404_not_403(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/v1/tenants/sunrise/_protected", headers={"X-Api-Key": "gv_test_key"})
    assert res.status_code == 404
    assert res.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = res.json()
    assert body == {
        "type": "urn:schoolsync:error:not_found",
        "title": "Not Found",
        "status": 404,
        "detail": "Resource not found.",
    }
    assert "sunrise" not in json.dumps(body).lower()
    assert "forbidden" not in json.dumps(body).lower()


def test_auth_only_route_without_tenant_param_works(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/v1/_auth_only", headers={"X-Api-Key": "sr_test_key"})
    assert res.status_code == 200
    assert res.json() == {"authorized_tenant": "sunrise"}


def test_request_validation_error_returns_problem_422(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/_validate", params={"limit": "not-an-int"})
    assert res.status_code == 422
    assert res.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = res.json()
    assert body["status"] == 422
    assert body["type"] == "urn:schoolsync:error:validation_error"
    assert body["title"] == "Unprocessable Entity"
    assert body["detail"] == "Request validation failed."
    assert "not-an-int" not in json.dumps(body)


def test_not_found_returns_problem_404(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/nope")
    assert res.status_code == 404
    assert res.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = res.json()
    assert body["status"] == 404
    assert body["type"] == "urn:schoolsync:error:not_found"


def test_unexpected_error_returns_safe_problem_500(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/_boom")
    assert res.status_code == 500
    assert res.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body = res.json()
    assert body == {
        "type": "urn:schoolsync:error:internal_error",
        "title": "Internal Server Error",
        "status": 500,
        "detail": "An unexpected error occurred.",
    }
    assert "secret" not in json.dumps(body).lower()
    assert "sql" not in json.dumps(body).lower()
    assert "traceback" not in json.dumps(body).lower()


class _ListHandler(logging.Handler):
    def __init__(self, messages):
        super().__init__()
        self.messages = messages

    def emit(self, record):
        self.messages.append(record.getMessage())


def _capture_request_logs():
    logger = logging.getLogger("schoolsync.request")
    messages = []
    handler = _ListHandler(messages)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return logger, handler, messages


def test_request_logging_includes_request_id_and_tenant(tmp_path):
    client = make_client(tmp_path)
    logger, handler, messages = _capture_request_logs()
    try:
        res = client.get("/v1/tenants/green_valley/_protected", headers={"X-Api-Key": "gv_test_key"})
    finally:
        logger.removeHandler(handler)

    assert res.status_code == 200
    assert "X-Request-ID" in res.headers
    request_id = res.headers["X-Request-ID"]
    records = [m for m in messages if "http_request" in m]
    assert records
    payload = json.loads(records[-1])
    assert payload["event"] == "http_request"
    assert payload["request_id"] == request_id
    assert payload["method"] == "GET"
    assert payload["path"] == "/v1/tenants/green_valley/_protected"
    assert payload["status"] == 200
    assert payload["tenant_id"] == "green_valley"
    assert "duration_ms" in payload
    assert "gv_test_key" not in records[-1]


def test_request_logging_does_not_log_api_key_on_auth_failure(tmp_path):
    client = make_client(tmp_path)
    logger, handler, messages = _capture_request_logs()
    try:
        res = client.get("/v1/tenants/green_valley/_protected", headers={"X-Api-Key": "super-secret"})
    finally:
        logger.removeHandler(handler)
    assert res.status_code == 401
    records = [m for m in messages if "http_request" in m]
    assert records
    assert "super-secret" not in "\n".join(records)


def test_unimplemented_tenant_route_still_enforces_auth(tmp_path):
    """Regression: tenant-path auth runs before route resolution."""
    client = make_client(tmp_path)
    path = "/v1/tenants/green_valley/not-a-route/does-not-exist"

    res = client.get(path)
    assert res.status_code == 401
    assert res.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res.json()["detail"] == "Missing X-Api-Key header."

    res = client.get(path, headers={"X-Api-Key": "unknown"})
    assert res.status_code == 401
    assert res.json()["detail"] == "Invalid API key."

    res = client.get(path, headers={"X-Api-Key": "gv_test_key"})
    assert res.status_code == 404
    assert res.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert res.json()["detail"] == "Resource not found."

    res = client.get(path, headers={"X-Api-Key": "sr_test_key"})
    assert res.status_code == 404
    assert res.json() == {
        "type": "urn:schoolsync:error:not_found",
        "title": "Not Found",
        "status": 404,
        "detail": "Resource not found.",
    }


def test_root_redirects_to_swagger_ui_without_expanding_api_contract(tmp_path):
    """Regression: opening the server root must not look like a startup failure."""
    client = make_client(tmp_path)

    res = client.get("/", follow_redirects=False)
    assert res.status_code == 307
    assert res.headers["location"] == "/docs"
    assert "/" not in client.app.openapi()["paths"]


def test_swagger_ui_and_openapi_json_are_available(tmp_path):
    """Regression: docs were disabled, leaving no browsable API entry point."""
    client = make_client(tmp_path)

    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "swagger-ui" in docs.text.lower()

    schema = client.get("/openapi.json")
    assert schema.status_code == 200
    paths = schema.json()["paths"]
    assert "/health" in paths
    assert "/" not in paths

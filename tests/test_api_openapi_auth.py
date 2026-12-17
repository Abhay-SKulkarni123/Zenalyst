"""Regression tests for OpenAPI/Swagger authentication documentation."""
from __future__ import annotations

import json
from copy import deepcopy

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

API_KEY_SCHEME = "ApiKey"
TENANT_PREFIX = "/v1/tenants/"
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})

EXPECTED_PATHS = {
    "/health",
    "/v1/tenants/{tenant}/suggestions",
    "/v1/tenants/{tenant}/suggestions/{suggestion_id}",
    "/v1/tenants/{tenant}/suggestions/{suggestion_id}/approve",
    "/v1/tenants/{tenant}/datasets/{dataset}/versions",
    "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}",
    "/v1/tenants/{tenant}/datasets/{dataset}/builds",
    "/v1/tenants/{tenant}/jobs/{job_id}",
    "/v1/tenants/{tenant}/datasets/{dataset}/rows",
    "/v1/tenants/{tenant}/datasets/{dataset}/rejected",
    "/v1/tenants/{tenant}/joins/check",
    "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/activate",
    "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/rollback",
}

EXPECTED_RESPONSES = {
    ("GET", "/health"): ["200"],
    ("POST", "/v1/tenants/{tenant}/suggestions"): ["201", "422"],
    ("GET", "/v1/tenants/{tenant}/suggestions/{suggestion_id}"): ["200", "422"],
    ("POST", "/v1/tenants/{tenant}/suggestions/{suggestion_id}/approve"): ["200", "422"],
    ("GET", "/v1/tenants/{tenant}/datasets/{dataset}/versions"): ["200", "422"],
    ("GET", "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}"): ["200", "422"],
    ("POST", "/v1/tenants/{tenant}/datasets/{dataset}/builds"): ["202", "422"],
    ("GET", "/v1/tenants/{tenant}/jobs/{job_id}"): ["200", "422"],
    ("GET", "/v1/tenants/{tenant}/datasets/{dataset}/rows"): ["200", "422"],
    ("GET", "/v1/tenants/{tenant}/datasets/{dataset}/rejected"): ["200", "422"],
    ("POST", "/v1/tenants/{tenant}/joins/check"): ["200", "422"],
    ("POST", "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/activate"): ["200", "422"],
    ("POST", "/v1/tenants/{tenant}/datasets/{dataset}/versions/{version}/rollback"): ["200", "422"],
}


def make_client(tmp_path):
    keys_path = tmp_path / "tenants.json"
    keys_path.write_text(
        json.dumps({"qa-green-key": "green_valley", "qa-sunrise-key": "sunrise"}),
        encoding="utf-8",
    )
    settings = Settings(
        database_url="",
        test_database_url=None,
        tenant_keys_file=str(keys_path),
    )
    return TestClient(create_app(settings), raise_server_exceptions=False)


def _operations(schema):
    for path, path_item in schema["paths"].items():
        for method, operation in path_item.items():
            if method in HTTP_METHODS and isinstance(operation, dict):
                yield path, method, operation


def test_openapi_json_declares_x_api_key_security_scheme(tmp_path):
    schema = make_client(tmp_path).get("/openapi.json").json()

    schemes = schema["components"]["securitySchemes"]
    assert schemes[API_KEY_SCHEME] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-Api-Key",
    }


def test_all_tenant_scoped_operations_declare_api_key_security(tmp_path):
    schema = make_client(tmp_path).get("/openapi.json").json()
    operations = list(_operations(schema))
    tenant_operations = [(p, m, o) for p, m, o in operations if p.startswith(TENANT_PREFIX)]

    assert tenant_operations
    for path, method, operation in tenant_operations:
        assert operation.get("security") == [{API_KEY_SCHEME: []}], (method, path)


def test_health_is_public_in_generated_openapi_and_at_runtime(tmp_path):
    client = make_client(tmp_path)
    schema = client.get("/openapi.json").json()

    health = schema["paths"]["/health"]["get"]
    assert "security" not in health
    assert client.get("/health").status_code == 200


def test_existing_paths_and_operation_status_codes_are_unchanged(tmp_path):
    schema = make_client(tmp_path).get("/openapi.json").json()

    assert set(schema["paths"]) == EXPECTED_PATHS
    actual = {
        (method.upper(), path): sorted(operation["responses"])
        for path, method, operation in _operations(schema)
    }
    assert actual == EXPECTED_RESPONSES


def test_only_security_metadata_is_added_to_generated_contract(tmp_path):
    keys_path = tmp_path / "tenants.json"
    keys_path.write_text(
        json.dumps({"qa-green-key": "green_valley"}),
        encoding="utf-8",
    )
    app = create_app(
        Settings(
            database_url="",
            test_database_url=None,
            tenant_keys_file=str(keys_path),
        )
    )
    baseline = deepcopy(FastAPI.openapi(app))
    generated = TestClient(app).get("/openapi.json").json()

    without_security = deepcopy(generated)
    without_security.get("components", {}).pop("securitySchemes", None)
    for path_item in without_security.get("paths", {}).values():
        for operation in path_item.values():
            if isinstance(operation, dict):
                operation.pop("security", None)

    assert without_security == baseline


def test_security_documentation_does_not_change_runtime_auth(tmp_path):
    client = make_client(tmp_path)

    missing = client.get("/v1/tenants/green_valley/datasets/students/versions")
    assert missing.status_code == 401

    unknown = client.get(
        "/v1/tenants/green_valley/datasets/students/versions",
        headers={"X-Api-Key": "not-a-key"},
    )
    assert unknown.status_code == 401

    cross_tenant = client.get(
        "/v1/tenants/sunrise/datasets/students/versions",
        headers={"X-Api-Key": "qa-green-key"},
    )
    assert cross_tenant.status_code == 404

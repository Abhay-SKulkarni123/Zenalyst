from __future__ import annotations

import os

import psycopg
import pytest

from app.core.config import load_env


def _test_db_url() -> str:
    load_env()
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    return url


@pytest.fixture(scope="session")
def test_db_url() -> str:
    url = _test_db_url()
    try:
        with psycopg.connect(url, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        pytest.skip(f"TEST_DATABASE_URL is not reachable: {exc}")
    return url


@pytest.fixture()
def clean_db(test_db_url: str):
    """Provide a clean public schema for database-backed tests."""
    with psycopg.connect(test_db_url, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    yield test_db_url

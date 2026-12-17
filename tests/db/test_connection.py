import psycopg
import pytest

from app.db.connection import DatabaseConnectionError, connect, connection


def test_connect_and_close(test_db_url):
    conn = connect(test_db_url)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            assert cur.fetchone() == (1,)
    finally:
        conn.close()
    assert conn.closed


def test_connection_context_manager_closes(test_db_url):
    with connection(test_db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 42")
            assert cur.fetchone() == (42,)
        assert not conn.closed
    assert conn.closed


def test_connection_context_manager_commits_on_success(test_db_url):
    with connection(test_db_url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS conn_commit_test")
        conn.execute("CREATE TABLE conn_commit_test (id int)")
    try:
        with connection(test_db_url) as conn:
            conn.execute("INSERT INTO conn_commit_test (id) VALUES (1)")

        with connection(test_db_url) as conn:
            row = conn.execute("SELECT id FROM conn_commit_test").fetchone()
            assert row == (1,)
    finally:
        with connection(test_db_url, autocommit=True) as conn:
            conn.execute("DROP TABLE IF EXISTS conn_commit_test")


def test_connection_context_manager_rolls_back_on_error(test_db_url):
    with connection(test_db_url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS conn_rollback_test")
        conn.execute("CREATE TABLE conn_rollback_test (id int)")
    try:
        with pytest.raises(RuntimeError):
            with connection(test_db_url) as conn:
                conn.execute("INSERT INTO conn_rollback_test (id) VALUES (1)")
                raise RuntimeError("boom")

        with connection(test_db_url) as conn:
            row = conn.execute("SELECT count(*) FROM conn_rollback_test").fetchone()
            assert row == (0,)
    finally:
        with connection(test_db_url, autocommit=True) as conn:
            conn.execute("DROP TABLE IF EXISTS conn_rollback_test")


def test_connect_bad_url_raises():
    with pytest.raises(DatabaseConnectionError):
        connect("postgresql://bad:bad@localhost:1/nope", autocommit=True)

"""psycopg 3 connection management for SchoolSync.

The module centralizes connection creation and lifecycle. SQL values must be
passed as parameters by callers; this module does not interpolate data into SQL.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg

from app.core.config import ConfigError, get_database_url


class DatabaseConnectionError(RuntimeError):
    """Raised when a database connection cannot be established."""


def connect(database_url: str | None = None, *, autocommit: bool = False) -> psycopg.Connection:
    """Open a new psycopg connection.

    Caller is responsible for closing it (prefer `connection()` context manager).
    """
    url = database_url or get_database_url(require=True)
    if not url:
        raise ConfigError("A database URL is required")
    try:
        return psycopg.connect(url, autocommit=autocommit)
    except psycopg.Error as exc:
        raise DatabaseConnectionError(f"Failed to connect to database: {exc}") from exc


@contextmanager
def connection(
    database_url: str | None = None,
    *,
    autocommit: bool = False,
) -> Iterator[psycopg.Connection]:
    """Yield a connection and ensure it is closed.

    When autocommit is False (default), a successful block commits and an
    exception rolls back. This keeps migration/DDL steps predictable.
    """
    conn = connect(database_url, autocommit=autocommit)
    try:
        yield conn
        if not autocommit and not conn.closed:
            conn.commit()
    except Exception:
        if not conn.closed:
            try:
                conn.rollback()
            except psycopg.Error:
                # Connection may be unusable after a severe error; close below.
                pass
        raise
    finally:
        if not conn.closed:
            conn.close()

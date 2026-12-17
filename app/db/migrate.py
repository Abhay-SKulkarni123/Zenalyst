"""Simple versioned SQL migrations for SchoolSync.

Migrations are plain .sql files in app/db/migrations, applied in filename order.
Applied versions are recorded in schema_migrations. Each migration runs inside a
transaction so failures roll back that migration's changes.

Usage:
    python -m app.db.migrate
    python -m app.db.migrate --status
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import psycopg

from app.core.config import Settings
from app.db.connection import connect

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MIGRATIONS_TABLE = "schema_migrations"
# Advisory lock key (arbitrary stable 64-bit value) to prevent concurrent migrators.
MIGRATION_LOCK_KEY = 861_001_001


@dataclass(frozen=True)
class Migration:
    version: str
    name: str
    path: Path

    @property
    def filename(self) -> str:
        return self.path.name


def discover_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[Migration]:
    if not migrations_dir.exists():
        raise FileNotFoundError(f"Migrations directory not found: {migrations_dir}")
    migrations: list[Migration] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        version = path.stem.split("_", 1)[0]
        if not version or not version.isdigit():
            raise ValueError(f"Invalid migration filename (expected NNN_name.sql): {path.name}")
        name = path.stem[len(version) :].lstrip("_") or path.stem
        migrations.append(Migration(version=version, name=name, path=path))
    _validate_versions(migrations)
    return migrations


def _validate_versions(migrations: Sequence[Migration]) -> None:
    seen: set[str] = set()
    for migration in migrations:
        if migration.version in seen:
            raise ValueError(f"Duplicate migration version: {migration.version}")
        seen.add(migration.version)


def ensure_migrations_table(conn: psycopg.Connection) -> None:
    # Use IF NOT EXISTS; also tolerate a concurrent catalog race by checking existence.
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {MIGRATIONS_TABLE} (
                version TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                filename TEXT NOT NULL,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )


def get_applied_versions(conn: psycopg.Connection) -> set[str]:
    ensure_migrations_table(conn)
    with conn.cursor() as cur:
        cur.execute(f"SELECT version FROM {MIGRATIONS_TABLE} ORDER BY version")
        return {row[0] for row in cur.fetchall()}


def _acquire_lock(conn: psycopg.Connection) -> None:
    conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_KEY,))


def _release_lock(conn: psycopg.Connection) -> None:
    conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_KEY,))


def apply_migrations(
    database_url: str | None = None,
    *,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> list[Migration]:
    """Apply pending migrations in order. Returns migrations applied in this run.

    Each migration runs in its own transaction: on failure that migration is
    rolled back and no partial schema/tracking record is committed for it.
    A session advisory lock prevents concurrent migration runs.
    """
    migrations = discover_migrations(migrations_dir)
    applied_now: list[Migration] = []

    conn = connect(database_url, autocommit=True)
    try:
        _acquire_lock(conn)
        try:
            ensure_migrations_table(conn)
            applied = get_applied_versions(conn)

            for migration in migrations:
                if migration.version in applied:
                    continue
                sql = migration.path.read_text(encoding="utf-8")
                try:
                    with conn.transaction():
                        with conn.cursor() as cur:
                            # Execute migration SQL and record it in the same transaction.
                            cur.execute(sql)  # type: ignore[arg-type]
                            cur.execute(
                                f"""
                                INSERT INTO {MIGRATIONS_TABLE} (version, name, filename)
                                VALUES (%s, %s, %s)
                                """,
                                (migration.version, migration.name, migration.filename),
                            )
                except Exception:
                    # transaction() context rolls back on exception.
                    raise
                applied_now.append(migration)
        finally:
            _release_lock(conn)
    finally:
        conn.close()

    return applied_now


def migration_status(
    database_url: str | None = None,
    *,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> dict[str, list[str]]:
    migrations = discover_migrations(migrations_dir)
    conn = connect(database_url, autocommit=True)
    try:
        _acquire_lock(conn)
        try:
            applied = get_applied_versions(conn)
        finally:
            _release_lock(conn)
    finally:
        conn.close()
    pending = [m.filename for m in migrations if m.version not in applied]
    applied_names = [m.filename for m in migrations if m.version in applied]
    return {"applied": applied_names, "pending": pending}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply SchoolSync database migrations.")
    parser.add_argument("--database-url", help="Override DATABASE_URL")
    parser.add_argument("--status", action="store_true", help="Show migration status and exit")
    args = parser.parse_args(argv)

    settings = Settings.from_env(require_database_url=args.database_url is None)
    database_url = args.database_url or settings.database_url

    if args.status:
        status = migration_status(database_url)
        print("Applied:")
        for name in status["applied"]:
            print(f"  - {name}")
        print("Pending:")
        for name in status["pending"]:
            print(f"  - {name}")
        return 0

    applied = apply_migrations(database_url)
    if not applied:
        print("No pending migrations.")
    else:
        for migration in applied:
            print(f"Applied {migration.filename}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

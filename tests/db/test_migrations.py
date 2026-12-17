from pathlib import Path

import psycopg
import pytest

from app.db.migrate import apply_migrations, discover_migrations, migration_status


def _table_exists(conn, name: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s)", (f"public.{name}",)).fetchone()
    return row is not None and row[0] is not None


def test_discover_migrations_finds_foundational_migration():
    migrations = discover_migrations()
    assert [m.filename for m in migrations] == [
        "001_foundational_schema.sql",
        "002_schema_suggestions.sql",
        "003_build_lifecycle.sql",
        "004_activation_state.sql",
    ]
    assert migrations[0].version == "001"


def test_apply_migrations_creates_schema_and_tracks(clean_db):
    applied = apply_migrations(clean_db)
    assert [m.filename for m in applied] == [
        "001_foundational_schema.sql",
        "002_schema_suggestions.sql",
        "003_build_lifecycle.sql",
        "004_activation_state.sql",
    ]

    with psycopg.connect(clean_db) as conn:
        assert _table_exists(conn, "schema_migrations")
        assert _table_exists(conn, "raw_records")
        assert _table_exists(conn, "dataset_schema_versions")
        assert _table_exists(conn, "dataset_schema_columns")
        rows = conn.execute(
            "SELECT version, filename FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert rows == [
            ("001", "001_foundational_schema.sql"),
            ("002", "002_schema_suggestions.sql"),
            ("003", "003_build_lifecycle.sql"),
            ("004", "004_activation_state.sql"),
        ]


def test_apply_migrations_is_idempotent(clean_db):
    first = apply_migrations(clean_db)
    second = apply_migrations(clean_db)
    assert len(first) == 4
    assert second == []

    with psycopg.connect(clean_db) as conn:
        count = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
        assert count == 4


def test_migration_status_reports_pending_and_applied(clean_db):
    before = migration_status(clean_db)
    assert before["applied"] == []
    assert before["pending"] == [
        "001_foundational_schema.sql",
        "002_schema_suggestions.sql",
        "003_build_lifecycle.sql",
        "004_activation_state.sql",
    ]

    apply_migrations(clean_db)
    after = migration_status(clean_db)
    assert after["applied"] == [
        "001_foundational_schema.sql",
        "002_schema_suggestions.sql",
        "003_build_lifecycle.sql",
        "004_activation_state.sql",
    ]
    assert after["pending"] == []


def test_failed_migration_rolls_back_and_is_not_recorded(clean_db, tmp_path: Path):
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    (migrations_dir / "001_ok.sql").write_text(
        "CREATE TABLE ok_table(id integer);", encoding="utf-8"
    )

    applied = apply_migrations(clean_db, migrations_dir=migrations_dir)
    assert [m.filename for m in applied] == ["001_ok.sql"]

    # Add a bad migration after first was applied.
    (migrations_dir / "002_bad.sql").write_text(
        "CREATE TABLE bad_table(id integer); INSERT INTO bad_table(id) VALUES ('nope');",
        encoding="utf-8",
    )

    with pytest.raises(Exception):
        apply_migrations(clean_db, migrations_dir=migrations_dir)

    with psycopg.connect(clean_db) as conn:
        assert _table_exists(conn, "ok_table")
        assert not _table_exists(conn, "bad_table")
        rows = conn.execute(
            "SELECT version, filename FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert rows == [("001", "001_ok.sql")]

"""Environment-based configuration for SchoolSync.

All settings come from environment variables (optionally loaded from .env).
No credentials or connection strings are hardcoded.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def load_env(env_file: str | Path | None = None) -> None:
    """Load a .env file if present.

    Does not override already-set environment variables.
    """
    if env_file is None:
        # Default to project-root .env when invoked from the repository.
        env_file = Path.cwd() / ".env"
    load_dotenv(dotenv_path=env_file, override=False)


@dataclass(frozen=True)
class Settings:
    database_url: str
    test_database_url: str | None = None
    base_url: str = "http://localhost:8000"
    tenant_keys_file: str | None = None

    @classmethod
    def from_env(cls, *, require_database_url: bool = True) -> "Settings":
        load_env()
        database_url = os.environ.get("DATABASE_URL", "").strip()
        test_database_url = os.environ.get("TEST_DATABASE_URL", "").strip() or None
        base_url = os.environ.get("BASE_URL", "http://localhost:8000").strip() or "http://localhost:8000"
        tenant_keys_file = os.environ.get("TENANT_KEYS_FILE", "").strip() or None

        if require_database_url and not database_url:
            raise ConfigError(
                "DATABASE_URL is required. Set it in the environment or in a .env file "
                "(see .env.example)."
            )
        return cls(
            database_url=database_url,
            test_database_url=test_database_url,
            base_url=base_url,
            tenant_keys_file=tenant_keys_file,
        )


def get_database_url(*, require: bool = True) -> str:
    settings = Settings.from_env(require_database_url=require)
    return settings.database_url


def get_test_database_url(*, require: bool = True) -> str:
    load_env()
    value = os.environ.get("TEST_DATABASE_URL", "").strip()
    if require and not value:
        raise ConfigError(
            "TEST_DATABASE_URL is required for database tests. Set it in the environment "
            "or in a .env file (see .env.example)."
        )
    return value

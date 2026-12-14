import os
from pathlib import Path

import pytest

from app.core.config import ConfigError, Settings


def test_settings_from_env_requires_database_url(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv("BASE_URL", "http://example.test")
    # run in temp dir so load_env() won't pick up the repo .env
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError):
        Settings.from_env(require_database_url=True)


def test_settings_from_env_reads_values(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/db")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://u:p@localhost:5432/db_test")
    monkeypatch.setenv("BASE_URL", "http://localhost:9000")
    settings = Settings.from_env(require_database_url=True)
    assert settings.database_url == "postgresql://u:p@localhost:5432/db"
    assert settings.test_database_url == "postgresql://u:p@localhost:5432/db_test"
    assert settings.base_url == "http://localhost:9000"


def test_settings_database_url_optional_when_not_required(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    settings = Settings.from_env(require_database_url=False)
    assert settings.database_url == ""
    assert settings.test_database_url is None

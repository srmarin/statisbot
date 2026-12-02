"""Configuration loading: defaults, TOML, environment priority and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from statisbot.config import Settings, load_settings


def test_defaults() -> None:
    settings = Settings()
    assert settings.app.tz == "Europe/Madrid"
    assert settings.app.retention_days == 365
    assert settings.llm.policy == "zdr_strict"
    assert settings.llm.allow_non_zdr_fallback is False
    assert settings.llm.roles["fast"].min_context == 16_000


def test_toml_file_is_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "config.toml").write_text(
        """
[app]
tz = "Atlantic/Canary"
retention_days = 30

[llm]
monthly_budget_usd = 2.5
""",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    settings = load_settings()
    assert settings.app.tz == "Atlantic/Canary"
    assert settings.app.retention_days == 30
    assert settings.llm.monthly_budget_usd == 2.5


def test_environment_overrides_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "config.toml").write_text(
        """
[app]
tz = "Atlantic/Canary"
""",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("STATISBOT_APP__TZ", "Europe/Madrid")
    monkeypatch.setenv("STATISBOT_TELEGRAM__BOT_TOKEN", "secret-token")

    settings = load_settings()
    assert settings.app.tz == "Europe/Madrid"
    assert settings.telegram.bot_token.get_secret_value() == "secret-token"


def test_public_dict_redacts_the_token() -> None:
    settings = Settings(telegram={"bot_token": "123:abc"})
    assert settings.as_public_dict()["telegram"]["bot_token"] == "***"


def test_unknown_timezone_fails_at_startup() -> None:
    with pytest.raises(ValidationError, match="unknown timezone"):
        Settings(app={"tz": "Mars/Olympus_Mons"})


def test_negative_retention_is_rejected() -> None:
    with pytest.raises(ValidationError, match="retention_days"):
        Settings(app={"retention_days": -1})


def test_negative_budget_is_rejected() -> None:
    with pytest.raises(ValidationError, match="monthly_budget_usd"):
        Settings(llm={"monthly_budget_usd": -0.5})


def test_settings_are_frozen() -> None:
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.app.tz = "UTC"  # type: ignore[misc]

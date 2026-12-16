"""Configuration loading: defaults, TOML, environment priority and validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from statisbot.config import Settings, load_settings


def test_defaults() -> None:
    settings = Settings()
    assert settings.app.tz == "Europe/Madrid"
    assert settings.app.retention_days == 365
    assert settings.llm.policy == "zdr_strict"
    assert settings.llm.model == ""
    assert settings.llm.max_candidates == 5
    assert settings.llm.summary_deadline_seconds == 90.0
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


def test_public_dict_is_json_safe_and_redacted() -> None:
    settings = Settings(telegram={"bot_token": "123:abc"}, llm={"api_key": "sk-x"})
    data = settings.as_public_dict()
    assert data["telegram"]["bot_token"] == "***"
    assert data["llm"]["api_key"] == "***"
    json.dumps(data)  # must not raise


def test_unknown_timezone_fails_at_startup() -> None:
    with pytest.raises(ValidationError, match="unknown timezone"):
        Settings(app={"tz": "Mars/Olympus_Mons"})


def test_negative_retention_is_rejected() -> None:
    with pytest.raises(ValidationError, match="retention_days"):
        Settings(app={"retention_days": -1})


def test_negative_budget_is_rejected() -> None:
    with pytest.raises(ValidationError, match="monthly_budget_usd"):
        Settings(llm={"monthly_budget_usd": -0.5})


def test_unknown_llm_role_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown LLM roles"):
        Settings(llm={"roles": {"fats": {"min_context": 1000}}})


def test_audio_role_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown LLM roles"):
        Settings(llm={"roles": {"audio": {"min_context": 1000}}})


def test_zdr_dynamic_policy_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(llm={"policy": "zdr_dynamic"})


def test_partial_roles_are_completed_with_defaults() -> None:
    settings = Settings(llm={"roles": {"fast": {"min_context": 5000}}})
    assert settings.llm.roles["fast"].min_context == 5000
    assert settings.llm.roles["smart"].min_context == 128_000
    assert set(settings.llm.roles) == {"fast", "smart", "game"}


@pytest.mark.parametrize(
    "llm",
    [
        {"chunk_size": 0},
        {"chunk_size": -1},
        {"max_messages_per_summary": 0},
        {"min_uptime": 101},
        {"min_uptime": -1},
        {"timeout_seconds": 0},
        {"max_candidates": 0},
        {"summary_deadline_seconds": 0},
        {"summary_deadline_seconds": -1.5},
        {"unknown_cost_price_per_m": -0.01},
    ],
)
def test_invalid_numeric_settings_are_rejected(llm: dict) -> None:
    with pytest.raises(ValidationError):
        Settings(llm=llm)


def test_settings_are_frozen() -> None:
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.app.tz = "UTC"  # type: ignore[misc]

"""Configuration.

Priority, highest first: init arguments, environment, ``.env``, ``config.toml``,
defaults. Nested keys use a double underscore, e.g. ``STATISBOT_TELEGRAM__BOT_TOKEN``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


class RoleConfig(BaseModel):
    """Floors for a model role. Models themselves are discovered, never pinned here."""

    model_config = ConfigDict(frozen=True)

    min_context: int = 16_000
    max_price_in_per_m: float | None = None


def _default_roles() -> dict[str, RoleConfig]:
    return {
        "fast": RoleConfig(min_context=16_000, max_price_in_per_m=0.10),
        "smart": RoleConfig(min_context=128_000, max_price_in_per_m=0.50),
        "audio": RoleConfig(min_context=32_000),
    }


class LLMConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    policy: Literal["zdr_strict", "zdr_dynamic", "non_zdr_fallback"] = "zdr_strict"
    monthly_budget_usd: float = 1.0
    allow_non_zdr_fallback: bool = False
    base_url: str = "https://openrouter.ai/api/v1"
    app_url: str = "https://github.com/srmarin/statisbot"
    app_title: str = "statisbot"
    timeout_seconds: float = 30.0
    roles: dict[str, RoleConfig] = Field(default_factory=_default_roles)

    @field_validator("monthly_budget_usd")
    @classmethod
    def _non_negative_budget(cls, value: float) -> float:
        if value < 0:
            raise ValueError("monthly_budget_usd cannot be negative")
        return value


class AppConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    tz: str = "Europe/Madrid"
    retention_days: int = 365
    db_path: Path = Path("data/statisbot.db")
    log_level: str = "INFO"

    @field_validator("tz")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone: {value!r}") from exc
        return value

    @field_validator("retention_days")
    @classmethod
    def _non_negative_days(cls, value: int) -> int:
        if value < 0:
            raise ValueError("retention_days cannot be negative")
        return value


class TelegramConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    bot_token: SecretStr = SecretStr("")
    allowed_chat_ids: set[int] = Field(default_factory=set)
    admin_user_ids: set[int] = Field(default_factory=set)


class Settings(BaseSettings):
    """Root settings object. Import :func:`get_settings` instead of building one."""

    model_config = SettingsConfigDict(
        env_prefix="STATISBOT_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        toml_file=Path("config.toml"),
        extra="ignore",
        frozen=True,
    )

    app: AppConfig = Field(default_factory=AppConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Environment beats the TOML file, which beats defaults.
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            TomlConfigSettingsSource(settings_cls),
            file_secret_settings,
        )

    def as_public_dict(self) -> dict[str, Any]:
        """Settings safe to log: secrets redacted."""
        data = self.model_dump()
        token = data["telegram"]["bot_token"]
        data["telegram"]["bot_token"] = "***" if token else ""
        return data


def load_settings(**overrides: Any) -> Settings:
    """Build settings from config.toml, environment and explicit overrides."""
    return Settings(**overrides)

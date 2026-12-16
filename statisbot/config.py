"""Configuration.

Priority, highest first: init arguments, environment, ``.env``, ``config.toml``,
defaults. Nested keys use a double underscore, e.g. ``STATISBOT_TELEGRAM__BOT_TOKEN``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


class RoleConfig(BaseModel):
    """Floors for a model role, and optionally which models to try first."""

    model_config = ConfigDict(frozen=True)

    min_context: int = 16_000
    max_price_in_per_m: float | None = None
    # Completion ceiling. Unset, the prompt ceiling covers both, which rules out
    # most models: completions usually cost several times the prompt.
    max_price_out_per_m: float | None = None
    # Discovery ranks by price, and the cheapest model is rarely the funniest.
    # These are tried first, in order, but only if discovery accepts them, so
    # the price and ZDR rules still hold. None available: plain discovery.
    prefer: tuple[str, ...] = ()


KNOWN_ROLES = frozenset({"fast", "smart", "game"})


def _default_roles() -> dict[str, RoleConfig]:
    return {
        "fast": RoleConfig(min_context=16_000, max_price_in_per_m=0.10, max_price_out_per_m=0.40),
        "smart": RoleConfig(min_context=128_000, max_price_in_per_m=0.50),
        # /juicio and /porra: short calls where the writing is the whole point.
        "game": RoleConfig(
            min_context=32_000,
            max_price_in_per_m=0.80,
            max_price_out_per_m=2.50,
            prefer=(
                "mistralai/mistral-large-2512",
                "mistralai/mistral-large-4-0",
                "qwen/qwen3-235b-a22b-2507",
            ),
        ),
    }


class LLMConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    api_key: SecretStr = SecretStr("")
    # Explicit model override. Accepts an OpenRouter preset ("@preset/cheapest")
    # or a plain model ID. Empty (the default) means "discover from the catalog".
    model: str = ""
    policy: Literal["zdr_strict", "non_zdr_fallback"] = "zdr_strict"
    monthly_budget_usd: float = 1.0
    # Sub-cap for the opt-in weekly roast, inside monthly_budget_usd. One short
    # paragraph per chat and week costs a fraction of a cent; 0 disables the
    # LLM roast and leaves the canned fallback.
    roast_budget_usd: float = 0.05
    # Sub-cap for /juicio and /porra, also inside monthly_budget_usd, so a
    # quarrelsome week cannot leave the group without summaries. 0 disables them.
    games_budget_usd: float = 0.40
    base_url: str = "https://openrouter.ai/api/v1"
    app_url: str = "https://github.com/srmarin/statisbot"
    app_title: str = "statisbot"
    timeout_seconds: float = 30.0
    # Upper bound for one whole summary, including every map-reduce call. The
    # per-call timeout is the HTTP timeout; this is what stops a report from
    # hanging for minutes.
    summary_deadline_seconds: float = 90.0
    max_messages_per_summary: int = 600
    chunk_size: int = 40
    # Discovery returns every model that matches the role's floors; the gateway
    # only tries this many before giving up.
    max_candidates: int = 5
    min_uptime: float = 90.0
    # Used only when the provider omits cost metadata and the model is absent
    # from the catalog. Failing open would let spend run unbounded, so an
    # unknown call is priced at this ceiling instead.
    unknown_cost_price_per_m: float = 1.0
    roles: dict[str, RoleConfig] = Field(default_factory=_default_roles)

    @field_validator(
        "monthly_budget_usd", "roast_budget_usd", "games_budget_usd", "unknown_cost_price_per_m"
    )
    @classmethod
    def _non_negative_budget(cls, value: float) -> float:
        if value < 0:
            raise ValueError("must not be negative")
        return value

    @field_validator("chunk_size", "max_messages_per_summary", "max_candidates")
    @classmethod
    def _positive_count(cls, value: int) -> int:
        if value < 1:
            raise ValueError("must be at least 1")
        return value

    @field_validator("min_uptime")
    @classmethod
    def _percentage(cls, value: float) -> float:
        if not 0 <= value <= 100:
            raise ValueError("min_uptime must be between 0 and 100")
        return value

    @field_validator("timeout_seconds")
    @classmethod
    def _positive_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("timeout_seconds must be positive")
        return value

    @field_validator("summary_deadline_seconds")
    @classmethod
    def _positive_deadline(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("summary_deadline_seconds must be positive")
        return value

    @field_validator("roles")
    @classmethod
    def _known_roles_only(cls, value: dict[str, RoleConfig]) -> dict[str, RoleConfig]:
        # A typo in a role name would otherwise silently disable the role and
        # fall back to "fast".
        unknown = set(value) - KNOWN_ROLES
        if unknown:
            raise ValueError(
                f"unknown LLM roles: {sorted(unknown)}; expected {sorted(KNOWN_ROLES)}"
            )
        return {**_default_roles(), **value}

    @property
    def enabled(self) -> bool:
        return bool(self.api_key.get_secret_value())


class AppConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    tz: str = "Europe/Madrid"
    retention_days: int = 365
    # Activity metadata (who spoke, when and to whom, never the text) is what
    # progression is rebuilt from. None keeps it indefinitely; an integer
    # prunes it on its own window, independent of the message text.
    stats_retention_days: int | None = None
    db_path: Path = Path("data/statisbot.db")
    log_level: str = "INFO"
    # Silent days after which a member's plant (/planta) is shown as wilted.
    # Wilting is cosmetic: growth is kept and the next active day revives it.
    plant_wilt_days: int = 4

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

    @field_validator("plant_wilt_days")
    @classmethod
    def _positive_wilt_days(cls, value: int) -> int:
        if value < 1:
            raise ValueError("plant_wilt_days must be at least 1")
        return value

    @field_validator("stats_retention_days")
    @classmethod
    def _non_negative_stats_days(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("stats_retention_days cannot be negative")
        return value


class TelegramConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    bot_token: SecretStr = SecretStr("")
    allowed_chat_ids: set[int] = Field(default_factory=set)
    admin_user_ids: set[int] = Field(default_factory=set)


class BitsConfig(BaseModel):
    """Small recurring bits (#20). Each one switches off on its own."""

    model_config = ConfigDict(frozen=True)

    # /mapa [semana|mes]: weekday x hour heatmap PNG from the activity ledger.
    heatmap: bool = True
    # The weekly report's "palabra de la semana" block and /palabra.
    word_of_week: bool = True
    # Modo silencio is opt-in per chat: only these chats (which must also be
    # allowlisted) get the "¿estáis muertos?" nudge. Empty disables it.
    silence_chat_ids: set[int] = Field(default_factory=set)
    # Waking hours of silence before the nudge; night hours do not count.
    silence_hours: float = 8.0
    # Local waking window [wake, sleep): silence is only measured and the
    # nudge only posted inside it.
    silence_wake_hour: int = 10
    silence_sleep_hour: int = 23

    @field_validator("silence_hours")
    @classmethod
    def _positive_hours(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("silence_hours must be positive")
        return value

    @model_validator(mode="after")
    def _waking_window(self) -> BitsConfig:
        if not 0 <= self.silence_wake_hour < self.silence_sleep_hour <= 24:
            raise ValueError("need 0 <= silence_wake_hour < silence_sleep_hour <= 24")
        return self


class Settings(BaseSettings):
    """Root settings object. Load it with :func:`load_settings`; constructing it
    directly is only for tests."""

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
    bits: BitsConfig = Field(default_factory=BitsConfig)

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
        """Settings safe to log: secrets redacted, JSON-serialisable."""
        data = self.model_dump(mode="json")
        data["telegram"]["bot_token"] = "***" if data["telegram"]["bot_token"] else ""
        data["llm"]["api_key"] = "***" if data["llm"]["api_key"] else ""
        return data


def load_settings(**overrides: Any) -> Settings:
    """Build settings from config.toml, environment and explicit overrides."""
    return Settings(**overrides)

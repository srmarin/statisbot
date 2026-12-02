"""Model discovery.

Hardcoding model IDs is the same class of mistake as hardcoding the UTC offset:
the catalog changes weekly. Instead we join OpenRouter's ZDR endpoint list with
its model metadata, cache the result in SQLite and let roles select from it.

Two data sources:

* ``/api/v1/endpoints/zdr`` — every endpoint eligible for Zero Data Retention.
* ``/api/v1/models`` — context length, modality and list pricing per model.

Note that ``zdr: true`` on a request still permits "Safety Retention" endpoints
unless the account privacy setting excludes them, so strict mode additionally
filters on ``safety_retention == false`` here.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from statisbot.db.connection import Database
from statisbot.domain.time import iso_utc, parse_iso_utc

logger = logging.getLogger(__name__)

ZDR_PATH = "/endpoints/zdr"
MODELS_PATH = "/models"

# Not chat models, however text-heavy their metadata looks.
_EXCLUDED = ("rerank", "embed", "whisper", "tts", "asr")

Fetcher = Callable[[str], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class CatalogModel:
    model_id: str
    context_length: int
    prompt_price: float  # USD per million input tokens
    completion_price: float  # USD per million output tokens
    strict_zdr: bool
    audio_input: bool
    uptime: float


class ModelCatalog:
    def __init__(
        self,
        db: Database,
        *,
        base_url: str,
        fetcher: Fetcher | None = None,
        ttl: timedelta = timedelta(hours=24),
    ) -> None:
        self._db = db
        self._base_url = base_url.rstrip("/")
        self._fetcher = fetcher or _http_fetch
        self._ttl = ttl

    # -- fetching ----------------------------------------------------------

    async def refresh(self) -> int:
        """Fetch and replace the snapshot. Returns the number of models kept.

        A malformed or empty response is rejected before anything is written:
        replacing a working catalog with nothing would silently disable the
        summaries until the next successful refresh.
        """
        endpoints = await self._fetcher(self._base_url + ZDR_PATH)
        models = await self._fetcher(self._base_url + MODELS_PATH)

        parsed = parse_catalog(endpoints, models)
        if not parsed:
            raise ValueError("refusing to replace the model catalog with an empty snapshot")

        fetched_at = iso_utc(datetime.now(UTC))

        async with self._db.transaction() as connection:
            await connection.execute("DELETE FROM model_catalog")
            await connection.executemany(
                """
                INSERT INTO model_catalog (
                    model_id, context_length, prompt_price, completion_price,
                    strict_zdr, audio_input, uptime, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        model.model_id,
                        model.context_length,
                        model.prompt_price,
                        model.completion_price,
                        int(model.strict_zdr),
                        int(model.audio_input),
                        model.uptime,
                        fetched_at,
                    )
                    for model in parsed
                ],
            )

        logger.info("model catalog refreshed: %s models", len(parsed))
        return len(parsed)

    async def ensure_fresh(self) -> None:
        stamps = await self._db.fetchall("SELECT MAX(fetched_at) AS stamp FROM model_catalog")
        stamp = stamps[0]["stamp"] if stamps else None
        if stamp is not None:
            age = datetime.now(UTC) - parse_iso_utc(str(stamp))
            if age < self._ttl:
                return
        try:
            await self.refresh()
        except Exception:
            # A stale catalog is better than no bot; report and keep going.
            logger.exception("model catalog refresh failed, keeping the previous snapshot")

    # -- queries -----------------------------------------------------------

    async def all_models(self) -> list[CatalogModel]:
        rows = await self._db.fetchall("SELECT * FROM model_catalog")
        return [
            CatalogModel(
                model_id=str(row["model_id"]),
                context_length=int(row["context_length"]),
                prompt_price=float(row["prompt_price"]),
                completion_price=float(row["completion_price"]),
                strict_zdr=bool(row["strict_zdr"]),
                audio_input=bool(row["audio_input"]),
                uptime=float(row["uptime"] or 0.0),
            )
            for row in rows
        ]

    async def candidates(
        self,
        *,
        min_context: int,
        max_price_in_per_m: float | None,
        min_uptime: float,
        require_audio: bool = False,
        strict_zdr: bool = True,
    ) -> list[str]:
        """Ranked model IDs for a role: cheapest first, then most reliable."""
        models = [
            model
            for model in await self.all_models()
            if model.context_length >= min_context
            and model.uptime >= min_uptime
            and (model.strict_zdr or not strict_zdr)
            and (model.audio_input or not require_audio)
            and (max_price_in_per_m is None or model.prompt_price <= max_price_in_per_m)
        ]
        models.sort(key=lambda m: (m.prompt_price, m.completion_price, -m.uptime, m.model_id))
        return [model.model_id for model in models]

    async def price_of(self, model_id: str) -> tuple[float, float]:
        row = await self._db.fetchone(
            "SELECT prompt_price, completion_price FROM model_catalog WHERE model_id = ?",
            (model_id,),
        )
        if row is None:
            return 0.0, 0.0
        return float(row["prompt_price"]), float(row["completion_price"])


def parse_catalog(
    endpoints_payload: dict[str, Any],
    models_payload: dict[str, Any],
) -> list[CatalogModel]:
    """Join the ZDR endpoint list with model metadata.

    Aggregates per model: the best context, the cheapest price, the fastest
    provider, and whether any eligible endpoint is fully zero-retention.
    """
    if not isinstance(endpoints_payload, dict) or not isinstance(models_payload, dict):
        raise ValueError("unexpected catalog payload: expected objects")

    endpoints = endpoints_payload.get("data")
    models_data = models_payload.get("data")
    if not isinstance(endpoints, list) or not isinstance(models_data, list):
        raise ValueError("unexpected catalog payload: expected data lists")

    models = {
        model["id"]: model for model in models_data if isinstance(model, dict) and "id" in model
    }

    aggregated: dict[str, CatalogModel] = {}

    for endpoint in endpoints:
        model_id = endpoint.get("model_id")
        if not isinstance(model_id, str) or model_id not in models:
            continue

        meta = models[model_id]
        if not _is_chat_model(model_id, meta):
            continue

        architecture = meta.get("architecture") or {}
        pricing = endpoint.get("pricing") or {}
        prompt = _price(pricing.get("prompt"))
        completion = _price(pricing.get("completion"))
        context = int(endpoint.get("context_length") or meta.get("context_length") or 0)
        uptime = _uptime(endpoint.get("uptime_last_30m"), endpoint.get("uptime_last_1d"))
        strict = endpoint.get("safety_retention") is False
        audio = "audio" in (architecture.get("input_modalities") or [])

        existing = aggregated.get(model_id)
        if existing is None:
            aggregated[model_id] = CatalogModel(
                model_id=model_id,
                context_length=context,
                prompt_price=prompt,
                completion_price=completion,
                strict_zdr=strict,
                audio_input=audio,
                uptime=uptime,
            )
            continue

        aggregated[model_id] = CatalogModel(
            model_id=model_id,
            context_length=max(existing.context_length, context),
            prompt_price=min(existing.prompt_price, prompt),
            completion_price=min(existing.completion_price, completion),
            strict_zdr=existing.strict_zdr or strict,
            audio_input=existing.audio_input or audio,
            uptime=max(existing.uptime, uptime),
        )

    return sorted(aggregated.values(), key=lambda model: model.model_id)


def _is_chat_model(model_id: str, meta: dict[str, Any]) -> bool:
    lowered = model_id.lower()
    if any(marker in lowered for marker in _EXCLUDED):
        return False
    architecture = meta.get("architecture") or {}
    return "text" in (architecture.get("output_modalities") or [])


def _price(value: Any) -> float:
    try:
        return float(value) * 1_000_000  # OpenRouter quotes USD per token
    except (TypeError, ValueError):
        return float("inf")


def _uptime(*values: Any) -> float:
    numbers = [float(value) for value in values if isinstance(value, int | float)]
    return max(numbers) if numbers else 0.0


async def _http_fetch(url: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(url)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"unexpected catalog payload from {url}")
    return payload

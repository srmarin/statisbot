"""Catalog discovery: joining ZDR endpoints with model metadata."""

from __future__ import annotations

from datetime import timedelta

import pytest

from statisbot.services.catalog import ModelCatalog, parse_catalog

MODELS = {
    "data": [
        {
            "id": "cheap/chat",
            "context_length": 32_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "big/chat",
            "context_length": 200_000,
            "architecture": {
                "input_modalities": ["text", "audio"],
                "output_modalities": ["text"],
            },
        },
        {
            "id": "audio/chat",
            "context_length": 100_000,
            "architecture": {"input_modalities": ["audio"], "output_modalities": ["text"]},
        },
        {
            "id": "pricy/chat",
            "context_length": 200_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "cohere/rerank-4",
            "context_length": 100_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
    ]
}

ZDR = {
    "data": [
        {
            "model_id": "cheap/chat",
            "context_length": 32_000,
            "pricing": {"prompt": "0.00000002", "completion": "0.0000002"},
            "safety_retention": False,
            "uptime_last_30m": 99.0,
        },
        {
            # Same model, second provider: worse price, bigger context.
            "model_id": "cheap/chat",
            "context_length": 64_000,
            "pricing": {"prompt": "0.00000005", "completion": "0.0000005"},
            "safety_retention": False,
            "uptime_last_30m": 95.0,
        },
        {
            "model_id": "big/chat",
            "context_length": 200_000,
            "pricing": {"prompt": "0.000001", "completion": "0.000004"},
            "safety_retention": False,
            "uptime_last_30m": 98.0,
        },
        {
            "model_id": "audio/chat",
            "context_length": 100_000,
            "pricing": {"prompt": "0.0000001", "completion": "0.0000002"},
            "safety_retention": False,
            "uptime_last_30m": 99.0,
        },
        {
            "model_id": "pricy/chat",
            "context_length": 200_000,
            "pricing": {"prompt": "0.00005", "completion": "0.00005"},
            "safety_retention": True,  # Safety Retention only, not strict ZDR
            "uptime_last_30m": 99.0,
        },
        {
            "model_id": "cohere/rerank-4",
            "context_length": 100_000,
            "pricing": {"prompt": "0.0000001", "completion": "0"},
            "safety_retention": False,
            "uptime_last_30m": 99.0,
        },
        {"model_id": "unknown/model", "pricing": {"prompt": "0", "completion": "0"}},
    ]
}


def test_parse_joins_and_aggregates() -> None:
    models = {model.model_id: model for model in parse_catalog(ZDR, MODELS)}

    assert "cohere/rerank-4" not in models
    assert "unknown/model" not in models

    cheap = models["cheap/chat"]
    assert cheap.context_length == 64_000  # best of the two endpoints
    assert cheap.prompt_price == pytest.approx(0.02)  # per million, cheapest
    assert cheap.strict_zdr is True

    assert models["audio/chat"].audio_input is True
    assert models["big/chat"].audio_input is True


def test_safety_retention_only_is_not_strict() -> None:
    models = {model.model_id: model for model in parse_catalog(ZDR, MODELS)}
    assert models["pricy/chat"].strict_zdr is False


class FakeFetcher:
    def __init__(self, payloads: dict[str, dict]) -> None:
        self.payloads = payloads
        self.calls: list[str] = []

    async def __call__(self, url: str) -> dict:
        self.calls.append(url)
        return self.payloads[url]


@pytest.fixture
def fetcher() -> FakeFetcher:
    return FakeFetcher(
        {
            "https://openrouter.test/api/v1/endpoints/zdr": ZDR,
            "https://openrouter.test/api/v1/models": MODELS,
        }
    )


@pytest.fixture
def catalog(db, fetcher) -> ModelCatalog:
    return ModelCatalog(db, base_url="https://openrouter.test/api/v1", fetcher=fetcher)


async def test_refresh_then_query_by_role(catalog, fetcher) -> None:
    assert await catalog.refresh() == 4  # cheap, big, audio, pricy
    assert len(fetcher.calls) == 2

    cheap = await catalog.candidates(min_context=16_000, max_price_in_per_m=0.10, min_uptime=90)
    assert cheap == ["cheap/chat", "audio/chat"]  # cheapest first


async def test_context_floor_excludes_small_models(catalog) -> None:
    await catalog.refresh()
    big = await catalog.candidates(min_context=128_000, max_price_in_per_m=None, min_uptime=90)
    assert big == ["big/chat"]


async def test_audio_role_requires_audio_input(catalog) -> None:
    await catalog.refresh()
    audio = await catalog.candidates(
        min_context=16_000, max_price_in_per_m=None, min_uptime=90, require_audio=True
    )
    assert set(audio) == {"big/chat", "audio/chat"}


async def test_strict_mode_excludes_safety_retention_models(catalog) -> None:
    await catalog.refresh()
    strict = await catalog.candidates(
        min_context=16_000, max_price_in_per_m=None, min_uptime=90, strict_zdr=True
    )
    permissive = await catalog.candidates(
        min_context=16_000, max_price_in_per_m=None, min_uptime=90, strict_zdr=False
    )
    assert "pricy/chat" not in strict
    assert "pricy/chat" in permissive


async def test_uptime_floor_is_applied(catalog) -> None:
    await catalog.refresh()
    candidates = await catalog.candidates(
        min_context=16_000, max_price_in_per_m=None, min_uptime=99.5
    )
    assert candidates == []


async def test_ensure_fresh_respects_the_ttl(catalog, fetcher) -> None:
    await catalog.ensure_fresh()
    await catalog.ensure_fresh()
    assert len(fetcher.calls) == 2  # one refresh, not two


async def test_ensure_fresh_refreshes_once_stale(db, fetcher) -> None:
    catalog = ModelCatalog(
        db,
        base_url="https://openrouter.test/api/v1",
        fetcher=fetcher,
        ttl=timedelta(seconds=0),
    )
    await catalog.ensure_fresh()
    await catalog.ensure_fresh()
    assert len(fetcher.calls) == 4


async def test_price_lookup(catalog) -> None:
    await catalog.refresh()
    assert await catalog.price_of("cheap/chat") == pytest.approx((0.02, 0.2))
    assert await catalog.price_of("nope") == (0.0, 0.0)


async def test_empty_snapshot_does_not_wipe_the_cache(catalog, fetcher) -> None:
    await catalog.refresh()
    before = await catalog.all_models()
    assert before

    fetcher.payloads["https://openrouter.test/api/v1/endpoints/zdr"] = {"data": []}
    fetcher.payloads["https://openrouter.test/api/v1/models"] = {"data": []}

    with pytest.raises(ValueError, match="empty snapshot"):
        await catalog.refresh()

    assert len(await catalog.all_models()) == len(before)


async def test_malformed_payload_is_rejected(catalog, fetcher) -> None:
    fetcher.payloads["https://openrouter.test/api/v1/models"] = {"unexpected": True}
    with pytest.raises(ValueError, match="payload"):
        await catalog.refresh()


def test_parse_rejects_non_list_data() -> None:
    with pytest.raises(ValueError, match="payload"):
        parse_catalog({"data": "nope"}, {"data": []})

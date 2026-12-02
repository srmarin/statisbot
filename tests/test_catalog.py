"""Catalog discovery: joining ZDR endpoints with model metadata."""

from __future__ import annotations

from datetime import timedelta

import pytest

from statisbot.services.catalog import ModelCatalog, parse_catalog

SUPPORTED = ["temperature", "max_tokens"]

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
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "mixed/chat",
            "context_length": 100_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "pricy/chat",
            "context_length": 200_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "flaky/chat",
            "context_length": 100_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "disabled/chat",
            "context_length": 100_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "noparams/chat",
            "context_length": 100_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "broken/chat",
            "context_length": 100_000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        },
        {
            "id": "nan/chat",
            "context_length": 100_000,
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
            "status": 0,
            "context_length": 32_000,
            "pricing": {"prompt": "0.00000002", "completion": "0.0000002"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 4096,
            "uptime_last_30m": 99.0,
            "uptime_last_1d": 97.0,
        },
        {
            # Same model, second provider: worse price, bigger context.
            "model_id": "cheap/chat",
            "status": 0,
            "context_length": 64_000,
            "pricing": {"prompt": "0.00000005", "completion": "0.0000005"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 8192,
            "uptime_last_30m": 95.0,
            "uptime_last_1d": 99.0,
        },
        {
            # Would blow up the price and looks attractive, but only supports one
            # of the two parameters the gateway always sends, so it is ignored.
            "model_id": "cheap/chat",
            "status": 0,
            "context_length": 500_000,
            "pricing": {"prompt": "0.000001", "completion": "0.000001"},
            "safety_retention": False,
            "supported_parameters": ["temperature"],
            "max_completion_tokens": 200_000,
            "uptime_last_30m": 100.0,
        },
        {
            "model_id": "big/chat",
            "status": 0,
            "context_length": 200_000,
            "pricing": {"prompt": "0.000001", "completion": "0.000004"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 16_000,
            "uptime_last_30m": 98.0,
            "uptime_last_1d": 99.0,
        },
        {
            # One strict endpoint and one with safety retention: not strict.
            "model_id": "mixed/chat",
            "status": 0,
            "context_length": 100_000,
            "pricing": {"prompt": "0.0000002", "completion": "0.0000004"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 8000,
            "uptime_last_30m": 99.0,
        },
        {
            "model_id": "mixed/chat",
            "status": 0,
            "context_length": 150_000,
            "pricing": {"prompt": "0.0000001", "completion": "0.0000002"},
            "safety_retention": True,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 4000,
            "uptime_last_30m": 99.0,
        },
        {
            "model_id": "pricy/chat",
            "status": 0,
            "context_length": 200_000,
            "pricing": {"prompt": "0.00005", "completion": "0.00005"},
            "safety_retention": True,  # Safety Retention only, not strict ZDR
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 32_000,
            "uptime_last_30m": 99.0,
        },
        {
            # The 30-minute figure is bad even though the daily one is healthy.
            "model_id": "flaky/chat",
            "status": 0,
            "context_length": 100_000,
            "pricing": {"prompt": "0.00000001", "completion": "0.00000002"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 8000,
            "uptime_last_30m": 50.0,
            "uptime_last_1d": 99.0,
        },
        {
            "model_id": "disabled/chat",
            "status": -5,
            "context_length": 100_000,
            "pricing": {"prompt": "0.0000001", "completion": "0.0000002"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 8000,
            "uptime_last_30m": 99.0,
        },
        {
            "model_id": "noparams/chat",
            "status": 0,
            "context_length": 100_000,
            "pricing": {"prompt": "0.0000001", "completion": "0.0000002"},
            "safety_retention": False,
            "supported_parameters": ["temperature"],
            "max_completion_tokens": 8000,
            "uptime_last_30m": 99.0,
        },
        {
            "model_id": "broken/chat",
            "status": 0,
            "context_length": "not-a-number",
            "pricing": {"prompt": "0.0000001", "completion": "0.0000002"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 8000,
            "uptime_last_30m": 99.0,
        },
        {
            "model_id": "nan/chat",
            "status": 0,
            "context_length": 100_000,
            "pricing": {"prompt": "NaN", "completion": "0"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 8000,
            "uptime_last_30m": 99.0,
        },
        {
            "model_id": "cohere/rerank-4",
            "status": 0,
            "context_length": 100_000,
            "pricing": {"prompt": "0.0000001", "completion": "0"},
            "safety_retention": False,
            "supported_parameters": SUPPORTED,
            "max_completion_tokens": 8000,
            "uptime_last_30m": 99.0,
        },
        {"model_id": "unknown/model", "status": 0, "pricing": {"prompt": "0", "completion": "0"}},
        "not-an-endpoint",
    ]
}


def test_parse_joins_and_aggregates_conservatively() -> None:
    models = {model.model_id: model for model in parse_catalog(ZDR, MODELS)}

    assert "cohere/rerank-4" not in models
    assert "unknown/model" not in models

    cheap = models["cheap/chat"]
    assert cheap.context_length == 32_000  # smallest of the two valid endpoints
    assert cheap.prompt_price == pytest.approx(0.05)  # per million, most expensive
    assert cheap.completion_price == pytest.approx(0.5)
    assert cheap.max_completion_tokens == 4096  # smallest cap
    assert cheap.uptime == pytest.approx(95.0)  # worst 30m figure
    assert cheap.strict_zdr is True


def test_mixed_endpoints_make_a_model_non_strict() -> None:
    models = {model.model_id: model for model in parse_catalog(ZDR, MODELS)}
    assert models["mixed/chat"].strict_zdr is False
    assert models["pricy/chat"].strict_zdr is False


def test_ineligible_endpoints_are_ignored() -> None:
    models = {model.model_id: model for model in parse_catalog(ZDR, MODELS)}

    assert "disabled/chat" not in models  # status = -5
    assert "noparams/chat" not in models  # missing max_tokens
    assert "broken/chat" not in models  # non-numeric context
    assert "nan/chat" not in models  # non-finite price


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
    assert await catalog.refresh() == 5  # cheap, big, mixed, pricy, flaky
    assert len(fetcher.calls) == 2

    cheap = await catalog.candidates(min_context=16_000, max_price_in_per_m=0.10, min_uptime=90)
    assert cheap == ["cheap/chat"]


async def test_context_floor_excludes_small_models(catalog) -> None:
    await catalog.refresh()
    big = await catalog.candidates(min_context=128_000, max_price_in_per_m=None, min_uptime=90)
    assert big == ["big/chat"]


async def test_strict_mode_excludes_non_strict_models(catalog) -> None:
    await catalog.refresh()
    strict = await catalog.candidates(
        min_context=16_000, max_price_in_per_m=None, min_uptime=90, strict_zdr=True
    )
    permissive = await catalog.candidates(
        min_context=16_000, max_price_in_per_m=None, min_uptime=90, strict_zdr=False
    )
    assert "mixed/chat" not in strict
    assert "pricy/chat" not in strict
    assert "mixed/chat" in permissive
    assert "pricy/chat" in permissive


async def test_uptime_floor_is_applied(catalog) -> None:
    await catalog.refresh()
    candidates = await catalog.candidates(
        min_context=16_000, max_price_in_per_m=None, min_uptime=99.5
    )
    assert candidates == []


async def test_low_30m_uptime_excludes_a_model_despite_a_healthy_daily_figure(catalog) -> None:
    await catalog.refresh()
    candidates = await catalog.candidates(
        min_context=16_000, max_price_in_per_m=None, min_uptime=90, strict_zdr=True
    )
    assert "flaky/chat" not in candidates


async def test_min_completion_tokens_filters_by_the_cap(catalog) -> None:
    await catalog.refresh()
    candidates = await catalog.candidates(
        min_context=16_000,
        max_price_in_per_m=None,
        min_uptime=90,
        min_completion_tokens=5_000,
    )
    assert candidates == ["big/chat"]

    impossible = await catalog.candidates(
        min_context=16_000,
        max_price_in_per_m=None,
        min_uptime=90,
        min_completion_tokens=100_000,
    )
    assert impossible == []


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
    assert await catalog.price_of("cheap/chat") == pytest.approx((0.05, 0.5))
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

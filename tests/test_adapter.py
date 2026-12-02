"""Provider adapter against a mocked HTTP transport. No network."""

from __future__ import annotations

import json
from typing import Any

import httpx
import openai
import pytest

from statisbot.services.llm import OpenRouterClient

PROVIDER_OPTIONS = {
    "provider": {
        "zdr": True,
        "data_collection": "deny",
        "sort": "price",
        "max_price": {"prompt": 0.10, "completion": 0.10},
    }
}


def build_adapter(
    handler: Any,
) -> tuple[OpenRouterClient, httpx.AsyncClient]:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = OpenRouterClient(
        api_key="test-key",
        base_url="https://openrouter.test",
        app_url="https://example.test",
        app_title="statisbot",
        timeout=5.0,
        http_client=http_client,
    )
    return adapter, http_client


async def call(adapter: OpenRouterClient):
    return await adapter.complete(
        model="openai/gpt-4o-mini",
        system="resume",
        user="hola",
        temperature=0.2,
        max_tokens=100,
        extra_body=PROVIDER_OPTIONS,
    )


async def test_success_parses_message_usage_and_cost() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": "gen-1",
                "object": "chat.completion",
                "created": 1,
                "model": "openai/gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "  hola mundo  "},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 3,
                    "total_tokens": 15,
                    "cost": 0.000042,
                },
            },
        )

    adapter, http_client = build_adapter(handler)
    try:
        completion = await call(adapter)
    finally:
        await adapter.aclose()
        await http_client.aclose()

    assert seen["method"] == "POST"
    assert seen["path"] == "/chat/completions"
    assert seen["body"]["model"] == "openai/gpt-4o-mini"
    assert seen["body"]["provider"] == PROVIDER_OPTIONS["provider"]

    assert completion.text == "hola mundo"
    assert completion.finish_reason == "stop"
    assert completion.prompt_tokens == 12
    assert completion.completion_tokens == 3
    assert completion.model == "openai/gpt-4o-mini"
    assert completion.cost == pytest.approx(0.000042)


async def test_missing_usage_reports_none_instead_of_zero() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "gen-2",
                "object": "chat.completion",
                "created": 1,
                "model": "openai/gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hola"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    adapter, http_client = build_adapter(handler)
    try:
        completion = await call(adapter)
    finally:
        await adapter.aclose()
        await http_client.aclose()

    assert completion.text == "hola"
    assert completion.prompt_tokens is None
    assert completion.completion_tokens is None
    assert completion.cost is None


async def test_http_error_is_not_swallowed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "provider exploded"}})

    adapter, http_client = build_adapter(handler)
    try:
        with pytest.raises(openai.APIStatusError) as raised:
            await call(adapter)
    finally:
        await adapter.aclose()
        await http_client.aclose()

    assert raised.value.status_code == 500

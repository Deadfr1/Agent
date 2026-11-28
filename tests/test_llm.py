import json

import httpx
import pytest

from app.llm import OpenRouterClient


def test_text_and_usage_response():
    async def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "Ответ"}}],
                "model": "test/model",
                "usage": {"prompt_tokens": 12, "completion_tokens": 4},
            },
        )

    transport = httpx.MockTransport(handler)
    client = OpenRouterClient(
        api_key="test-key",
        model="test/model",
        timeout=5,
        transport=transport,
    )
    result = __import__("asyncio").run(client.complete([{"role": "user", "content": "Привет"}], []))
    assert result.content == "Ответ"
    assert result.input_tokens == 12
    assert result.output_tokens == 4


def test_masks_pii_before_transport():
    captured = None

    async def handler(request):
        nonlocal captured
        captured = request.content
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "Ответ"}}],
                "model": "test/model",
                "usage": {},
            },
        )

    client = OpenRouterClient(
        api_key="test-key",
        model="test/model",
        timeout=5,
        transport=httpx.MockTransport(handler),
    )
    result = __import__("asyncio").run(
        client.complete(
            [{"role": "user", "content": "Мой email ivan@example.ru"}],
            [],
        )
    )
    assert result.content == "Ответ"
    assert b"ivan@example.ru" not in captured
    assert b"[EMAIL]" in captured


def test_client_limits_generated_tokens_per_completion():
    captured = None

    async def handler(request):
        nonlocal captured
        captured = request.content
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "Ответ"}}],
                "model": "test/model",
                "usage": {},
            },
        )

    client = OpenRouterClient(
        api_key="test-key",
        model="test/model",
        max_output_tokens=1234,
        transport=httpx.MockTransport(handler),
    )
    __import__("asyncio").run(
        client.complete([{"role": "user", "content": "Привет"}], [])
    )

    assert json.loads(captured)["max_tokens"] == 1234


def test_client_can_disable_tool_calls_for_final_synthesis():
    captured = None

    async def handler(request):
        nonlocal captured
        captured = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "Ответ"}}],
                "model": "test/model",
                "usage": {},
            },
        )

    client = OpenRouterClient(
        api_key="test-key",
        model="test/model",
        transport=httpx.MockTransport(handler),
    )
    tools = [{"type": "function", "function": {"name": "search_products"}}]
    __import__("asyncio").run(
        client.complete(
            [{"role": "user", "content": "Привет"}],
            tools,
            tool_choice="none",
        )
    )

    assert captured["tools"] == tools
    assert captured["tool_choice"] == "none"


def test_openrouter_client_accepts_an_optional_socks_proxy(monkeypatch):
    observed = {}

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {
                "choices": [{"message": {"role": "assistant", "content": "Ответ"}}],
                "model": "test/model",
                "usage": {},
            }

    class Client:
        def __init__(self, **kwargs):
            observed["proxy"] = kwargs["proxy"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_value, traceback):
            return None

        async def post(self, url, headers, json):
            return Response()

    monkeypatch.setattr("app.llm.httpx.AsyncClient", Client)
    proxy = "socks5://proxy-user:proxy-password@127.0.0.1:1080"
    client = OpenRouterClient(
        api_key="test-key",
        model="test/model",
        proxy=proxy,
    )

    result = __import__("asyncio").run(
        client.complete([{"role": "user", "content": "Привет"}], [])
    )

    assert result.content == "Ответ"
    assert observed["proxy"] == proxy

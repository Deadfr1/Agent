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

from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.pii import prepare_llm_texts, reject_unmasked_secrets


@dataclass
class CompletionResult:
    content: str | None
    tool_calls: list[dict[str, Any]]
    model: str
    input_tokens: int
    output_tokens: int


class OpenRouterClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        timeout: float = 30,
        transport: httpx.AsyncBaseTransport | None = None,
        max_output_tokens: int = 2048,
        proxy: str | None = None,
    ) -> None:
        if max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_output_tokens = max_output_tokens
        self.transport = transport
        self.proxy = proxy

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        tool_choice: Literal["none"] | None = None,
    ) -> CompletionResult:
        safe_messages = []
        for message in messages:
            item = dict(message)
            content = item.get("content")
            if isinstance(content, str):
                item["content"] = prepare_llm_texts([content])[0]
            safe_messages.append(item)

        outbound_text = [
            str(message.get("content", ""))
            for message in safe_messages
        ]
        reject_unmasked_secrets(outbound_text)

        payload = {
            "model": self.model,
            "messages": safe_messages,
            "max_tokens": self.max_output_tokens,
        }
        if tools:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice

        async with httpx.AsyncClient(
            timeout=self.timeout,
            proxy=self.proxy or None,
            transport=self.transport,
        ) as client:
            response = await client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        if response.status_code >= 400:
            raise RuntimeError(f"OpenRouter returned HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError("OpenRouter returned malformed JSON") from exc

        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("OpenRouter returned no completion")
        message = choices[0].get("message") or {}
        usage = data.get("usage") or {}
        return CompletionResult(
            content=message.get("content"),
            tool_calls=message.get("tool_calls") or [],
            model=data.get("model") or self.model,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )

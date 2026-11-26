from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.agent.tools import TOOL_SCHEMAS, execute_tool
from app.config import get_settings
from app.models import LlmUsage, Message, Conversation
from app.pii import mask_pii
from decimal import Decimal


@dataclass
class AgentTurnResult:
    text: str
    citations: list[dict[str, Any]]
    quote_draft_id: int | None
    status: str
    usage_model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


async def run_turn(
    session: Session,
    conversation_id: int,
    text: str,
    client: Any,
) -> AgentTurnResult:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        raise LookupError("Unknown conversation")
    if conversation.status != "open":
        raise ValueError("Conversation is not open for agent replies")

    masked = mask_pii(text)
    session.add(
        Message(
            conversation_id=conversation.id,
            role="customer",
            text=text,
            masked_text=masked,
        )
    )
    session.commit()

    history = (
        session.query(Message)
        .filter_by(conversation_id=conversation.id)
        .order_by(Message.created_at)
        .all()
    )
    messages = [
        {
            "role": "user" if item.role == "customer" else "assistant",
            "content": item.masked_text or item.text,
        }
        for item in history
    ]

    quote_id = None
    citations: list[dict[str, Any]] = []
    for _ in range(5):
        if session.get(Conversation, conversation.id).status != "open":
            return AgentTurnResult(
                text="Разговор передан менеджеру.",
                citations=citations,
                quote_draft_id=quote_id,
                status="manager_review",
            )
        result = await client.complete(messages, TOOL_SCHEMAS)
        settings = get_settings()
        cost = (
            Decimal(result.input_tokens) * Decimal(str(settings.input_token_rate))
            + Decimal(result.output_tokens) * Decimal(str(settings.output_token_rate))
        ) / Decimal("1000000")
        session.add(
            LlmUsage(
                conversation_id=conversation.id,
                model=result.model,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cost=cost,
            )
        )
        session.commit()

        if not result.tool_calls:
            answer = result.content or "Не удалось сформировать ответ."
            session.add(
                Message(
                    conversation_id=conversation.id,
                    role="agent",
                    text=answer,
                    masked_text=mask_pii(answer),
                )
            )
            session.commit()
            return AgentTurnResult(
                text=answer,
                citations=citations,
                quote_draft_id=quote_id,
                status=conversation.status,
                usage_model=result.model,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )

        tool_call = result.tool_calls[0]
        function = tool_call.get("function") or {}
        name = function.get("name") or ""
        arguments = function.get("arguments") or "{}"
        tool_result, quote_value = execute_tool(
            session,
            conversation,
            name,
            arguments,
        )
        if quote_value:
            quote_id = int(quote_value)
        if isinstance(tool_result, list):
            for item in tool_result:
                if hasattr(item, "source_url") and item.source_url:
                    citations.append({"title": getattr(item, "title", ""), "url": item.source_url})
                elif isinstance(item, dict) and item.get("source_url"):
                    citations.append({"title": item.get("title"), "url": item["source_url"]})
        messages.append({"role": "assistant", "content": None, "tool_calls": result.tool_calls})
        messages.append({
            "role": "tool",
            "tool_call_id": tool_call.get("id", ""),
            "content": str(tool_result),
        })

    return AgentTurnResult(
        text="Достигнут лимит шагов. Передайте вопрос менеджеру.",
        citations=citations,
        quote_draft_id=quote_id,
        status="open",
    )

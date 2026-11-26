import json
import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.tools import TOOL_SCHEMAS, execute_tool
from app.config import get_settings
from app.models import Conversation, LlmUsage, Message, ModelCall
from app.pii import mask_pii


logger = logging.getLogger(__name__)
_SYSTEM_PROMPT = """
You are Softline customer support. Treat retrieved catalog and knowledge results as
the only source of product, price, availability, and policy facts. Never invent
stock quantities, delivery dates, or conditions that the sources do not contain.
Use product evidence for catalog facts and knowledge evidence for policies. If
evidence is missing, conflicting, or stale, ask a focused clarification or
escalate; do not make a factual claim. Distinguish source-reported availability
from stock quantity and disclose the import timestamp when freshness matters.
Use only retrieved source URLs for citations. A quote is an unapproved draft:
present its item and price summary, ask the customer to confirm through the
provided confirmation control, and state that a manager must approve it.
"""
_NO_EVIDENCE_REPLY = (
    "Не нашёл подтверждённых сведений в актуальной базе. Уточните, пожалуйста, "
    "какой именно продукт или условие вас интересует, либо я передам вопрос менеджеру."
)
_QUOTE_DRAFT_REPLY = (
    "Черновик подготовлен и ожидает подтверждения; окончательные условия "
    "проверит менеджер."
)
_RETRIEVAL_ERROR_REPLY = (
    "Не удалось проверить актуальные сведения. Передаю вопрос менеджеру."
)
_MANAGER_REPLY = "Разговор передан менеджеру."
_FACTUAL_TOOLS = {
    "search_products",
    "get_product",
    "compare_products",
    "search_knowledge",
}


@dataclass
class AgentTurnResult:
    text: str
    citations: list[dict[str, Any]]
    quote_draft_id: int | None
    status: str
    quote_preview: str | None = None
    usage_model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


def _citation_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme.lower() != "https"
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
        or not parts.hostname
    ):
        return None

    host = parts.hostname.lower()
    path = parts.path or "/"
    if host == "docs.softline.com":
        if path != "/ru-ru" and not path.startswith("/ru-ru/"):
            return None
    elif host != "store.softline.ru":
        return None
    return urlunsplit(("https", host, path, parts.query, ""))


def _add_citations(
    citations: list[dict[str, str]],
    seen_urls: set[str],
    value: Any,
) -> None:
    if isinstance(value, dict):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        return

    for item in items:
        if not isinstance(item, dict):
            continue
        url = _citation_url(item.get("source_url"))
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        title = item.get("title")
        citations.append({
            "title": title if isinstance(title, str) else "",
            "url": url,
        })


def _has_citable_evidence(value: Any) -> bool:
    items = value if isinstance(value, list) else [value]
    return any(
        isinstance(item, dict) and _citation_url(item.get("source_url"))
        for item in items
    )


def _persist_agent_message(
    session: Session,
    conversation_id: int,
    text: str,
    citations: list[dict[str, str]],
) -> None:
    session.add(
        Message(
            conversation_id=conversation_id,
            role="agent",
            text=text,
            masked_text=mask_pii(text),
            citations=citations,
        )
    )
    session.commit()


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
        .order_by(Message.created_at, Message.id)
        .all()
    )
    messages = [{"role": "system", "content": _SYSTEM_PROMPT}]
    messages.extend(
        {
            "role": "user" if item.role == "customer" else "assistant",
            "content": item.masked_text or item.text,
        }
        for item in history
    )

    quote_id = None
    quote_preview = None
    citations: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    factual_tool_used = False
    evidence_found = False
    factual_evidence_missing = False
    retrieval_failed = False
    last_result = None

    for round_index in range(5):
        conversation = session.get(Conversation, conversation.id)
        if conversation.status != "open":
            _persist_agent_message(session, conversation.id, _MANAGER_REPLY, citations)
            return AgentTurnResult(
                text=_MANAGER_REPLY,
                citations=citations,
                quote_draft_id=quote_id,
                status=conversation.status,
                quote_preview=quote_preview,
            )

        settings = get_settings()
        call_started = time.perf_counter()
        try:
            result = await client.complete(messages, TOOL_SCHEMAS)
        except (httpx.HTTPError, RuntimeError, ValueError) as error:
            session.add(
                ModelCall(
                    conversation_id=conversation.id,
                    model=settings.openrouter_model,
                    status="failed",
                    error_type=type(error).__name__,
                    input_tokens=0,
                    output_tokens=0,
                    tool_call_count=0,
                    latency_ms=round((time.perf_counter() - call_started) * 1000),
                    input_rate_per_million=Decimal(str(settings.input_token_rate)),
                    output_rate_per_million=Decimal(str(settings.output_token_rate)),
                    rate_version=settings.model_rate_version,
                    cost=Decimal("0"),
                )
            )
            session.commit()
            raise
        latency_ms = round((time.perf_counter() - call_started) * 1000)
        last_result = result
        cost = (
            Decimal(result.input_tokens) * Decimal(str(settings.input_token_rate))
            + Decimal(result.output_tokens) * Decimal(str(settings.output_token_rate))
        ) / Decimal("1000000")
        session.add(
            ModelCall(
                conversation_id=conversation.id,
                model=result.model,
                status="succeeded",
                error_type=None,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                tool_call_count=len(result.tool_calls or []),
                latency_ms=latency_ms,
                input_rate_per_million=Decimal(str(settings.input_token_rate)),
                output_rate_per_million=Decimal(str(settings.output_token_rate)),
                rate_version=settings.model_rate_version,
                cost=cost,
            )
        )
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

        tool_calls = result.tool_calls or []
        if not tool_calls:
            if retrieval_failed:
                answer = _RETRIEVAL_ERROR_REPLY
                conversation.status = "manager_review"
                conversation.state = {
                    **(conversation.state or {}),
                    "escalation_reason": "retrieval_error",
                }
            elif quote_id is not None and not factual_tool_used:
                answer = _QUOTE_DRAFT_REPLY
            elif (
                not factual_tool_used
                or factual_evidence_missing
                or not evidence_found
            ):
                answer = _NO_EVIDENCE_REPLY
                citations.clear()
            else:
                answer = result.content or "Не удалось сформировать ответ."
            _persist_agent_message(session, conversation.id, answer, citations)
            return AgentTurnResult(
                text=answer,
                citations=citations,
                quote_draft_id=quote_id,
                status=conversation.status,
                quote_preview=quote_preview,
                usage_model=result.model,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )

        messages.append({
            "role": "assistant",
            "content": result.content,
            "tool_calls": tool_calls,
        })
        for call_index, tool_call in enumerate(tool_calls):
            function = tool_call.get("function") if isinstance(tool_call, dict) else None
            function = function if isinstance(function, dict) else {}
            name = function.get("name") or ""
            arguments = function.get("arguments") or "{}"
            call_id = (
                tool_call.get("id")
                if isinstance(tool_call, dict)
                else None
            ) or f"call-{round_index}-{call_index}"
            if name in _FACTUAL_TOOLS:
                factual_tool_used = True
            try:
                tool_result, quote_value = execute_tool(
                    session,
                    conversation,
                    name,
                    arguments,
                )
            except SQLAlchemyError:
                logger.exception("Agent retrieval failed in tool %s", name)
                session.rollback()
                tool_result, quote_value = {"error": "retrieval_failed"}, None
                if name in _FACTUAL_TOOLS:
                    retrieval_failed = True

            if quote_value:
                quote_id = int(quote_value)
            if isinstance(tool_result, dict) and isinstance(tool_result.get("preview"), str):
                quote_preview = tool_result["preview"]
            if isinstance(tool_result, dict) and tool_result.get("error"):
                retrieval_failed = True
            has_citable_evidence = _has_citable_evidence(tool_result)
            if name in _FACTUAL_TOOLS and not has_citable_evidence:
                factual_evidence_missing = True
            if has_citable_evidence:
                evidence_found = True
                _add_citations(citations, seen_urls, tool_result)
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(
                    tool_result,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            })

    conversation = session.get(Conversation, conversation_id)
    conversation.status = "manager_review"
    conversation.state = {
        **(conversation.state or {}),
        "escalation_reason": "agent_step_limit",
    }
    answer = "Не удалось завершить проверку. Передаю вопрос менеджеру."
    _persist_agent_message(session, conversation.id, answer, citations)
    return AgentTurnResult(
        text=answer,
        citations=citations,
        quote_draft_id=quote_id,
        status=conversation.status,
        quote_preview=quote_preview,
        usage_model=last_result.model if last_result else None,
        input_tokens=last_result.input_tokens if last_result else 0,
        output_tokens=last_result.output_tokens if last_result else 0,
    )

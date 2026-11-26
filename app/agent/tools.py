import json
import logging
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import Conversation, Message
from app.quotes import create_quote_draft, quote_preview_text
from app.search import compare_products, get_product, search_knowledge, search_products


logger = logging.getLogger(__name__)


class SearchProductsArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    filters: dict[str, Any] = Field(default_factory=dict)
    limit: int = Field(default=5, ge=1, le=5)


class ProductArgs(BaseModel):
    product_id: int = Field(gt=0)


class CompareArgs(BaseModel):
    product_ids: list[int] = Field(min_length=1, max_length=5)


class KnowledgeArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=5)


class QuoteItemArgs(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=1)


class QuoteArgs(BaseModel):
    items: list[QuoteItemArgs] = Field(min_length=1, max_length=5)
    buyer_fields: dict[str, Any] = Field(default_factory=dict)


class EscalateArgs(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "search_products",
            "description": "Search the persisted catalog.",
            "parameters": SearchProductsArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_product",
            "description": "Get persisted product fields.",
            "parameters": ProductArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_products",
            "description": "Compare persisted product fields.",
            "parameters": CompareArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Search persisted knowledge.",
            "parameters": KnowledgeArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_quote_draft",
            "description": "Create an unapproved quote draft.",
            "parameters": QuoteArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "escalate",
            "description": "Transfer the conversation to a manager.",
            "parameters": EscalateArgs.model_json_schema(),
        },
    },
]


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _evidence_or_empty(results: list[Any]) -> list[dict[str, Any]] | dict[str, Any]:
    if not results:
        return {"status": "no_evidence", "results": []}
    return _jsonable(results)


def execute_tool(
    session: Session,
    conversation: Conversation,
    name: str,
    arguments: str,
) -> tuple[Any, str | None]:
    if not isinstance(arguments, str):
        return {"error": "invalid_arguments"}, None
    try:
        raw = json.loads(arguments)
    except json.JSONDecodeError:
        return {"error": "invalid_arguments"}, None

    try:
        if name == "search_products":
            args = SearchProductsArgs.model_validate(raw)
            results = search_products(session, args.query, args.filters, args.limit)
            return _evidence_or_empty(results), None
        if name == "get_product":
            args = ProductArgs.model_validate(raw)
            return _jsonable(get_product(session, args.product_id)), None
        if name == "compare_products":
            args = CompareArgs.model_validate(raw)
            return _jsonable(compare_products(session, args.product_ids)), None
        if name == "search_knowledge":
            args = KnowledgeArgs.model_validate(raw)
            results = search_knowledge(session, args.query, args.limit)
            return _evidence_or_empty(results), None
        if name == "create_quote_draft":
            args = QuoteArgs.model_validate(raw)
            pairs = [(item.product_id, item.quantity) for item in args.items]
            quote = create_quote_draft(
                session,
                conversation.id,
                pairs,
                args.buyer_fields,
            )
            preview = quote_preview_text(quote)
            preview_message = Message(
                conversation_id=conversation.id,
                role="agent",
                text=preview,
                masked_text=preview,
            )
            session.add(preview_message)
            session.flush()
            conversation.state = {
                **(conversation.state or {}),
                "pending_quote_id": quote.id,
                "quote_preview_message_id": preview_message.id,
            }
            session.commit()
            return {
                "quote_draft_id": quote.id,
                "status": "pending_customer_confirmation",
                "preview": preview,
            }, str(quote.id)
        if name == "escalate":
            args = EscalateArgs.model_validate(raw)
            conversation.status = "manager_review"
            conversation.state = {
                **(conversation.state or {}),
                "escalation_reason": args.reason,
            }
            session.commit()
            return {"status": "manager_review"}, None
    except LookupError as exc:
        logger.info("Agent tool %s rejected: %s", name, exc)
        return {"error": "not_found"}, None
    except ValueError as exc:
        logger.info("Agent tool %s rejected: %s", name, exc)
        code = "product_unavailable" if str(exc) == "Product is unavailable" else "tool_rejected"
        return {"error": code}, None
    except KeyError:
        logger.info("Agent tool %s rejected malformed arguments", name)
        return {"error": "invalid_arguments"}, None
    return {"error": "unknown_tool"}, None

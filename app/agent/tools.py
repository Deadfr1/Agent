import json
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import Conversation
from app.quotes import create_quote_draft
from app.search import compare_products, get_product, search_knowledge, search_products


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


class QuoteArgs(BaseModel):
    items: list[dict[str, int]]
    buyer_fields: dict[str, Any] = Field(default_factory=dict)
    confirmed: bool = False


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


def execute_tool(
    session: Session,
    conversation: Conversation,
    name: str,
    arguments: str,
) -> tuple[Any, str | None]:
    try:
        raw = json.loads(arguments)
    except json.JSONDecodeError:
        return {"error": "invalid arguments"}, None

    try:
        if name == "search_products":
            args = SearchProductsArgs.model_validate(raw)
            return search_products(session, args.query, args.filters, args.limit), None
        if name == "get_product":
            args = ProductArgs.model_validate(raw)
            return get_product(session, args.product_id), None
        if name == "compare_products":
            args = CompareArgs.model_validate(raw)
            return compare_products(session, args.product_ids), None
        if name == "search_knowledge":
            args = KnowledgeArgs.model_validate(raw)
            return search_knowledge(session, args.query, args.limit), None
        if name == "create_quote_draft":
            args = QuoteArgs.model_validate(raw)
            if not args.confirmed:
                return {"error": "customer confirmation is required"}, None
            pairs = [(int(item["product_id"]), int(item["quantity"])) for item in args.items]
            quote = create_quote_draft(
                session,
                conversation.id,
                pairs,
                args.buyer_fields,
                confirmed=True,
            )
            return {"quote_draft_id": quote.id}, str(quote.id)
        if name == "escalate":
            args = EscalateArgs.model_validate(raw)
            conversation.status = "manager_review"
            conversation.state = {
                **(conversation.state or {}),
                "escalation_reason": args.reason,
            }
            session.commit()
            return {"status": "manager_review"}, None
    except (LookupError, ValueError, KeyError):
        return {"error": "tool rejected"}, None
    return {"error": "unknown tool"}, None

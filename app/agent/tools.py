import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.evidence import (
    ProductCardEvidence,
    ProductDetailsResult,
    ProductPageDetails,
    ProductPageFact,
    RelatedProductEvidence,
)
from app.ingest.product_details import (
    canonical_store_product_url,
    refresh_product_details,
)
from app.models import Conversation, Message, Product
from app.quotes import create_quote_draft, quote_preview_text
from app.search import (
    compare_products,
    get_product,
    is_active_product,
    search_knowledge,
    search_products,
)


logger = logging.getLogger(__name__)
_COMPATIBLE_RELATIONSHIP_PATTERN = re.compile(
    r"совместим|взаимозамен|compatible|replacement|замен|аналог",
    re.IGNORECASE,
)
_ACCESSORY_RELATIONSHIP_PATTERN = re.compile(
    r"аксессуар|accessor",
    re.IGNORECASE,
)
_WORD_PATTERN = re.compile(r"[^\W_]+", re.UNICODE)


class SearchProductsArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    filters: dict[str, Any] = Field(default_factory=dict)
    limit: int = Field(default=5, ge=1, le=5)


class StoreSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=3, ge=1, le=3)


class ProductArgs(BaseModel):
    product_id: int = Field(gt=0)


class RecommendProductsArgs(ProductArgs):
    buyer_type: Literal[
        "individual", "individual_entrepreneur", "legal_entity"
    ] | None = None
    device_model: str | None = Field(default=None, min_length=1, max_length=200)
    limit: int = Field(default=3, ge=1, le=3)


class CompareArgs(BaseModel):
    product_ids: list[int] = Field(min_length=1, max_length=5)


class KnowledgeArgs(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    product_domain: Literal["store_delivery", "softline_docs"] | None = None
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
            "name": "search_store_products",
            "description": (
                "Search official Store Softline product pages when the local "
                "catalog lacks the product or the requested product detail."
            ),
            "parameters": StoreSearchArgs.model_json_schema(),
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
            "name": "get_product_details",
            "description": (
                "Check the official Store product page for explicit buyer "
                "restrictions, benefits, and related products."
            ),
            "parameters": ProductArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recommend_products",
            "description": (
                "Find up to three verified alternatives for the customer's "
                "buyer type and device. A product is returned only after its "
                "official page confirms compatibility and current stock."
            ),
            "parameters": RecommendProductsArgs.model_json_schema(),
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
            "description": (
                "Search persisted knowledge using a concise phrase. Set "
                "product_domain to store_delivery for Store ordering, payment, "
                "delivery, or returns; use softline_docs for documentation topics."
            ),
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
        result = value.model_dump(mode="json")
        if isinstance(result.get("attributes"), dict):
            result["attributes"].pop("page_details", None)
        return result
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _recommend_products(
    session: Session,
    product_id: int,
    limit: int,
) -> list[ProductCardEvidence]:
    product = session.get(Product, product_id)
    if product is None or not is_active_product(product):
        raise LookupError("Unknown product")

    attributes = product.attributes if isinstance(product.attributes, dict) else {}
    cached = attributes.get("page_details")
    if not isinstance(cached, dict):
        return []
    try:
        details = ProductPageDetails.model_validate(cached)
    except ValidationError:
        logger.warning("Ignoring invalid product detail cache for product %s", product_id)
        return []
    try:
        product_url = canonical_store_product_url(product.source_url or "")
    except ValueError:
        return []

    checked_at = (
        details.checked_at.replace(tzinfo=timezone.utc)
        if details.checked_at.tzinfo is None
        else details.checked_at.astimezone(timezone.utc)
    )
    age = datetime.now(timezone.utc) - checked_at
    if (
        details.source_url != product_url
        or age < timedelta(0)
        or age > timedelta(hours=24)
    ):
        return []

    cards: list[ProductCardEvidence] = []
    seen_product_ids: set[int] = set()
    for related in details.related_products:
        if len(cards) >= limit or related.source_url != details.source_url:
            continue
        try:
            related_url = canonical_store_product_url(related.url)
        except ValueError:
            continue
        if related_url == details.source_url:
            continue
        candidate = next(
            (
                item
                for item in session.query(Product)
                .filter_by(source_url=related_url)
                .order_by(Product.id)
                .all()
                if is_active_product(item)
            ),
            None,
        )
        if candidate is None or candidate.id in seen_product_ids:
            continue
        candidate_attributes = (
            candidate.attributes if isinstance(candidate.attributes, dict) else {}
        )
        available = candidate_attributes.get("available")
        cards.append(
            ProductCardEvidence(
                product_id=candidate.id,
                title=candidate.title,
                source_url=related_url,
                sku=candidate.sku,
                price=candidate.price,
                currency=candidate.currency,
                available=available if isinstance(available, bool) else None,
                reason=related.relationship,
                evidence_source_url=related.source_url,
                evidence_text=related.evidence_text,
            )
        )
        seen_product_ids.add(candidate.id)
    return cards


def _is_fresh_page_details(
    details: ProductPageDetails,
    product_url: str,
    now: datetime,
) -> bool:
    if details.source_url != product_url:
        return False
    checked_at = (
        details.checked_at.replace(tzinfo=timezone.utc)
        if details.checked_at.tzinfo is None
        else details.checked_at.astimezone(timezone.utc)
    )
    age = now - checked_at
    return timedelta(0) <= age <= timedelta(hours=24)


def _has_exact_model_match(text: str, device_model: str) -> bool:
    expected_tokens = _WORD_PATTERN.findall(device_model.casefold())
    available_tokens = {
        token.casefold()
        for token in _WORD_PATTERN.findall(text)
    }
    return bool(expected_tokens) and all(
        token in available_tokens for token in expected_tokens
    )


def _is_compatible_relationship(relationship: str) -> bool:
    return (
        bool(_COMPATIBLE_RELATIONSHIP_PATTERN.search(relationship))
        and not _ACCESSORY_RELATIONSHIP_PATTERN.search(relationship)
    )


def _source_terms_match(
    text: str,
    source: Product,
) -> bool:
    normalized_text = text.casefold()
    identifiers = [source.sku, source.source_key]
    return any(
        identifier
        and identifier.casefold() in normalized_text
        for identifier in identifiers
    )


async def execute_recommend_products_tool(
    session: Session,
    product_id: int,
    *,
    buyer_type: Literal[
        "individual", "individual_entrepreneur", "legal_entity"
    ] | None,
    device_model: str | None = None,
    limit: int = 3,
) -> list[ProductCardEvidence]:
    source = session.get(Product, product_id)
    if source is None or not is_active_product(source):
        raise LookupError("Unknown product")
    if limit < 1:
        return []
    if not device_model or not device_model.strip():
        return []

    try:
        source_url = canonical_store_product_url(source.source_url or "")
    except ValueError:
        return []
    source_attributes = (
        source.attributes if isinstance(source.attributes, dict) else {}
    )
    cached_source = source_attributes.get("page_details")
    if not isinstance(cached_source, dict):
        return []
    try:
        source_details = ProductPageDetails.model_validate(cached_source)
    except ValidationError:
        logger.warning(
            "Ignoring invalid product detail cache for recommendation source %s",
            product_id,
        )
        return []

    now = datetime.now(timezone.utc)
    if not _is_fresh_page_details(source_details, source_url, now):
        return []

    explicit_relations: dict[str, RelatedProductEvidence] = {}
    candidate_ids: list[int] = []
    seen_candidate_ids: set[int] = set()

    def add_candidate(
        candidate: Product,
        relation: RelatedProductEvidence | None = None,
    ) -> None:
        if (
            len(candidate_ids) >= 5
            or candidate.id is None
            or candidate.id == source.id
            or candidate.id in seen_candidate_ids
            or not is_active_product(candidate)
        ):
            return
        try:
            candidate_url = canonical_store_product_url(candidate.source_url or "")
        except ValueError:
            return
        if relation is not None:
            explicit_relations[candidate_url] = relation
        seen_candidate_ids.add(candidate.id)
        candidate_ids.append(candidate.id)

    for related in source_details.related_products:
        if len(candidate_ids) >= 5:
            break
        if (
            related.source_url != source_url
            or not _is_compatible_relationship(related.relationship)
        ):
            continue
        try:
            related_url = canonical_store_product_url(related.url)
        except ValueError:
            continue
        for candidate in (
            session.query(Product)
            .filter_by(source_url=related_url)
            .order_by(Product.id)
            .all()
        ):
            if is_active_product(candidate):
                add_candidate(candidate, related)
                break

    search_queries = []
    if device_model and device_model.strip():
        search_queries.append(device_model.strip())
    source_search_term = source.sku or source.source_key or source.title
    if source_search_term:
        search_queries.append(source_search_term)
    for query in dict.fromkeys(search_queries):
        if len(candidate_ids) >= 5:
            break
        try:
            search_results = search_products(session, query, limit=5)
        except SQLAlchemyError:
            logger.warning("Catalog search unavailable during alternative lookup")
            session.rollback()
            search_results = []
        for product_evidence in search_results:
            candidate = session.get(Product, product_evidence.id)
            if candidate is not None:
                add_candidate(candidate)
            if len(candidate_ids) >= 5:
                break

    cards: list[ProductCardEvidence] = []
    for candidate_id in candidate_ids[:5]:
        candidate = session.get(Product, candidate_id)
        if candidate is None:
            continue
        try:
            candidate_url = canonical_store_product_url(
                candidate.source_url or ""
            )
        except ValueError:
            continue
        result = await refresh_product_details(
            session,
            candidate.id,
            force_refresh=True,
        )
        details = result.details
        checked_at_now = datetime.now(timezone.utc)
        if (
            result.status != "fresh"
            or details is None
            or not _is_fresh_page_details(details, candidate_url, checked_at_now)
        ):
            continue
        stock = details.stock_evidence
        if (
            stock is None
            or stock.status != "in_stock"
            or stock.source_url != candidate_url
        ):
            continue
        stock_checked_at = (
            stock.checked_at.replace(tzinfo=timezone.utc)
            if stock.checked_at.tzinfo is None
            else stock.checked_at.astimezone(timezone.utc)
        )
        if not timedelta(0) <= checked_at_now - stock_checked_at <= timedelta(hours=24):
            continue
        eligibility = details.buyer_eligibility
        if (
            buyer_type is not None
            and eligibility is not None
            and buyer_type not in eligibility.allowed_buyer_types
        ):
            continue

        compatibility = [
            fact
            for fact in details.compatibility
            if fact.source_url == candidate_url
        ]
        if not compatibility:
            continue
        if device_model and device_model.strip():
            compatibility = [
                fact
                for fact in compatibility
                if _has_exact_model_match(fact.text, device_model.strip())
            ]
            if not compatibility:
                continue
        relation = explicit_relations.get(candidate_url)
        if relation is None and not any(
            _source_terms_match(fact.text, source)
            for fact in compatibility
        ):
            continue

        candidate_attributes = (
            candidate.attributes if isinstance(candidate.attributes, dict) else {}
        )
        available = candidate_attributes.get("available")
        cards.append(
            ProductCardEvidence(
                product_id=candidate.id,
                title=candidate.title,
                source_url=candidate_url,
                sku=candidate.sku,
                price=candidate.price,
                currency=candidate.currency,
                available=available if isinstance(available, bool) else None,
                reason=(
                    relation.relationship
                    if relation is not None
                    else compatibility[0].text
                ),
                evidence_source_url=(
                    relation.source_url
                    if relation is not None
                    else compatibility[0].source_url
                ),
                evidence_text=(
                    relation.evidence_text
                    if relation is not None
                    else compatibility[0].text
                ),
                stock_evidence=stock,
                compatibility=compatibility,
            )
        )
        if len(cards) >= min(limit, 3):
            break
    return cards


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
        if name == "recommend_products":
            args = RecommendProductsArgs.model_validate(raw)
            return [], None
        if name == "compare_products":
            args = CompareArgs.model_validate(raw)
            return _jsonable(compare_products(session, args.product_ids)), None
        if name == "search_knowledge":
            args = KnowledgeArgs.model_validate(raw)
            results = search_knowledge(
                session, args.query, args.limit, args.product_domain
            )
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

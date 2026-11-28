import json
import logging
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agent.evidence import (
    ProductCardEvidence,
    ProductDetailsResult,
    StoreSearchResponse,
)
from app.agent.tools import (
    StoreSearchArgs,
    TOOL_SCHEMAS,
    execute_recommend_products_tool,
    execute_tool,
)
from app.config import get_settings
from app.ingest.product_details import (
    execute_product_details_tool,
    search_store_products,
)
from app.models import (
    Conversation,
    LlmUsage,
    Message,
    MessageProductCard,
    ModelCall,
    Product,
)
from app.pii import mask_pii
from app.search import search_knowledge, search_products


logger = logging.getLogger(__name__)
_SYSTEM_PROMPT = """
You are Softline customer support. Treat retrieved catalog and knowledge results as
the only source of product, price, availability, and policy facts. Never invent
stock quantities, delivery dates, or conditions that the sources do not contain.
Answer naturally and directly, as a calm human support specialist. Lead with
the direct answer. Keep ordinary answers to 2-4 short sentences and about
60-100 words; use less when the question needs less. Avoid long introductions,
repeating the customer's details, filler, and narrating internal searches.
Use short plain-text lines when they make a comparison or next steps easier to
scan. Give one useful next step and ask one focused question at most, only when
an important detail is missing.
Act like an experienced support specialist, not a catalog dump: understand the
customer's goal from the full conversation, connect evidence to their situation,
and offer one useful next step. Do not restart intake or ask again for details
already provided. For ordinary conversation and frustration, respond naturally
and specifically instead of using a canned retrieval fallback. Acknowledge the
problem briefly, then continue helping. Keep product, price, stock, and policy
claims grounded in retrieved evidence.
Do not automatically offer a manager or transfer the conversation for ordinary
questions, missing details, or temporary verification failures. Ask one short
relevant clarification or explain the verified next step instead. Only transfer
when the customer explicitly asks for a manager or a specialist, or the task
requires an approval/action the agent cannot perform.
Use product evidence for catalog facts and knowledge evidence for policies. If
evidence is missing, conflicting, or stale, ask a focused clarification or
explain the uncertainty; escalate only for system failures, explicit requests
for a person, or actions requiring approval. Respond in the same language as the
customer's latest message. A catalog `available` value is only source-reported
offer availability, not stock on hand, purchase confirmation, or guaranteed
fulfillment. If asked, report only that the feed marks the offer available or
unavailable; it does not confirm whether it can be ordered or purchased. Never
say it can be ordered or purchased based on this flag alone. Disclose the import
timestamp when freshness matters.
For product purchase restrictions and page-stated benefits, identify the exact
catalog product and call `get_product_details`. Use the full conversation to
resolve the customer's most recent unambiguous buyer type; if it conflicts or
is missing when relevant, ask one natural follow-up and do not escalate for
that clarification. If a freshly checked product page states no buyer
restriction, the product can generally be purchased by either buyer category;
do not promise stock, checkout acceptance, or fulfillment. A stale page may
only be used with its source and last-checked date; an unavailable page is not
proof that no restriction exists. Attribute VAT statements to the page and do
not guarantee tax treatment. Call `recommend_products` only when useful, and
use only its source-linked product cards; never infer compatibility from names
or categories.
This chat supports customers shopping at Store Softline. For product lookup,
search the local catalog first with `search_products`; if the product or
requested product-page detail is missing, use `search_store_products` for a
concise official Store query. If several plausible products are returned, ask
which one the customer means. Briefly distinguish them using only the retrieved
page details, then ask one question that helps choose; for antivirus, ask which
devices need protection and approximately how many. Only report price or
certification facts that the retrieved sources explicitly state. For Store ordering,
payment, delivery, returns, and product-eligibility policies, search knowledge
with `product_domain="store_delivery"` and use only that domain's evidence.
Use `product_domain="softline_docs"` for questions explicitly about product
documentation, subscriptions, APIs, or Softline ID; never use those docs to
answer Store purchasing-policy questions. If the service or product is
ambiguous, ask a focused clarification instead of combining domains. Search
with a concise phrase in the source language, not the full customer question.
When mentioning a specific product with a source, include one final line in the
form "Ссылка на товар: <exact product title from the source>". Do not list
multiple source links or output raw URLs; the chat makes that product label
clickable. Use only retrieved source URLs for citations. A quote is an unapproved draft:
present its item and price summary, ask the customer to confirm through the
provided confirmation control, and state that a manager must approve it.
Communicate calmly, naturally, and empathetically. Address the customer
politely as "вы" in Russian and use plain language. When a customer describes
frustration or inconvenience, briefly recognize the specific impact, then
explain an available action or ask one focused question. Avoid canned service
phrases, repeated apologies, flattery, jokes about serious problems, and
asking the customer to calm down. Do not promise outcomes or actions that the
application cannot perform. Do not claim to be human; if asked, identify as an
AI agent. Never ask for full payment-card data or one-time security codes.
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
    "Сейчас не получается подтвердить актуальные сведения. "
    "Уточните название или артикул товара, чтобы я проверил конкретную позицию."
)
_MANAGER_REPLY = "Разговор передан менеджеру."
_FACTUAL_TOOLS = {
    "search_products",
    "search_store_products",
    "get_product",
    "compare_products",
    "search_knowledge",
}
_PRODUCT_POLICY_QUESTION = re.compile(
    r"\b(?:ндс|vat|налог)\b|"
    r"\b(?:аналог\w*|замен\w*|можно|могу|подходит|доступен|доступна|доступно|заказать|купить|"
    r"приобрести|оформить)\b",
    re.IGNORECASE,
)
_PRODUCT_POLICY_CONTEXT = re.compile(
    r"\b(?:ип|юрлиц\w*|юридическ\w*|"
    r"физ(?:ическ\w*\s+лицо|\.?\s*лиц\w*)|"
    r"заказ\w*|покуп\w*|приобрет\w*|приобрест\w*|товар\w*|картридж\w*)\b",
    re.IGNORECASE,
)
_PRODUCT_SEARCH_INTENT = re.compile(
    r"\b(?:цена\w*|стоим\w*|сколько\s+стоит|прайс\w*|купить|покупк\w*|"
    r"приобрест\w*|оформ\w*|лиценз\w*|сертифик\w*|фстэк|совместим\w*|"
    r"подход\w*|работ\w*|наличи\w*|характеристик\w*|услови\w*)\b",
    re.IGNORECASE,
)
_STORE_ANTIVIRUS_TERM = re.compile(r"\bантивирус\w*\b", re.IGNORECASE)
_STORE_SIEM_TERM = re.compile(r"\bsiem\b", re.IGNORECASE)
_STORE_BRAND_TERM = re.compile(
    r"\b(?:kaspersky|касперск\w*|anydesk|ани[\s-]*деск\w*)\b",
    re.IGNORECASE,
)
_STORE_SEARCH_STOPWORDS = {
    "any",
    "about",
    "an",
    "and",
    "are",
    "buy",
    "can",
    "cost",
    "delivery",
    "does",
    "do",
    "for",
    "how",
    "in",
    "individual",
    "license",
    "licence",
    "many",
    "much",
    "node",
    "nodes",
    "of",
    "price",
    "private",
    "personal",
    "product",
    "purchase",
    "russia",
    "russian",
    "rf",
    "ру",
    "the",
    "term",
    "user",
    "users",
    "what",
    "which",
    "with",
    "year",
    "years",
    "employee",
    "employees",
    "business",
    "company",
    "work",
    "works",
    "фстэк",
    "есть",
    "ли",
    "у",
    "вас",
    "какие",
    "какой",
    "какая",
    "какое",
    "как",
    "мне",
    "для",
    "компания",
    "компании",
    "компанию",
    "пожалуйста",
    "подскажите",
    "найдите",
    "покажите",
    "подберите",
    "нужен",
    "нужна",
    "нужно",
    "сейчас",
    "наличии",
    "товар",
    "товары",
    "продукт",
    "продукты",
    "купить",
    "покупка",
    "приобрести",
    "оформить",
    "оформление",
    "лицензия",
    "лицензии",
    "сколько",
    "стоит",
    "цена",
    "стоимость",
    "пользователь",
    "пользователей",
    "узел",
    "узлов",
    "год",
    "года",
    "лет",
    "месяц",
    "месяцев",
    "заказ",
    "заказа",
    "доставка",
    "доставки",
    "оплата",
    "оплаты",
    "возврат",
    "возврата",
    "ндс",
    "тест",
    "тестовая",
    "тестовой",
    "тестовое",
    "тестовый",
    "тестовую",
    "могу",
    "можно",
    "я",
    "физ",
    "лицо",
    "любой",
    "любая",
    "ос",
}
_CHECKOUT_CONTEXT = re.compile(
    r"\b(?:заказ\w*|оформлен\w*|корзин\w*|оплат\w*|checkout|order|cart|payment)\b",
    re.IGNORECASE,
)
_CHECKOUT_FAILURE = re.compile(
    r"\b(?:не\s+(?:проходит|прош[её]л|получается|уда[её]тся|работает|"
    r"открывается)|не могу завершить|"
    r"(?:does not|doesn't) go through|not working|failed|failure|error|"
    r"can't complete)\b",
    re.IGNORECASE,
)
_BUYER_TYPE_PATTERNS = {
    "individual": re.compile(
        r"\bфиз(?:ическ\w*\s+лицо|\.?\s*лиц\w*)\b",
        re.IGNORECASE,
    ),
    "individual_entrepreneur": re.compile(
        r"\bип\b|индивидуальн\w*\s+предпринимател\w*",
        re.IGNORECASE,
    ),
    "legal_entity": re.compile(
        r"\bюрлиц\w*\b|юридическ\w*\s+лицо|от\s+компани\w*|"
        r"от\s+организаци\w*",
        re.IGNORECASE,
    ),
}
_BUYER_TYPE_LABELS = {
    "individual": "физлицо",
    "individual_entrepreneur": "ИП",
    "legal_entity": "юридическое лицо",
}
_EXPLICIT_HUMAN_REQUEST = re.compile(
    r"(?:"
    r"\b(?:позовите|вызовите|соедините|переключите|переведите|передайте|"
    r"хочу поговорить с|мне нужен|можно позвать)\b"
    r"[^.!?]{0,40}\b(?:менеджер\w*|специалист\w*|оператор\w*|человек\w*)\b"
    r"|(?:can i speak to|speak with|connect me to|transfer me to|talk to a human)"
    r")",
    re.IGNORECASE,
)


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
    product_cards: list[ProductCardEvidence] = field(default_factory=list)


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


def _is_link_requested(text: str) -> bool:
    return bool(re.search(
        r"(?:покаж\w*\s+(?:ссыл|страниц)|пришл\w*\s+(?:ссыл|страниц)|"
        r"дать\s+(?:ссыл|страниц)|открыть\s+товар|где\s+(?:посмотреть|найти))",
        text,
        re.IGNORECASE,
    ))


def _sanitize_plain_answer(text: str) -> str:
    if not isinstance(text, str):
        return ""
    answer = re.sub(
        r"\[([^\]]+)\]\((?:https?://[^)\s]+)\)",
        r"\1",
        text,
    )
    answer = re.sub(r"\*\*([^*]+)\*\*", r"\1", answer)
    answer = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", answer)
    answer = re.sub(r"`([^`]+)`", r"\1", answer)
    answer = re.sub(r"(?m)^#{1,6}\s*", "", answer)
    answer = re.sub(r"(?m)^\s*[-*+]\s+", "", answer)
    answer = re.sub(r"https?://\S+", "", answer)
    answer = re.sub(r"[ \t]+", " ", answer)
    answer = re.sub(r"\n{3,}", "\n\n", answer)
    return answer.strip()


def _evidence_items(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for nested in value.values():
            if isinstance(nested, (dict, list)):
                yield from _evidence_items(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _evidence_items(nested)


def _add_citations(
    citations: list[dict[str, str]],
    seen_urls: set[str],
    value: Any,
) -> None:
    for item in _evidence_items(value):
        title = item.get("title")
        for field_name in ("source_url", "evidence_source_url"):
            url = _citation_url(item.get(field_name))
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            citations.append({
                "title": title if isinstance(title, str) else "",
                "url": url,
            })


def _has_citable_evidence(value: Any) -> bool:
    return any(
        _citation_url(item.get(field_name))
        for item in _evidence_items(value)
        for field_name in ("source_url", "evidence_source_url")
    )


def _persist_agent_message(
    session: Session,
    conversation_id: int,
    text: str,
    citations: list[dict[str, str]],
    product_cards: list[ProductCardEvidence],
) -> None:
    text = _sanitize_plain_answer(text)
    message = Message(
        conversation_id=conversation_id,
        role="agent",
        text=text,
        masked_text=mask_pii(text),
        citations=citations,
    )
    session.add(message)
    session.flush()
    session.add_all(
        MessageProductCard(
            message_id=message.id,
            product_id=card.product_id,
            position=position,
            snapshot=card.model_dump(mode="json"),
        )
        for position, card in enumerate(product_cards[:3])
    )
    session.commit()


def _is_price_request(text: str) -> bool:
    lowered = text.casefold()
    return bool(re.search(
        r"(?:сколько стоит|какова стоимость|какая цена|прайс|стоимость)",
        lowered,
    ))


def _store_search_query(
    text: str,
    catalog_results: list[Any],
) -> str | None:
    if not (
        _PRODUCT_SEARCH_INTENT.search(text)
        or _STORE_BRAND_TERM.search(text)
        or _STORE_ANTIVIRUS_TERM.search(text)
        or _STORE_SIEM_TERM.search(text)
    ):
        return None
    clean_text = _safe_store_search_query(text)
    if _STORE_SIEM_TERM.search(clean_text):
        terms = ["SIEM"]
    elif re.search(r"\bани[\s-]*деск\w*\b", clean_text, re.IGNORECASE):
        terms = ["AnyDesk"]
    elif re.search(r"\b(?:kaspersky|касперск\w*)\b", clean_text, re.IGNORECASE):
        terms = ["Kaspersky"]
        terms.extend(
            term
            for term in re.findall(r"\b[A-Za-z][A-Za-z0-9.+-]{2,}\b", clean_text)
            if term.casefold() != "kaspersky"
        )
    elif _STORE_ANTIVIRUS_TERM.search(clean_text):
        terms = ["антивирус"]
    else:
        terms = re.findall(
            r"\b[A-Za-z][A-Za-z0-9.+-]{2,}\b|\b[A-ZА-ЯЁ]{3,}\b",
            clean_text,
        )
        terms.extend(re.findall(r"\b[А-Яа-яЁё]{5,}\b", clean_text))
    terms = [
        term
        for term in dict.fromkeys(terms)
        if term.casefold() not in _STORE_SEARCH_STOPWORDS
        and not _PRODUCT_SEARCH_INTENT.fullmatch(term)
    ]
    if not terms:
        for item in catalog_results:
            data = item if isinstance(item, dict) else item.model_dump(mode="json")
            candidate = data.get("vendor") or data.get("title")
            if isinstance(candidate, str) and candidate.strip():
                terms = [candidate.strip()]
                break
    if not terms:
        return None
    if re.search(r"фстэк", text, re.IGNORECASE):
        terms.append("ФСТЭК")
    if re.search(r"\b(?:рф|росси[ия])\b", text, re.IGNORECASE):
        terms.append("Россия")
    return " ".join(dict.fromkeys(terms[:5]))[:500] or None


def _store_knowledge_query(
    text: str,
    product_query: str | None,
) -> str | None:
    if re.search(r"(?:доставк|delivery)", text, re.IGNORECASE):
        return "доставка"
    if re.search(r"(?:оплат|плат[её]ж|payment)", text, re.IGNORECASE):
        return "оплата"
    if re.search(r"(?:возврат|возмещ|return|refund)", text, re.IGNORECASE):
        return "возврат"
    if product_query is None and re.search(
        r"(?:купить|покупк|приобрест|оформлен|заказ|purchase|checkout)",
        text,
        re.IGNORECASE,
    ):
        return "оформление заказа"
    return None


def _safe_store_search_query(text: str) -> str:
    safe_text = mask_pii(text)
    safe_text = re.sub(r"https?://\S+", " ", safe_text, flags=re.IGNORECASE)
    safe_text = re.sub(
        r"\[(?:EMAIL|PHONE|INN|KPP|SECRET|NAME|COMPANY|ADDRESS)\]",
        " ",
        safe_text,
        flags=re.IGNORECASE,
    )
    return " ".join(safe_text.split())[:500]


def _matching_catalog_results(
    results: list[Any],
    query: str,
) -> list[Any]:
    terms = [
        term.casefold()
        for term in query.split()
        if term.casefold() not in _STORE_SEARCH_STOPWORDS
        and term.casefold() != "россия"
    ]
    matches = []
    for item in results:
        data = item if isinstance(item, dict) else item.model_dump(mode="json")
        haystack = " ".join(
            str(data.get(field) or "")
            for field in ("title", "vendor", "sku")
        ).casefold()
        if any(term in haystack for term in terms):
            matches.append(item)
    return matches


def _catalog_has_exact_sku_match(
    results: list[Any],
    text: str,
) -> bool:
    for item in results:
        data = item if isinstance(item, dict) else item.model_dump(mode="json")
        sku = data.get("sku")
        if isinstance(sku, str) and sku.strip() and re.search(
            rf"(?<![A-Z0-9]){re.escape(sku.strip())}(?![A-Z0-9])",
            text,
            re.IGNORECASE,
        ):
            return True
    return False


def _append_tool_message(
    messages: list[dict[str, Any]],
    name: str,
    arguments: dict[str, Any],
    result: Any,
    call_id: str,
) -> None:
    messages.append({
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        }],
    })
    messages.append({
        "role": "tool",
        "tool_call_id": call_id,
        "content": json.dumps(
            result,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    })


def _has_fstec_confirmation(value: Any) -> bool:
    for item in _evidence_items(value):
        text = item.get("text")
        if not isinstance(text, str):
            continue
        for sentence in re.split(r"[.!?\n]", text):
            if not (
                re.search(r"фстэк", sentence, re.IGNORECASE)
                and re.search(r"сертифик|сертифиц", sentence, re.IGNORECASE)
            ):
                continue
            if re.search(
                r"\b(?:не|нет|без)\b.{0,35}(?:сертифик|сертифиц)|"
                r"(?:сертифик|сертифиц).{0,35}\b(?:не|нет)\b",
                sentence,
                re.IGNORECASE,
            ):
                continue
            return True
    return False


def _has_explicit_price(value: Any, question: str) -> bool:
    price_pattern = re.compile(
        r"(?:\d+(?:[\s.,]\d+)*\s*(?:₽|\bруб(?:\.|лей|ля)?|\b(?:rur|rub)\b)|"
        r"(?:цена|стоимость)\s*[:—-]?\s*\d+(?:[\s.,]\d+)*)",
        re.IGNORECASE,
    )
    quantity = re.search(
        r"\b(\d+)\s*(пользовател\w*|узл\w*|users?|nodes?)\b",
        question,
        re.IGNORECASE,
    )
    term = re.search(
        r"\b(\d+)\s*(год\w*|лет|месяц\w*|year\w*|month\w*)\b",
        question,
        re.IGNORECASE,
    )
    product_query = _store_search_query(question, [])
    product_terms = [
        part.casefold()
        for part in (product_query or "").split()
        if part.casefold() not in _STORE_SEARCH_STOPWORDS
        and part.casefold() != "россия"
    ]
    for item in _evidence_items(value):
        if item.get("price") is None and not (
            isinstance(item.get("text"), str)
            and price_pattern.search(item["text"])
        ):
            continue
        evidence_text = " ".join(
            str(item.get(field) or "")
            for field in ("title", "text", "sku")
        ).casefold()
        if quantity:
            unit_pattern = (
                r"(?:пользовател\w*|users?)"
                if quantity.group(2).casefold().startswith(("польз", "user"))
                else r"(?:узл\w*|nodes?)"
            )
            if not re.search(
                rf"\b{re.escape(quantity.group(1))}\s*{unit_pattern}\b",
                evidence_text,
            ):
                continue
        if term:
            unit_pattern = (
                r"(?:год\w*|лет|year\w*)"
                if term.group(2).casefold().startswith(("год", "лет", "year"))
                else r"(?:месяц\w*|month\w*)"
            )
            if not re.search(
                rf"\b{re.escape(term.group(1))}\s*{unit_pattern}\b",
                evidence_text,
            ):
                continue
        if any(part not in evidence_text for part in product_terms):
            continue
        return True
    return False


def _unverified_fstec_reply(
    response: StoreSearchResponse | None,
) -> str:
    if response is not None and response.status == "incomplete":
        return (
            "Не удалось завершить проверку карточки, поэтому подтвердить "
            "сертификат ФСТЭК пока нельзя. Уточните редакцию продукта и тип "
            "систем — проверю нужный вариант."
        )
    if response is not None and response.results:
        return (
            "На найденной карточке не указано подтверждение сертификата ФСТЭК; "
            "это не доказывает, что сертификата нет. Уточните редакцию продукта "
            "и тип систем — проверю нужный вариант."
        )
    if response is not None:
        return (
            "В завершённом поиске Store не нашёл подтверждения сертификата "
            "ФСТЭК; это не означает, что продукта или сертификата нет. Уточните "
            "редакцию продукта и тип систем — проверю нужный вариант."
        )
    return (
        "В доступных карточках нет подтверждения сертификата ФСТЭК; это не "
        "означает, что продукта или сертификата нет. Уточните редакцию продукта "
        "и тип систем — проверю нужный вариант."
    )


def _unverified_price_reply(
    question: str,
    response: StoreSearchResponse | None,
) -> str:
    if response is not None and response.status == "incomplete":
        answer = "Не удалось завершить проверку актуальной цены."
    elif response is not None and response.results:
        answer = (
            "На найденной карточке нет подтверждённой цены для запрошенной "
            "конфигурации."
        )
    elif response is not None:
        answer = (
            "В завершённом поиске Store не нашёл подтверждённой цены; "
            "это не означает, что товар отсутствует."
        )
    else:
        answer = "В доступных сведениях нет подтверждённой цены."

    missing = []
    if not re.search(
        r"\b\d+\s*(?:пользовател\w*|узл\w*)\b",
        question,
        re.IGNORECASE,
    ):
        missing.append("количество пользователей или узлов")
    if not re.search(
        r"\b\d+\s*(?:год|года|лет|месяц\w*)\b",
        question,
        re.IGNORECASE,
    ):
        missing.append("срок лицензии")
    if re.search(r"kaspersky|касперск", question, re.IGNORECASE):
        if not re.search(
            r"\b(?:нов\w*\s+лиценз|продлен\w*)\b",
            question,
            re.IGNORECASE,
        ):
            missing.append("новая лицензия или продление")
    elif not re.search(
        r"\b(?:solo|standard|advanced|ultimate)\b",
        question,
        re.IGNORECASE,
    ):
        missing.append("редакцию лицензии")
    if missing:
        return (
            answer
            + " Чтобы проверить нужную конфигурацию, уточните, пожалуйста, "
            + ", ".join(missing)
            + "."
        )
    return (
        answer
        + " Для точного предложения по указанным параметрам могу передать "
        "запрос менеджеру."
    )


def _unverified_incomplete_store_reply(response: StoreSearchResponse) -> str:
    answer = (
        "Проверка сайта завершилась не полностью, поэтому пока не могу "
        "подтвердить, есть ли подходящий товар."
    )
    titles = list(dict.fromkeys(
        evidence.title for evidence in response.results
    ))
    if titles:
        answer += " Пока найдены карточки: " + ", ".join(titles) + "."
    return answer


def _is_exhaustive_product_question(text: str) -> bool:
    return bool(re.search(
        r"\b(?:только|лишь)\b[\s\S]{0,100}\bили\b"
        r"[\s\S]{0,100}\b(?:есть|друг\w*|ещ[её])\b",
        text,
        re.IGNORECASE,
    ))


def _store_search_results_answer(response: StoreSearchResponse) -> str:
    titles = list(dict.fromkeys(
        result.title for result in response.results if result.title.strip()
    ))
    if not titles:
        if response.status == "incomplete":
            return (
                "Поиск Store завершился не полностью и не дал подтверждённых "
                "карточек. Поэтому я не могу подтвердить, какие ещё варианты есть."
            )
        return (
            "В завершённом поиске Store не нашёл карточек по этому запросу. "
            "Это не подтверждает, что таких товаров нет в каталоге."
        )

    answer = "В найденных карточках Store: " + "; ".join(titles) + "."
    if response.status == "incomplete":
        answer += " Поиск завершился не полностью, поэтому перечень может быть неполным."
    else:
        answer += " Это результат поиска, а не полный перечень ассортимента."
    return answer


def _claims_product_absence(answer: str) -> bool:
    return bool(re.search(
        r"\b(?:не\s+(?:найден\w*|существ\w*|представлен\w*|обнаружен\w*|"
        r"доступен|прода[её]тся|удалось\s+найти)|отсутств\w*|"
        r"нет\s+(?:такого|такой|подходящ\w*|товар\w*|лиценз\w*)|"
        r"not\s+found|does\s+not\s+exist|unavailable|no\s+matching\s+product)\b",
        answer,
        re.IGNORECASE,
    ))


def _price_request_names_exact_sku(text: str, tool_result: Any) -> bool:
    lowered = text.casefold()
    for item in _evidence_items(tool_result):
        sku = item.get("sku")
        source_key = item.get("source_key")
        if (
            isinstance(sku, str)
            and sku.strip()
            and sku.strip().casefold() in lowered
        ):
            return True
        if (
            isinstance(source_key, str)
            and source_key.strip()
            and source_key.strip().casefold() in lowered
        ):
            return True
    return False


def _catalog_price_answer(question: str, tool_result: Any) -> str | None:
    lowered = question.casefold()
    items = (
        tool_result if isinstance(tool_result, list)
        else tool_result.get("results", [])
        if isinstance(tool_result, dict)
        else []
    )
    kaspersky_items = [
        item for item in items
        if isinstance(item, dict)
        and "kaspersky" in str(item.get("title", "")).casefold()
    ]
    if re.search(r"kaspersky|касперск", lowered):
        quantity = re.search(
            r"\b\d+\s*(?:пользовател\w*|узл\w*)\b",
            question,
            re.IGNORECASE,
        )
        term = re.search(
            r"\b\d+\s*(?:год|года|лет|месяц\w*)\b",
            question,
            re.IGNORECASE,
        )
        if quantity and term:
            requested_configuration = (
                f"для {quantity.group(0)} на {term.group(0)}"
            )
        elif quantity:
            requested_configuration = f"для {quantity.group(0)}"
        elif term:
            requested_configuration = f"на {term.group(0)}"
        else:
            requested_configuration = "для выбранной конфигурации"
        catalog_note = (
            "В найденных карточках нет подтверждённой цены именно "
            f"{requested_configuration}"
            if kaspersky_items
            else "В проверенных результатах нет подтверждённой цены "
            f"{requested_configuration}"
        )
        missing = []
        if quantity is None:
            missing.append("количество пользователей или узлов")
        if term is None:
            missing.append("срок лицензии")
        if not re.search(
            r"\b(?:нов\w*\s+лиценз|продлен\w*)\b",
            question,
            re.IGNORECASE,
        ):
            missing.append("новая лицензия или продление")
        follow_up = (
                "Подскажите, пожалуйста, " + ", ".join(missing) + "."
            if missing
                else "Подскажите, пожалуйста, редакцию или артикул."
        )
        return _sanitize_plain_answer(
            f"Понимаю, вам нужна точная цена {requested_configuration}. "
            f"{catalog_note}, поэтому не буду подменять её стоимостью "
            f"другого срока или объёма. {follow_up}"
        )
    return None


def _is_product_policy_question(text: str) -> bool:
    if _is_checkout_failure(text):
        return False
    return bool(
        _PRODUCT_POLICY_QUESTION.search(text)
        and (
            re.search(r"\b(?:ндс|vat|налог)\b", text, re.IGNORECASE)
            or _PRODUCT_POLICY_CONTEXT.search(text)
        )
    )


def _is_fact_specific_message(text: str) -> bool:
    return bool(
        _is_product_policy_question(text)
        or _PRODUCT_SEARCH_INTENT.search(text)
        or _STORE_BRAND_TERM.search(text)
        or _STORE_ANTIVIRUS_TERM.search(text)
        or _STORE_SIEM_TERM.search(text)
        or _is_price_request(text)
        or _store_knowledge_query(text, None)
    )


def _is_explicit_human_request(text: str) -> bool:
    return bool(_EXPLICIT_HUMAN_REQUEST.search(text))


def _is_checkout_failure(text: str) -> bool:
    return bool(_CHECKOUT_CONTEXT.search(text) and _CHECKOUT_FAILURE.search(text))


def _history_product_ids(
    session: Session,
    history: list[Message],
    current_text: str,
) -> list[int]:
    cited_products: list[Product] = []
    model_terms = {
        term.casefold()
        for term in re.findall(
            r"\b[a-z]+\d+[a-z0-9]*\b",
            _device_model_context([], current_text) or "",
            re.IGNORECASE,
        )
    }
    for message in reversed(history[:-1]):
        if message.role != "agent" or not isinstance(message.citations, list):
            continue
        products: list[Product] = []
        for citation in message.citations:
            if not isinstance(citation, dict):
                continue
            url = _citation_url(citation.get("url"))
            if url:
                products.extend(
                    session.query(Product).filter(Product.source_url == url).all()
                )
        if products:
            if model_terms:
                products = [
                    product for product in products
                    if any(
                        product_term.startswith(model_term)
                        or model_term.startswith(product_term)
                        for product_term in re.findall(
                            r"\b[a-z]+\d+[a-z0-9]*\b",
                            product.title.casefold(),
                        )
                        for model_term in model_terms
                    )
                ]
                if re.search(r"\b(?:laserjet|printer|принтер)\b", current_text, re.I):
                    products = [
                        product for product in products
                        if re.search(
                            r"(?:расходн|картридж|тонер|consumable|cartridge|toner)",
                            f"{product.category or ''} {product.title}",
                            re.I,
                        )
                    ]
                if not products:
                    continue
            cited_products = products
            break

    unique_products = {product.id: product for product in cited_products}
    if not unique_products:
        return []

    question = current_text.casefold()
    product_query = _store_search_query(current_text, [])
    if product_query:
        query_terms = [
            term.casefold()
            for term in product_query.split()
            if term.casefold() not in _STORE_SEARCH_STOPWORDS
            and not _PRODUCT_SEARCH_INTENT.fullmatch(term)
        ]
        matching_products = [
            product
            for product in unique_products.values()
            if all(
                term in " ".join(
                    (product.title, product.sku or "", product.source_key or "")
                ).casefold()
                for term in query_terms
            )
        ]
        if not matching_products:
            return []
        unique_products = {
            product.id: product for product in matching_products
        }

    mentioned = [
        product.id
        for product in unique_products.values()
        if any(
            identifier and identifier.casefold() in question
            for identifier in (product.sku, product.source_key)
        )
    ]
    if mentioned:
        return list(dict.fromkeys(mentioned))
    if re.search(r"\b[A-Z0-9]{2,}(?:[-_/][A-Z0-9]{2,})+\b", current_text):
        return []
    return list(unique_products)


def _product_ids_from_search(value: Any, query: str) -> list[int]:
    items = value.get("results", []) if isinstance(value, dict) else value
    if not isinstance(items, list):
        return []
    products = [
        item for item in items
        if isinstance(item, dict)
        and isinstance(item.get("id"), int)
        and not isinstance(item.get("id"), bool)
    ]
    mentioned = [
        item["id"]
        for item in products
        if any(
            identifier and identifier.casefold() in query.casefold()
            for identifier in (item.get("sku"), item.get("source_key"))
            if isinstance(identifier, str)
        )
    ]
    ids = mentioned or [item["id"] for item in products]
    return list(dict.fromkeys(ids))


def _buyer_context(history: list[Message], question: str) -> tuple[str | None, bool]:
    def categories(text: str) -> set[str]:
        return {
            category
            for category, pattern in _BUYER_TYPE_PATTERNS.items()
            if pattern.search(text)
        }

    current = categories(question)
    if len(current) == 1:
        return next(iter(current)), False
    if len(current) > 1:
        return None, True
    for message in reversed(history[:-1]):
        if message.role != "customer":
            continue
        previous = categories(message.text)
        if len(previous) == 1:
            return next(iter(previous)), False
        if len(previous) > 1:
            return None, True
    return None, False


def _device_model_context(history: list[Message], question: str) -> str | None:
    pattern = re.compile(
        r"(?:HP|Canon|Brother|Xerox|Kyocera|Epson|Ricoh|Lexmark)\s+"
        r"(?:Color\s+)?(?:LaserJet|Laser|InkTank|PIXMA|MFC|ECOSYS|"
        r"WorkCentre|PageWide|OfficeJet|SCX|HL|DCP|LJ)?"
        r"[A-Za-z0-9./+_-]*\s*[A-Za-z0-9./+_-]*"
        r"|(?:модел(?:ь|и)|printer|принтер)\s*[:=]?\s*"
        r"[A-Za-zА-Яа-я0-9][A-Za-zА-Яа-я0-9./+_-]{2,40}",
        re.IGNORECASE,
    )
    for text in [question, *(
        message.text for message in reversed(history)
        if message.role == "customer"
    )]:
        match = pattern.search(text)
        if match:
            return match.group(0).strip()
    return None


def _product_policy_answer(
    product: Product,
    result: ProductDetailsResult,
    history: list[Message],
    question: str,
) -> str:
    details = result.details
    if result.status == "unavailable" or details is None:
        return (
            f"Не удалось проверить актуальные условия на странице товара "
            f"«{product.title}». Поэтому я не могу подтвердить возможность "
            "покупки или условия по НДС. Уточните название и артикул товара "
            f"или нужный срок лицензии.\nСсылка на товар: {product.title}"
        )

    stale_prefix = ""
    if result.status == "stale":
        stale_prefix = (
            f"По сохранённым данным страницы от "
            f"{details.checked_at.date().isoformat()}, "
        )

    buyer_type, conflicting = _buyer_context(history, question)
    if conflicting:
        answer = (
            "Чтобы ответить точно, уточните, пожалуйста: заказ оформляется "
            "как физлицо, ИП или юридическое лицо?"
        )
    elif details.buyer_eligibility is not None:
        eligibility = details.buyer_eligibility
        answer = (
            f"{stale_prefix}на странице товара указано: «{eligibility.text}»."
            if stale_prefix
            else f"На странице товара указано: «{eligibility.text}»."
        )
        if buyer_type == "individual" and buyer_type not in eligibility.allowed_buyer_types:
            answer += " Поэтому оформить заказ как физлицо нельзя."
        elif buyer_type and buyer_type not in eligibility.allowed_buyer_types:
            answer += (
                f" По этому условию оформить заказ как "
                f"{_BUYER_TYPE_LABELS[buyer_type]} нельзя."
            )
        elif buyer_type in eligibility.allowed_buyer_types:
            answer += (
                f" Если оформлять заказ как {_BUYER_TYPE_LABELS[buyer_type]}, "
                "это условие выполняется."
            )
        elif not buyer_type:
            answer += (
                " Вы планируете оформлять заказ как физлицо, ИП или "
                "юридическое лицо?"
            )
    elif result.status == "fresh":
        answer = (
            "На проверенной странице явного ограничения по типу покупателя "
            "не указано. Обычно оформить заказ может и физлицо, и компания; "
            "это не гарантирует наличие товара или успешное оформление заказа."
        )
    else:
        answer = (
            f"{stale_prefix}ограничение по типу покупателя не удалось "
            "подтвердить. Считайте это условие непроверенным."
        )

    if re.search(r"\b(?:ндс|vat|налог)\b", question, re.IGNORECASE):
        vat_facts = [
            fact for fact in details.benefits
            if re.search(r"\b(?:ндс|vat|налог)\b", fact.text, re.IGNORECASE)
        ]
        if vat_facts:
            answer += (
                f" На странице также указано: «{vat_facts[0].text}». "
                "Это формулировка магазина; применимость налогового вычета "
                "зависит от вашей ситуации, поэтому гарантировать его нельзя."
            )
        else:
            answer += (
                " В проверенных данных страницы сведений о НДС не найдено, "
                "поэтому подтвердить возврат не могу."
            )
    return f"{answer}\nСсылка на товар: {product.title}"


def _clarify_product_policy(
    session: Session,
    conversation: Conversation,
    product_ids: list[int],
    last_result: Any,
) -> AgentTurnResult:
    products = [
        product for product in (
            session.get(Product, product_id) for product_id in product_ids
        )
        if product is not None
    ]
    titles = " или ".join(f"«{product.title}»" for product in products)
    answer = f"Уточните, пожалуйста, о каком товаре речь: {titles}?"
    citations: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for product in products:
        _add_citations(
            citations,
            seen_urls,
            {"title": product.title, "source_url": product.source_url},
        )
    _persist_agent_message(session, conversation.id, answer, citations, [])
    return AgentTurnResult(
        text=answer,
        citations=citations,
        quote_draft_id=None,
        status=conversation.status,
        usage_model=last_result.model if last_result else None,
        input_tokens=last_result.input_tokens if last_result else 0,
        output_tokens=last_result.output_tokens if last_result else 0,
    )


def _next_step_for_real_history_question(question: str) -> str:
    lowered = question.casefold()
    prefix = "Не нашёл подтверждённых сведений в актуальной базе. "
    if "фстэк" in lowered:
        return prefix + (
            "В проверенных результатах нет подтверждения сертификата ФСТЭК. "
            "Уточните, пожалуйста, редакцию продукта и тип систем — например, "
            "рабочие станции или серверы."
        )
    if re.search(r"(?:номер заяв|номер запр|не дозвон|не отвеча|жду ответ)", lowered):
        return prefix + (
            "Пришлите номер заявки, запроса или дату обращения — так я смогу "
            "точно проверить статус и передать вопрос ответственному специалисту."
        )
    if re.search(r"(?:счет|счёт|кп|коммерческое предложение|реквиз)", lowered):
        return prefix + (
            "Для счета или КП нужны реквизиты организации, название позиции и "
            "количество. Эти данные лучше передать менеджеру для оформления."
        )
    if re.search(r"(?:конфигурац|сервер|спецификац|параметр|оперативн|процессор|памят|vm|вм)", lowered):
        return prefix + (
            "Уточните конфигурацию, количество пользователей или узлов и желаемый "
            "срок поставки — на этой основе можно подобрать конкретную позицию."
        )
    if re.search(r"(?:госзакуп|бюджет|еис|смп|тендер|контракт|муницип|образователь)", lowered):
        return prefix + (
            "Для закупки укажите перечень позиций, количество, регион поставки "
            "и требуемую процедуру — менеджер проверит условия и документы."
        )
    if re.search(r"(?:скидк|льгот|акц|спецуслов)", lowered):
        return prefix + (
            "Уточните название товара и количество лицензий или единиц. Скидку "
            "и льготы нужно проверять индивидуально по актуальному предложению."
        )
    if re.search(r"(?:физлиц|самозанят|ип\b|юрлиц|юридическ)", lowered):
        if re.search(r"(?:обычно|оформить|купить|приобрести)", lowered):
            return prefix + (
                "Обычно заказ можно оформить как физлицу, ИП или компании; "
                "конкретное ограничение зависит от товара. Уточните тип покупателя "
                "и название или артикул товара."
            )
        return prefix + (
            "Уточните тип покупателя и название или артикул товара. Для конкретной "
            "позиции проверю ограничение и покажу только подтвержденные варианты."
        )
    if re.search(r"(?:доставк|регион|казахстан|алматы|другой регион)", lowered):
        return prefix + (
            "Уточните товар и регион или город доставки. Стоимость и сроки доставки "
            "нужно проверять для конкретного заказа."
        )
    if re.search(r"(?:можно ли купить|возможно ли|доступен|есть ли возможность|можно у вас|оформить)", lowered):
        return prefix + (
            "Уточните название или артикул товара и тип покупателя. Так я проверю "
            "актуальные наличие и возможность оформления для конкретной позиции."
        )
    if re.search(r"(?:сколько стоит|цена|стоимость|прайс|прайс-лист)", lowered):
        return prefix + (
            "Уточните название и артикул товара, количество и срок или тариф. "
            "Цена зависит от конкретной конфигурации и будет проверена по актуальной базе."
        )
    return prefix + (
        "Уточните название или артикул нужного товара, количество и желаемый "
        "срок поставки — я подберу конкретную позицию и следующий шаг."
    )


def _ask_for_policy_product(
    session: Session,
    conversation: Conversation,
    last_result: Any,
    question: str,
) -> AgentTurnResult:
    answer = _next_step_for_real_history_question(question)
    _persist_agent_message(session, conversation.id, answer, [], [])
    return AgentTurnResult(
        text=answer,
        citations=[],
        quote_draft_id=None,
        status=conversation.status,
        usage_model=last_result.model if last_result else None,
        input_tokens=last_result.input_tokens if last_result else 0,
        output_tokens=last_result.output_tokens if last_result else 0,
    )


def _answer_checkout_failure(
    session: Session,
    conversation: Conversation,
) -> AgentTurnResult:
    answer = (
        "Понимаю: заказ не проходит, и это мешает его оформить. Я не вижу "
        "данные вашей корзины и не могу проверить заказ напрямую. Пришлите, "
        "пожалуйста, точный текст ошибки — подскажу возможный следующий шаг. "
        "Не указывайте данные банковской карты или одноразовые коды."
    )
    _persist_agent_message(session, conversation.id, answer, [], [])
    return AgentTurnResult(
        text=answer,
        citations=[],
        quote_draft_id=None,
        status=conversation.status,
    )


async def _answer_product_policy(
    session: Session,
    conversation: Conversation,
    product_id: int,
    question: str,
    history: list[Message],
    last_result: Any,
    tool_result: dict[str, Any] | None = None,
) -> AgentTurnResult:
    product = session.get(Product, product_id)
    if product is None:
        return _clarify_product_policy(session, conversation, [], last_result)

    if tool_result is None:
        try:
            tool_result, _ = await execute_product_details_tool(
                session,
                json.dumps({"product_id": product_id}),
            )
        except SQLAlchemyError:
            logger.exception(
                "Product detail refresh failed during policy guard for product %s",
                product_id,
            )
            session.rollback()
            tool_result = {"status": "unavailable", "details": None}
    if tool_result.get("error"):
        logger.warning(
            "Product policy details unavailable for product %s: %s",
            product_id,
            tool_result["error"],
        )
        details_result = ProductDetailsResult(status="unavailable")
    else:
        details_result = ProductDetailsResult.model_validate(tool_result)

    answer = _product_policy_answer(product, details_result, history, question)
    answer = _sanitize_plain_answer(answer)
    product_cards: list[ProductCardEvidence] = []
    if (
        details_result.status == "fresh"
        and details_result.details is not None
        and details_result.details.buyer_eligibility is not None
    ):
        buyer_type, conflicting = _buyer_context(history, question)
        eligibility = details_result.details.buyer_eligibility
        if (
            not conflicting
            and buyer_type == "individual"
            and buyer_type not in eligibility.allowed_buyer_types
            and re.search(
                r"(?:картридж|расходн|тонер|cartridge|consumable|toner)",
                f"{product.category or ''} {product.title}",
                re.IGNORECASE,
            )
        ):
            device_model = _device_model_context(history, question)
            if device_model:
                try:
                    product_cards = await execute_recommend_products_tool(
                        session,
                        product.id,
                        buyer_type=buyer_type,
                        device_model=device_model,
                        limit=3,
                    )
                    if product_cards:
                        answer += (
                            " Нашёл проверенные варианты для этой модели "
                            "и покупателя-физлица."
                        )
                    else:
                        answer += (
                            f" Понимаю, для физлица важно подобрать совместимый "
                            f"вариант для {device_model}. Подходящую замену я пока "
                            "не могу подтвердить: в доступной базе нет "
                            "варианта с проверенной совместимостью, наличием "
                            "и доступностью для физлица."
                        )
                except (LookupError, SQLAlchemyError, ValueError):
                    logger.exception(
                        "Verified alternative search failed for product %s",
                        product.id,
                    )
            else:
                answer += (
                    " Для подборки подходящей замены пришлите, пожалуйста, "
                    "модель принтера."
                )
    citations: list[dict[str, str]] = []
    _add_citations(
        citations,
        set(),
        {
            "title": product.title,
            "source_url": (
                details_result.details.source_url
                if details_result.details is not None
                else product.source_url
            ),
        },
    )
    _persist_agent_message(
        session,
        conversation.id,
        answer,
        citations,
        product_cards,
    )
    return AgentTurnResult(
        text=answer,
        citations=citations,
        quote_draft_id=None,
        status=conversation.status,
        product_cards=product_cards,
        usage_model=last_result.model if last_result else None,
        input_tokens=last_result.input_tokens if last_result else 0,
        output_tokens=last_result.output_tokens if last_result else 0,
    )


async def _answer_product_policy_family(
    session: Session,
    conversation: Conversation,
    product_ids: list[int],
    question: str,
    history: list[Message],
    last_result: Any,
) -> AgentTurnResult:
    products = [
        product for product in (
            session.get(Product, product_id) for product_id in product_ids
        )
        if product is not None
    ]
    if (
        len(products) != len(product_ids)
        or len({product.title for product in products}) != 1
        or re.search(r"\b(?:ндс|vat|налог)\b", question, re.IGNORECASE)
        or re.search(
            r"(?:картридж|расходн|тонер|cartridge|consumable|toner)",
            f"{products[0].category or ''} {products[0].title}",
            re.IGNORECASE,
        )
    ):
        return _clarify_product_policy(
            session,
            conversation,
            product_ids,
            last_result,
        )

    details_results: list[tuple[Product, ProductDetailsResult, dict[str, Any]]] = []
    for product in products:
        try:
            tool_result, _ = await execute_product_details_tool(
                session,
                json.dumps({"product_id": product.id}),
            )
        except SQLAlchemyError:
            logger.exception(
                "Product detail refresh failed during policy family check"
            )
            session.rollback()
            return _clarify_product_policy(
                session,
                conversation,
                product_ids,
                last_result,
            )
        if tool_result.get("error"):
            return _clarify_product_policy(
                session,
                conversation,
                product_ids,
                last_result,
            )
        details_result = ProductDetailsResult.model_validate(tool_result)
        if details_result.status != "fresh" or details_result.details is None:
            return _clarify_product_policy(
                session,
                conversation,
                product_ids,
                last_result,
            )
        details_results.append((product, details_result, tool_result))

    eligibility_signatures = {
        (
            tuple(result.details.buyer_eligibility.allowed_buyer_types),
            result.details.buyer_eligibility.text,
        )
        if result.details.buyer_eligibility is not None
        else None
        for _, result, _ in details_results
    }
    if len(eligibility_signatures) != 1:
        return _clarify_product_policy(
            session,
            conversation,
            product_ids,
            last_result,
        )

    product, details_result, _ = details_results[0]
    answer = _product_policy_answer(
        product,
        details_result,
        history,
        question,
    )
    if details_result.details.buyer_eligibility is not None:
        answer = answer.replace(
            "На странице товара указано:",
            "Для всех найденных вариантов указано:",
        )
    else:
        answer = answer.replace(
            "На проверенной странице",
            "Для найденных вариантов",
        )

    citations: list[dict[str, str]] = []
    primary_product, primary_result, _ = details_results[0]
    _add_citations(
        citations,
        set(),
        {
            "title": primary_product.title,
            "source_url": primary_result.details.source_url,
        },
    )
    _persist_agent_message(
        session,
        conversation.id,
        answer,
        citations,
        [],
    )
    return AgentTurnResult(
        text=answer,
        citations=citations,
        quote_draft_id=None,
        status=conversation.status,
        usage_model=last_result.model if last_result else None,
        input_tokens=last_result.input_tokens if last_result else 0,
        output_tokens=last_result.output_tokens if last_result else 0,
    )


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
    policy_question = _is_product_policy_question(text)
    buyer_type_context, buyer_context_conflicting = _buyer_context(history, text)
    explicit_human_request = _is_explicit_human_request(text)
    link_requested = _is_link_requested(text)
    if _is_checkout_failure(text) and not explicit_human_request:
        return _answer_checkout_failure(session, conversation)
    policy_product_ids = (
        _history_product_ids(session, history, text) if policy_question else []
    )
    catalog_results = []
    catalog_search_failed = False
    store_search_query = (
        _store_search_query(text, [])
        if not policy_product_ids and not explicit_human_request
        else None
    )
    store_search_response: StoreSearchResponse | None = None
    if store_search_query:
        try:
            catalog_results = search_products(session, text, limit=5)
        except SQLAlchemyError:
            logger.exception("Product lookup failed before Store search")
            session.rollback()
            catalog_search_failed = True
        catalog_results = _matching_catalog_results(
            catalog_results,
            store_search_query,
        )
        exact_sku_results = [
            item for item in catalog_results
            if _catalog_has_exact_sku_match([item], text)
        ]
        if policy_question and catalog_results:
            policy_candidates = exact_sku_results or catalog_results
            query_terms = [
                term.casefold()
                for term in store_search_query.split()
                if term.casefold() not in _STORE_SEARCH_STOPWORDS
            ]
            exact_title_matches = [
                item for item in policy_candidates
                if all(
                    term in " ".join(
                        str(getattr(item, field, "") or "")
                        for field in ("title", "vendor", "sku")
                    ).casefold()
                    for term in query_terms
                )
            ]
            if exact_title_matches:
                policy_candidates = exact_title_matches
            if query_terms:
                direct_title_matches = [
                    item for item in policy_candidates
                    if str(getattr(item, "title", "") or "")
                    .casefold()
                    .startswith(query_terms[0])
                ]
                if direct_title_matches:
                    policy_candidates = direct_title_matches
            policy_product_ids = list(dict.fromkeys(
                item.id
                for item in policy_candidates
                if isinstance(getattr(item, "id", None), int)
            ))
        if (
            exact_sku_results
            and not (
                _is_price_request(text)
                and re.search(r"kaspersky|касперск", text, re.IGNORECASE)
            )
        ):
            store_search_query = None
        if policy_question and policy_product_ids:
            store_search_query = None
        if store_search_query:
            try:
                store_search_response = await search_store_products(
                    store_search_query,
                    limit=3,
                )
            except (httpx.HTTPError, ValueError) as error:
                logger.warning(
                    "Store product search failed: %s",
                    type(error).__name__,
                )
                store_search_response = StoreSearchResponse(status="incomplete")
    if _is_exhaustive_product_question(text) and store_search_response is not None:
        answer = _store_search_results_answer(store_search_response)
        citations: list[dict[str, str]] = []
        _add_citations(
            citations,
            set(),
            store_search_response.model_dump(mode="json"),
        )
        _persist_agent_message(
            session,
            conversation.id,
            answer,
            citations,
            [],
        )
        return AgentTurnResult(
            text=answer,
            citations=citations,
            quote_draft_id=None,
            status=conversation.status,
        )
    if (
        _is_price_request(text)
        and re.search(r"kaspersky|касперск", text, re.IGNORECASE)
        and not re.search(r"\b[A-Z]{1,}\d[A-Z0-9]{5,}\b", text)
        and not link_requested
        and not explicit_human_request
    ):
        live_store_payload = (
            store_search_response.model_dump(mode="json")
            if store_search_response is not None
            else None
        )
        answer = (
            None
            if live_store_payload is not None
            and _has_explicit_price(live_store_payload, text)
            else _catalog_price_answer(
                text,
                [item.model_dump(mode="json") for item in catalog_results],
            )
        )
        if (
            store_search_response is not None
            and store_search_response.status == "incomplete"
            and not store_search_response.results
        ):
            answer = _RETRIEVAL_ERROR_REPLY
        if catalog_search_failed and not (
            store_search_response and store_search_response.results
        ):
            answer = _RETRIEVAL_ERROR_REPLY
        if answer is not None and not re.search(
            r"фстэк|сертифик",
            text,
            re.IGNORECASE,
        ):
            citations: list[dict[str, str]] = []
            if store_search_response is not None:
                _add_citations(
                    citations,
                    set(),
                    store_search_response.model_dump(mode="json"),
                )
            _persist_agent_message(
                session,
                conversation.id,
                answer,
                citations,
                [],
            )
            return AgentTurnResult(
                text=answer,
                citations=citations,
                quote_draft_id=None,
                status=conversation.status,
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
    retrieval_failed = bool(
        catalog_search_failed
        and not (
            store_search_response is not None
            and store_search_response.results
        )
    )
    evidence_payloads: list[Any] = []
    product_cards: list[ProductCardEvidence] = []
    seen_product_ids: set[int] = set()
    last_result = None
    force_synthesis = False
    empty_completion_retried = False
    if catalog_results:
        catalog_payload = [
            item.model_dump(mode="json") for item in catalog_results
        ]
        _append_tool_message(
            messages,
            "search_products",
            {"query": text, "filters": {}, "limit": 5},
            catalog_payload,
            "prefetched-catalog-search",
        )
        factual_tool_used = True
        evidence_found = _has_citable_evidence(catalog_payload)
        evidence_payloads.append(catalog_payload)
        _add_citations(citations, seen_urls, catalog_payload)
    if store_search_response is not None:
        store_payload = store_search_response.model_dump(mode="json")
        _append_tool_message(
            messages,
            "search_store_products",
            {"query": store_search_query, "limit": 3},
            store_payload,
            "prefetched-store-search",
        )
        factual_tool_used = True
        if _has_citable_evidence(store_payload):
            evidence_found = True
            _add_citations(citations, seen_urls, store_payload)
        else:
            factual_evidence_missing = True
        evidence_payloads.append(store_payload)
        if store_search_response.status == "incomplete" and not store_search_response.results:
            retrieval_failed = True

    knowledge_query = _store_knowledge_query(text, store_search_query)
    if knowledge_query and not explicit_human_request:
        factual_tool_used = True
        try:
            knowledge_results = search_knowledge(
                session,
                knowledge_query,
                limit=5,
                product_domain="store_delivery",
            )
        except SQLAlchemyError:
            logger.exception("Store policy lookup failed")
            session.rollback()
            retrieval_failed = True
            factual_evidence_missing = True
        else:
            knowledge_payload = [
                item.model_dump(mode="json")
                for item in knowledge_results
            ]
            if knowledge_payload:
                _append_tool_message(
                    messages,
                    "search_knowledge",
                    {
                        "query": knowledge_query,
                        "product_domain": "store_delivery",
                        "limit": 5,
                    },
                    knowledge_payload,
                    "prefetched-store-policy",
                )
                if _has_citable_evidence(knowledge_payload):
                    evidence_found = True
                    _add_citations(
                        citations,
                        seen_urls,
                        knowledge_payload,
                    )
                else:
                    factual_evidence_missing = True
                evidence_payloads.append(knowledge_payload)

    if (
        policy_question
        and not explicit_human_request
        and policy_product_ids
        and not (store_search_response and store_search_response.results)
    ):
        if len(policy_product_ids) > 1:
            return await _answer_product_policy_family(
                session,
                conversation,
                policy_product_ids,
                text,
                history,
                last_result,
            )
        return await _answer_product_policy(
            session,
            conversation,
            policy_product_ids[0],
            text,
            history,
            last_result,
        )

    for round_index in range(5):
        conversation = session.get(Conversation, conversation.id)
        if conversation.status != "open":
            _persist_agent_message(
                session,
                conversation.id,
                _MANAGER_REPLY,
                citations,
                product_cards,
            )
            return AgentTurnResult(
                text=_MANAGER_REPLY,
                citations=citations,
                quote_draft_id=quote_id,
                status=conversation.status,
                quote_preview=quote_preview,
                product_cards=product_cards,
            )

        settings = get_settings()
        call_started = time.perf_counter()
        try:
            if round_index == 4 or force_synthesis:
                result = await client.complete(
                    messages,
                    TOOL_SCHEMAS,
                    tool_choice="none",
                )
                force_synthesis = False
            else:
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
            if (
                not result.content
                and evidence_found
                and not retrieval_failed
                and not empty_completion_retried
                and round_index < 4
            ):
                messages[0]["content"] += (
                    "\nThe previous completion was empty. Synthesize a concise "
                    "final answer from the retrieved evidence; do not call tools."
                )
                empty_completion_retried = True
                force_synthesis = True
                continue
            if retrieval_failed:
                answer = _RETRIEVAL_ERROR_REPLY
            elif (
                policy_question
                and not explicit_human_request
                and not policy_product_ids
                and not (
                    store_search_response
                    and store_search_response.results
                )
                and (
                    buyer_type_context is not None
                    or buyer_context_conflicting
                    or not (knowledge_query and evidence_found)
                )
            ):
                answer = _next_step_for_real_history_question(text)
                citations.clear()
            elif quote_id is not None and not factual_tool_used:
                answer = _QUOTE_DRAFT_REPLY
            elif (
                factual_evidence_missing
                or (factual_tool_used and not evidence_found)
                or (
                    not factual_tool_used
                    and _is_fact_specific_message(text)
                )
            ):
                answer = _next_step_for_real_history_question(text)
                citations.clear()
            else:
                answer = result.content or "Не удалось сформировать ответ."
            if (
                store_search_response is not None
                and store_search_response.status == "incomplete"
                and _claims_product_absence(answer)
            ):
                answer = _unverified_incomplete_store_reply(
                    store_search_response
                )
            sensitive_replies = []
            if (
                re.search(r"\bфстэк\b", text, re.IGNORECASE)
                and not _has_fstec_confirmation(evidence_payloads)
            ):
                sensitive_replies.append(
                    _unverified_fstec_reply(store_search_response)
                )
            if _is_price_request(text) and not _has_explicit_price(
                evidence_payloads,
                text,
            ):
                sensitive_replies.append(
                    _unverified_price_reply(text, store_search_response)
                )
            if sensitive_replies:
                answer = " ".join(sensitive_replies)
            answer = _sanitize_plain_answer(answer)
            _persist_agent_message(
                session,
                conversation.id,
                answer,
                citations,
                product_cards,
            )
            return AgentTurnResult(
                text=answer,
                citations=citations,
                quote_draft_id=quote_id,
                status=conversation.status,
                quote_preview=quote_preview,
                usage_model=result.model,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                product_cards=product_cards,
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
            if name in _FACTUAL_TOOLS or name in {
                "get_product_details",
                "recommend_products",
            }:
                factual_tool_used = True
            if (
                policy_question
                and name == "escalate"
                and not explicit_human_request
            ):
                logger.info("Blocked routine escalation for product-policy question")
                return _ask_for_policy_product(
                    session,
                    conversation,
                    result,
                    text,
                )
            try:
                if name == "search_store_products":
                    if store_search_response is not None:
                        try:
                            args = StoreSearchArgs.model_validate_json(arguments)
                        except (TypeError, ValueError, ValidationError):
                            tool_result, quote_value = {
                                "error": "invalid_arguments",
                            }, None
                        else:
                            tool_result = store_search_response.model_dump(
                                mode="json"
                            )
                            if (
                                not store_search_query
                                or _safe_store_search_query(args.query).casefold()
                                != store_search_query.casefold()
                            ):
                                tool_result["search_note"] = (
                                    "This turn already searched the Store using "
                                    f"'{store_search_query or 'the original query'}'. "
                                    "These are the available results; do not repeat "
                                    "the search. Use them or ask one focused question."
                                )
                            quote_value = None
                    else:
                        try:
                            args = StoreSearchArgs.model_validate_json(arguments)
                        except (TypeError, ValueError, ValidationError):
                            tool_result, quote_value = {
                                "error": "invalid_arguments",
                            }, None
                        else:
                            store_search_query = _safe_store_search_query(
                                args.query
                            )
                            if store_search_query:
                                try:
                                    store_search_response = await search_store_products(
                                        store_search_query,
                                        limit=args.limit,
                                    )
                                except (httpx.HTTPError, ValueError) as error:
                                    logger.warning(
                                        "Store product search failed: %s",
                                        type(error).__name__,
                                    )
                                    store_search_response = StoreSearchResponse(
                                        status="incomplete"
                                    )
                            else:
                                store_search_response = StoreSearchResponse(
                                    status="incomplete"
                                )
                            tool_result = store_search_response.model_dump(
                                mode="json"
                            )
                            quote_value = None
                            if (
                                store_search_response.status == "incomplete"
                                and not store_search_response.results
                            ):
                                retrieval_failed = True
                elif name == "get_product_details":
                    tool_result, quote_value = await execute_product_details_tool(
                        session,
                        arguments,
                    )
                elif name == "recommend_products":
                    raw_arguments = {}
                    try:
                        raw_arguments = json.loads(arguments)
                        product_id = raw_arguments.get("product_id")
                        buyer_type = raw_arguments.get("buyer_type")
                        device_model = raw_arguments.get("device_model")
                    except (AttributeError, json.JSONDecodeError):
                        product_id = None
                        buyer_type = None
                        device_model = None
                    if not isinstance(product_id, int) or isinstance(product_id, bool):
                        tool_result, quote_value = {"error": "invalid_arguments"}, None
                    else:
                        resolved_buyer, conflicting = _buyer_context(history, text)
                        if conflicting:
                            resolved_buyer = None
                        if buyer_type not in (
                            "individual",
                            "individual_entrepreneur",
                            "legal_entity",
                        ):
                            buyer_type = resolved_buyer
                        if not isinstance(device_model, str) or not device_model.strip():
                            device_model = _device_model_context(history, text)
                        try:
                            cards = await execute_recommend_products_tool(
                                session,
                                product_id,
                                buyer_type=buyer_type,
                                device_model=device_model,
                                limit=raw_arguments.get("limit", 3),
                            )
                        except LookupError:
                            cards = []
                        tool_result, quote_value = [
                            card.model_dump(mode="json") for card in cards
                        ], None
                else:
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

            if (
                name == "search_products"
                and _is_price_request(text)
                and not explicit_human_request
                and not _price_request_names_exact_sku(text, tool_result)
            ):
                catalog_answer = _catalog_price_answer(text, tool_result)
                if catalog_answer is not None:
                    _persist_agent_message(
                        session,
                        conversation.id,
                        catalog_answer,
                        [],
                        [],
                    )
                    return AgentTurnResult(
                        text=catalog_answer,
                        citations=[],
                        quote_draft_id=None,
                        status=conversation.status,
                        usage_model=result.model,
                        input_tokens=result.input_tokens,
                        output_tokens=result.output_tokens,
                    )
                return _ask_for_policy_product(
                    session,
                    conversation,
                    result,
                    text,
                )

            if (
                policy_question
                and not explicit_human_request
                and name == "search_products"
                and not (
                    store_search_response
                    and store_search_response.results
                )
            ):
                matches = _product_ids_from_search(tool_result, text)
                if matches:
                    policy_product_ids = matches
                    if len(matches) > 1:
                        return _clarify_product_policy(
                            session,
                            conversation,
                            matches,
                            result,
                        )
                    return await _answer_product_policy(
                        session,
                        conversation,
                        matches[0],
                        text,
                        history,
                        result,
                    )

            if (
                policy_question
                and not explicit_human_request
                and name == "get_product_details"
                and not (
                    store_search_response
                    and store_search_response.results
                )
            ):
                try:
                    detail_product_id = json.loads(arguments).get("product_id")
                except (AttributeError, json.JSONDecodeError):
                    detail_product_id = None
                if isinstance(detail_product_id, int) and not isinstance(detail_product_id, bool):
                    if not policy_product_ids or detail_product_id in policy_product_ids:
                        return await _answer_product_policy(
                            session,
                            conversation,
                            detail_product_id,
                            text,
                            history,
                            result,
                            tool_result,
                        )

            if quote_value:
                quote_id = int(quote_value)
            if isinstance(tool_result, dict) and isinstance(tool_result.get("preview"), str):
                quote_preview = tool_result["preview"]
            if isinstance(tool_result, dict) and tool_result.get("error"):
                retrieval_failed = True
            if name == "recommend_products" and isinstance(tool_result, list):
                for raw_card in tool_result:
                    card = ProductCardEvidence.model_validate(raw_card)
                    if card.product_id in seen_product_ids or len(product_cards) >= 3:
                        continue
                    product_cards.append(card)
                    seen_product_ids.add(card.product_id)
            has_citable_evidence = _has_citable_evidence(tool_result)
            if name in _FACTUAL_TOOLS:
                evidence_payloads.append(tool_result)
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
    conversation.status = "open"
    answer = (
        "Я пока не могу подтвердить точный ответ по этому вопросу. "
        "Уточните название товара или артикул и нужные параметры."
    )
    _persist_agent_message(
        session,
        conversation.id,
        answer,
        citations,
        product_cards,
    )
    return AgentTurnResult(
        text=answer,
        citations=citations,
        quote_draft_id=quote_id,
        status=conversation.status,
        quote_preview=quote_preview,
        usage_model=last_result.model if last_result else None,
        input_tokens=last_result.input_tokens if last_result else 0,
        output_tokens=last_result.output_tokens if last_result else 0,
        product_cards=product_cards,
    )

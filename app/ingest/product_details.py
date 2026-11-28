import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Literal
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app.agent.evidence import (
    BuyerEligibilityEvidence,
    ProductDetailsResult,
    ProductPageDetails,
    ProductPageFact,
    ProductStockEvidence,
    RelatedProductEvidence,
    StoreSearchEvidence,
    StoreSearchResponse,
)
from app.models import Product


logger = logging.getLogger(__name__)
_MAX_PAGE_BYTES = 2_000_000
_STORE_SEARCH_TEXT_LIMIT = 5000
_STORE_SEARCH_RESULT_LIMIT = 3
_DETAIL_FRESHNESS = timedelta(hours=24)
_BUYER_RESTRICTION_PATTERNS = (
    re.compile(
        r"доступно\s+только\s+юридическим\s+лицам\s+и\s+ип\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"only\s+legal\s+entities\s+and\s+individual\s+entrepreneurs\b",
        re.IGNORECASE,
    ),
)
_VAT_BENEFIT_PATTERN = re.compile(
    r"22\s*%\s*(?:ндс|vat)\s*(?:можно\s+вернуть|can\s+be\s+returned)\b",
    re.IGNORECASE,
)
_RELATIONSHIP_PATTERN = re.compile(
    r"совместим|аксессуар|compatible|accessor(?:y|ies)",
    re.IGNORECASE,
)
_COMPATIBILITY_HEADING_PATTERN = re.compile(
    r"совместим|compatib|подходит|supported\s+(?:models|devices)",
    re.IGNORECASE,
)
_PRODUCT_TITLE_COMPATIBILITY_PATTERN = re.compile(
    r"\b(?:для|совместим\w*\s+с|for)\s+[\w.-]+",
    re.IGNORECASE,
)
_STOCK_OUT_OF_STOCK_PATTERN = re.compile(
    r"\b(?:нет\s+в\s+наличии|отсутствует\s+на\s+складе|out\s+of\s+stock)\b",
    re.IGNORECASE,
)
_STOCK_PREORDER_PATTERN = re.compile(
    r"\b(?:под\s+заказ|ожидается\s+поступление|pre[- ]?order)\b",
    re.IGNORECASE,
)
_STOCK_IN_STOCK_PATTERN = re.compile(
    r"\b(?:в\s+наличии|in\s+stock)\b",
    re.IGNORECASE,
)
_PRICE_TEXT_PATTERN = re.compile(
    r"\d[\d\s.,]*\s*(?:₽|руб(?:\.|лей|ля)?|\b(?:rur|rub)\b)",
    re.IGNORECASE,
)


class _ProductPageParser(HTMLParser):
    _BLOCK_TAGS = {
        "article",
        "br",
        "div",
        "h1",
        "h2",
        "h3",
        "li",
        "p",
        "section",
        "td",
        "th",
        "tr",
    }
    _HEADING_TAGS = {"h1", "h2", "h3"}
    _TEXT_BLOCK_TAGS = {"li", "p", "td", "th"}
    _SKIP_TAGS = {
        "aside",
        "button",
        "footer",
        "form",
        "head",
        "iframe",
        "nav",
        "noscript",
        "script",
        "style",
        "svg",
        "title",
    }
    _VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, bool]] = []
        self._text_parts: list[str] = []
        self._heading_parts: list[str] | None = None
        self._current_heading = ""
        self._active_link: dict[str, Any] | None = None
        self._capture_stack: list[tuple[str, str, list[str]]] = []
        self.headings: list[tuple[str, str]] = []
        self.heading_blocks: list[tuple[str, str]] = []
        self.links: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attributes = dict(attrs)
        inherited_skip = self._stack[-1][1] if self._stack else False
        skip = inherited_skip or tag in self._SKIP_TAGS

        if not skip and tag in self._BLOCK_TAGS:
            self._text_parts.append("\n")
        if tag in self._VOID_TAGS:
            return

        self._stack.append((tag, skip))
        if skip:
            return

        if tag in self._HEADING_TAGS:
            self._heading_parts = []
            self._capture_stack.append((tag, self._current_heading, []))
        elif tag in self._TEXT_BLOCK_TAGS:
            self._capture_stack.append((tag, self._current_heading, []))
        if tag == "a" and attributes.get("href"):
            self._active_link = {
                "href": attributes["href"],
                "heading": self._current_heading,
                "text": [],
            }

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        index = next(
            (i for i in range(len(self._stack) - 1, -1, -1) if self._stack[i][0] == tag),
            None,
        )
        if index is None:
            return

        was_skipped = self._stack[index][1]
        del self._stack[index:]
        if was_skipped:
            return

        capture_index = next(
            (
                i
                for i in range(len(self._capture_stack) - 1, -1, -1)
                if self._capture_stack[i][0] == tag
            ),
            None,
        )
        if capture_index is not None:
            captured_tag, heading, parts = self._capture_stack.pop(capture_index)
            captured_text = _clean_text(" ".join(parts))
            if captured_tag in self._HEADING_TAGS:
                self.headings.append((captured_tag, captured_text))
            elif captured_text:
                self.heading_blocks.append((heading, captured_text))

        if tag in self._HEADING_TAGS and self._heading_parts is not None:
            self._current_heading = _clean_text(" ".join(self._heading_parts))
            self._heading_parts = None
        if tag == "a" and self._active_link is not None:
            title = _clean_text(" ".join(self._active_link["text"]))
            self.links.append(
                (
                    self._active_link["href"],
                    title,
                    self._active_link["heading"],
                )
            )
            self._active_link = None
        if tag in self._BLOCK_TAGS:
            self._text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if any(skipped for _, skipped in self._stack):
            return
        self._text_parts.append(data)
        if self._capture_stack:
            self._capture_stack[-1][2].append(data)
        if self._heading_parts is not None:
            self._heading_parts.append(data)
        if self._active_link is not None:
            self._active_link["text"].append(data)

    @property
    def text_blocks(self) -> list[str]:
        return [
            _clean_text(block)
            for block in "".join(self._text_parts).splitlines()
            if _clean_text(block)
        ]


def _clean_text(value: str) -> str:
    return " ".join(value.replace("\xa0", " ").split())


def canonical_store_product_url(url: str, base_url: str | None = None) -> str:
    parts = urlsplit(urljoin(base_url, url) if base_url else url)
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("Invalid Store product URL") from exc
    if (
        parts.scheme.lower() != "https"
        or parts.hostname is None
        or parts.hostname.lower() != "store.softline.ru"
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
        or "\\" in parts.path
        or any(ord(char) < 32 for char in parts.path)
    ):
        raise ValueError("Product URL is outside the approved Store host")
    return urlunsplit(
        ("https", "store.softline.ru", parts.path or "/", parts.query, "")
    )


def parse_product_page(
    html: str,
    source_url: str,
    checked_at: datetime,
) -> ProductPageDetails:
    canonical_source = canonical_store_product_url(source_url)
    parser = _ProductPageParser()
    parser.feed(html)
    blocks = parser.text_blocks

    buyer_text = next(
        (
            block
            for block in blocks
            if any(pattern.search(block) for pattern in _BUYER_RESTRICTION_PATTERNS)
        ),
        None,
    )
    buyer_eligibility = (
        BuyerEligibilityEvidence(
            allowed_buyer_types=["individual_entrepreneur", "legal_entity"],
            text=buyer_text[:1000],
            source_url=canonical_source,
        )
        if buyer_text
        else None
    )

    stock_block = next(
        (
            block
            for block in blocks
            if (
                _STOCK_OUT_OF_STOCK_PATTERN.search(block)
                or _STOCK_PREORDER_PATTERN.search(block)
                or _STOCK_IN_STOCK_PATTERN.search(block)
            )
        ),
        None,
    )
    stock_status: Literal["in_stock", "out_of_stock", "preorder", "unknown"]
    if stock_block is None:
        stock_status = "unknown"
    elif _STOCK_OUT_OF_STOCK_PATTERN.search(stock_block):
        stock_status = "out_of_stock"
    elif _STOCK_PREORDER_PATTERN.search(stock_block):
        stock_status = "preorder"
    else:
        stock_status = "in_stock"
    stock_evidence = ProductStockEvidence(
        status=stock_status,
        text=stock_block[:1000] if stock_block else None,
        source_url=canonical_source,
        checked_at=checked_at,
    )

    benefits: list[ProductPageFact] = []
    seen_benefits: set[str] = set()
    for block in blocks:
        if _VAT_BENEFIT_PATTERN.search(block) and block not in seen_benefits:
            benefits.append(
                ProductPageFact(text=block[:1000], source_url=canonical_source)
            )
            seen_benefits.add(block)

    compatibility: list[ProductPageFact] = []
    seen_compatibility: set[str] = set()
    for heading, block in parser.heading_blocks:
            if _COMPATIBILITY_HEADING_PATTERN.search(heading):
                fact_text = block[:1000]
                if fact_text not in seen_compatibility:
                    compatibility.append(
                        ProductPageFact(text=fact_text, source_url=canonical_source)
                    )
                    seen_compatibility.add(fact_text)
    for tag, heading in parser.headings:
            if (
                tag == "h1"
                and _PRODUCT_TITLE_COMPATIBILITY_PATTERN.search(heading)
                and heading not in seen_compatibility
            ):
                compatibility.append(
                    ProductPageFact(text=heading[:1000], source_url=canonical_source)
                )
                seen_compatibility.add(heading)

    related_products: list[RelatedProductEvidence] = []
    seen_related_urls: set[str] = set()
    for href, title, heading in parser.links:
        relationship = (
            heading
            if _RELATIONSHIP_PATTERN.search(heading)
            else title
            if _RELATIONSHIP_PATTERN.search(title)
            else None
        )
        if not relationship or not title:
            continue
        try:
            related_url = canonical_store_product_url(href, canonical_source)
        except ValueError:
            continue
        if related_url == canonical_source or related_url in seen_related_urls:
            continue
        related_products.append(
            RelatedProductEvidence(
                url=related_url,
                title=title[:500],
                relationship=relationship[:200],
                source_url=canonical_source,
                evidence_text=f"{relationship}: {title}"[:1000],
            )
        )
        seen_related_urls.add(related_url)

    return ProductPageDetails(
        source_url=canonical_source,
        checked_at=checked_at,
        buyer_eligibility=buyer_eligibility,
        benefits=benefits,
        related_products=related_products,
        stock_evidence=stock_evidence,
        compatibility=compatibility,
    )


def _utc(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


async def _fetch_product_page(
    client: httpx.AsyncClient,
    url: str,
) -> tuple[str, str]:
    current_url = canonical_store_product_url(url)
    for _ in range(6):
        async with client.stream(
            "GET",
            current_url,
            follow_redirects=False,
            headers={"Accept": "text/html,application/xhtml+xml"},
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise ValueError("Store product page redirect has no target")
                current_url = canonical_store_product_url(location, current_url)
                continue
            if 300 <= response.status_code < 400:
                raise ValueError("Store product page returned an invalid redirect")
            response.raise_for_status()
            final_url = canonical_store_product_url(str(response.url))
            content_type = (
                response.headers.get("content-type", "").split(";", 1)[0].lower()
            )
            if content_type not in {"text/html", "application/xhtml+xml"}:
                raise ValueError("Store product page is not HTML")
            content_length = response.headers.get("content-length")
            if content_length:
                try:
                    content_size = int(content_length)
                except ValueError as exc:
                    raise ValueError("Invalid Store product page size") from exc
                if content_size > _MAX_PAGE_BYTES:
                    raise ValueError("Store product page exceeds the size limit")

            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > _MAX_PAGE_BYTES:
                    raise ValueError("Store product page exceeds the size limit")
            encoding = response.encoding or "utf-8"
            return bytes(body).decode(encoding, errors="replace"), final_url
    raise ValueError("Too many Store product page redirects")


async def _search_store_products(
    client: httpx.AsyncClient,
    query: str,
    limit: int,
) -> StoreSearchResponse:
    search_url = (
        "https://store.softline.ru/search/?"
        + urlencode({"query": query})
    )
    try:
        search_html, final_search_url = await _fetch_product_page(client, search_url)
    except (httpx.HTTPError, UnicodeError, ValueError) as error:
        logger.warning("Store product search failed: %s", type(error).__name__)
        return StoreSearchResponse(status="incomplete")

    parser = _ProductPageParser()
    parser.feed(search_html)
    candidates: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    incomplete = False

    for href, title, _ in parser.links:
        parts = urlsplit(href)
        params = parse_qs(parts.query)
        if "search_request" not in params and "position" not in params:
            continue
        if (
            params.get("search_request", [""])[0].casefold() != query.casefold()
            or not params.get("position", [""])[0].isdigit()
        ):
            incomplete = True
            continue
        try:
            result_url = canonical_store_product_url(href, final_search_url)
        except ValueError:
            incomplete = True
            continue
        result_parts = urlsplit(result_url)
        result_url = urlunsplit(
            (
                result_parts.scheme,
                result_parts.netloc,
                result_parts.path,
                urlencode(
                    [
                        (key, value)
                        for key, values in params.items()
                        if key not in {"search_request", "position"}
                        for value in values
                    ]
                ),
                "",
            )
        )
        title = _clean_text(title)
        if not title:
            incomplete = True
            continue
        if result_url not in seen_urls:
            candidates.append((result_url, title))
            seen_urls.add(result_url)

    query_confirmed = any(
        query.casefold() in heading.casefold()
        for tag, heading in parser.headings
        if tag in {"h1", "h2"}
    )
    if not candidates and not query_confirmed:
        return StoreSearchResponse(status="incomplete")
    if len(candidates) > limit:
        incomplete = True

    async def fetch_product_result(
        result_url: str,
        result_title: str,
    ) -> StoreSearchEvidence | None:
        try:
            html, source_url = await _fetch_product_page(client, result_url)
        except (httpx.HTTPError, UnicodeError, ValueError) as error:
            logger.warning(
                "Store product page fetch failed for search result: %s",
                type(error).__name__,
            )
            return None

        page_parser = _ProductPageParser()
        page_parser.feed(html)
        page_title = next(
            (
                heading
                for tag, heading in page_parser.headings
                if tag == "h1" and heading
            ),
            result_title,
        )
        text_blocks = page_parser.text_blocks
        text = "\n".join(text_blocks)
        if len(text) > _STORE_SEARCH_TEXT_LIMIT:
            price_indexes = [
                index
                for index, block in enumerate(text_blocks)
                if _PRICE_TEXT_PATTERN.search(block)
            ]
            if price_indexes:
                relevant_indexes = {
                    index
                    for price_index in price_indexes
                    for index in range(
                        max(0, price_index - 4),
                        min(len(text_blocks), price_index + 2),
                    )
                }
                page_title = next(
                    (
                        heading
                        for tag, heading in page_parser.headings
                        if tag == "h1" and heading
                    ),
                    "",
                )
                selected_blocks = list(dict.fromkeys(
                    ([page_title] if page_title else [])
                    + [
                        text_blocks[index]
                        for index in sorted(relevant_indexes)
                    ]
                ))
                text = "\n".join(
                    block
                    for block in selected_blocks
                    if len(block) <= _STORE_SEARCH_TEXT_LIMIT
                )
            text = text[:_STORE_SEARCH_TEXT_LIMIT]
        if not text:
            return None
        return StoreSearchEvidence(
            title=page_title,
            source_url=source_url,
            text=text,
            checked_at=datetime.now(timezone.utc),
        )

    fetched_results = await asyncio.gather(
        *(
            fetch_product_result(result_url, result_title)
            for result_url, result_title in candidates[:limit]
        )
    )
    results = [result for result in fetched_results if result is not None]
    if len(results) != min(len(candidates), limit):
        incomplete = True

    return StoreSearchResponse(
        status="incomplete" if incomplete else "complete",
        results=results,
    )


async def search_store_products(
    query: str,
    *,
    client: httpx.AsyncClient | None = None,
    limit: int = _STORE_SEARCH_RESULT_LIMIT,
) -> StoreSearchResponse:
    query = _clean_text(query)[:500]
    result_limit = max(0, min(limit, _STORE_SEARCH_RESULT_LIMIT))
    if not query or not result_limit:
        return StoreSearchResponse(status="complete")
    if client is not None:
        return await _search_store_products(client, query, result_limit)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(10.0),
        follow_redirects=False,
    ) as owned_client:
        return await _search_store_products(owned_client, query, result_limit)


async def refresh_product_details(
    session: Session,
    product_id: int,
    *,
    force_refresh: bool = False,
    now: datetime | None = None,
    client: httpx.AsyncClient | None = None,
) -> ProductDetailsResult:
    product = session.get(Product, product_id)
    if product is None:
        raise LookupError("Unknown product")

    attributes = product.attributes if isinstance(product.attributes, dict) else {}
    cached: ProductPageDetails | None = None
    cached_value = attributes.get("page_details")
    if isinstance(cached_value, dict):
        try:
            cached = ProductPageDetails.model_validate(cached_value)
        except ValidationError:
            logger.warning("Ignoring invalid product detail cache for product %s", product_id)

    current_time = _utc(now or datetime.now(timezone.utc))
    try:
        product_url = canonical_store_product_url(product.source_url or "")
        if (
            not force_refresh
            and cached is not None
            and cached.source_url == product_url
            and timedelta(0)
            <= current_time - _utc(cached.checked_at)
            <= _DETAIL_FRESHNESS
        ):
            return ProductDetailsResult(status="fresh", details=cached)

        if client is None:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0),
                follow_redirects=False,
            ) as owned_client:
                html, final_url = await _fetch_product_page(owned_client, product_url)
        else:
            html, final_url = await _fetch_product_page(client, product_url)
        details = parse_product_page(html, final_url, now or datetime.now(timezone.utc))
    except (httpx.HTTPError, UnicodeError, ValueError) as error:
        logger.warning(
            "Product detail refresh failed for product %s: %s",
            product_id,
            type(error).__name__,
        )
        return ProductDetailsResult(
            status="stale" if cached is not None else "unavailable",
            details=cached,
        )

    product.attributes = {
        **attributes,
        "page_details": details.model_dump(mode="json"),
    }
    session.commit()
    return ProductDetailsResult(status="fresh", details=details)


class ProductDetailsArgs(BaseModel):
    product_id: int = Field(gt=0)


async def execute_product_details_tool(
    session: Session,
    arguments: str,
) -> tuple[dict[str, Any], None]:
    if not isinstance(arguments, str):
        return {"error": "invalid_arguments"}, None
    try:
        args = ProductDetailsArgs.model_validate(json.loads(arguments))
    except (json.JSONDecodeError, ValidationError):
        return {"error": "invalid_arguments"}, None

    try:
        result = await refresh_product_details(session, args.product_id)
    except LookupError:
        return {"error": "not_found"}, None
    return result.model_dump(mode="json"), None

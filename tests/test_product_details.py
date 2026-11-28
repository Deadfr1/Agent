import asyncio
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import Product


_PRODUCT_URL = "https://store.softline.ru/cactus/cs-w2120a-503722/"
_CHECKED_AT = datetime(2026, 11, 27, 12, 0, 0)


def test_product_details_module_imports_without_agent_package_cycle():
    repo_root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import app.ingest.product_details; from app.agent import run_turn; "
            "assert callable(run_turn)",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, Session(engine)


def _cached_page_details(checked_at):
    return {
        "source_url": _PRODUCT_URL,
        "checked_at": checked_at.isoformat(),
        "buyer_eligibility": {
            "allowed_buyer_types": ["individual_entrepreneur", "legal_entity"],
            "text": "Доступно только юридическим лицам и ИП",
            "source_url": _PRODUCT_URL,
        },
        "benefits": [
            {
                "text": "22% НДС можно вернуть",
                "source_url": _PRODUCT_URL,
            }
        ],
        "related_products": [],
    }


def test_parse_product_page_extracts_explicit_buyer_restriction_and_vat_benefit():
    from app.ingest.product_details import parse_product_page

    html = """
    <html><body><main>
      <h1>Картридж Cactus CS-W2120A</h1>
      <p>Доступно только юридическим лицам и ИП — не предназначено для личных нужд.</p>
      <section>
        <h2>Как получить вычет по НДС</h2>
        <p>Вернуть НДС могут только плательщики этого налога.</p>
        <strong>22% НДС можно вернуть</strong>
      </section>
    </main></body></html>
    """

    details = parse_product_page(html, _PRODUCT_URL, _CHECKED_AT)

    assert details.source_url == _PRODUCT_URL
    assert details.checked_at == _CHECKED_AT
    assert details.buyer_eligibility.allowed_buyer_types == [
        "individual_entrepreneur",
        "legal_entity",
    ]
    assert details.buyer_eligibility.text == (
        "Доступно только юридическим лицам и ИП — не предназначено для личных нужд."
    )
    assert details.buyer_eligibility.source_url == _PRODUCT_URL
    assert details.benefits[0].text == "22% НДС можно вернуть"
    assert details.benefits[0].source_url == _PRODUCT_URL


def test_parse_product_page_extracts_explicit_in_stock_status_and_text():
    from app.ingest.product_details import parse_product_page

    details = parse_product_page(
        "<html><body><p>2 043 ₽ В наличии &gt;100 шт.</p></body></html>",
        _PRODUCT_URL,
        _CHECKED_AT,
    )

    assert details.stock_evidence.status == "in_stock"
    assert details.stock_evidence.text == "2 043 ₽ В наличии >100 шт."
    assert details.stock_evidence.source_url == _PRODUCT_URL
    assert details.stock_evidence.checked_at == _CHECKED_AT


@pytest.mark.parametrize(
    ("page_text", "expected_status"),
    [
        ("Нет в наличии", "out_of_stock"),
        ("Под заказ", "preorder"),
        ("Цена по запросу", "unknown"),
    ],
)
def test_parse_product_page_distinguishes_out_of_stock_preorder_and_unknown(
    page_text, expected_status
):
    from app.ingest.product_details import parse_product_page

    details = parse_product_page(
        f"<html><body><p>{page_text}</p></body></html>",
        _PRODUCT_URL,
        _CHECKED_AT,
    )

    assert details.stock_evidence.status == expected_status


def test_parse_product_page_extracts_explicit_compatibility_evidence():
    from app.ingest.product_details import parse_product_page

    details = parse_product_page(
        """
        <html><body><main>
          <h1>Картридж Cactus CS-W2120A</h1>
          <section>
            <h2>Совместимые модели принтеров</h2>
            <p>HP Color LJ M554/M555/578</p>
          </section>
          <section>
            <h2>Доставка</h2>
            <p>Доставка по России</p>
          </section>
        </main></body></html>
        """,
        _PRODUCT_URL,
        _CHECKED_AT,
    )

    assert [fact.text for fact in details.compatibility] == [
        "HP Color LJ M554/M555/578"
    ]
    assert details.compatibility[0].source_url == _PRODUCT_URL


def test_parse_product_page_keeps_only_source_linked_product_relationships():
    from app.ingest.product_details import parse_product_page

    html = """
    <html><body><main>
      <section>
        <h2>Совместимые товары</h2>
        <a href="/hp/cartridge-compatible-123/">Картридж для HP</a>
      </section>
      <section>
        <h2>Популярные товары</h2>
        <a href="/other/unrelated-456/">Другой товар</a>
      </section>
    </main></body></html>
    """

    details = parse_product_page(html, _PRODUCT_URL, _CHECKED_AT)

    assert len(details.related_products) == 1
    related = details.related_products[0]
    assert related.url == "https://store.softline.ru/hp/cartridge-compatible-123/"
    assert related.title == "Картридж для HP"
    assert related.relationship == "Совместимые товары"
    assert related.source_url == _PRODUCT_URL
    assert related.evidence_text == "Совместимые товары: Картридж для HP"


def test_refresh_product_details_rejects_redirect_outside_store_host():
    from app.ingest.product_details import refresh_product_details

    engine, session = _session()
    cached = _cached_page_details(_CHECKED_AT - timedelta(hours=25))
    product = Product(
        source_key="redirect-product",
        title="Cactus cartridge",
        source_url=_PRODUCT_URL,
        attributes={"page_details": cached},
    )
    session.add(product)
    session.commit()
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            302,
            headers={"location": "https://attacker.example/landing"},
            request=request,
        )

    async def refresh():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await refresh_product_details(
                session,
                product.id,
                now=_CHECKED_AT,
                client=client,
            )

    result = asyncio.run(refresh())

    assert result.status == "stale"
    assert result.details.stock_evidence is None
    assert result.details.compatibility == []
    assert product.attributes["page_details"] == cached
    assert len(requests) == 1
    session.close()
    engine.dispose()


def test_refresh_product_details_fetches_and_persists_page_details():
    from app.ingest.product_details import refresh_product_details

    engine, session = _session()
    product = Product(
        source_key="fetch-product",
        title="Cactus cartridge",
        source_url=_PRODUCT_URL,
        attributes={"available": True},
    )
    session.add(product)
    session.commit()
    html = (
        "<html><body><p>Доступно только юридическим лицам и ИП</p>"
        "<p>22% НДС можно вернуть</p></body></html>"
    )

    def handle(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=html,
            request=request,
        )

    async def refresh():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await refresh_product_details(
                session,
                product.id,
                now=_CHECKED_AT,
                client=client,
            )

    result = asyncio.run(refresh())

    assert result.status == "fresh"
    assert result.details.buyer_eligibility.allowed_buyer_types == [
        "individual_entrepreneur",
        "legal_entity",
    ]
    session.refresh(product)
    assert product.attributes["page_details"] == result.details.model_dump(mode="json")
    session.close()
    engine.dispose()


def test_refresh_product_details_rejects_non_store_source_url():
    from app.ingest.product_details import refresh_product_details

    engine, session = _session()
    product = Product(
        source_key="external-product",
        title="External product",
        source_url="https://store.softline.ru.attacker.example/product",
        attributes={},
    )
    session.add(product)
    session.commit()
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, text="<html></html>", request=request)

    async def refresh():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await refresh_product_details(
                session,
                product.id,
                now=_CHECKED_AT,
                client=client,
            )

    result = asyncio.run(refresh())

    assert result.status == "unavailable"
    assert result.details is None
    assert not requests
    session.close()
    engine.dispose()


def test_refresh_product_details_rejects_oversized_response():
    from app.ingest.product_details import refresh_product_details

    engine, session = _session()
    product = Product(
        source_key="large-product",
        title="Large product page",
        source_url=_PRODUCT_URL,
        attributes={},
    )
    session.add(product)
    session.commit()
    body = "<html>" + ("x" * (2_000_001)) + "</html>"

    def handle(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=body,
            request=request,
        )

    async def refresh():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await refresh_product_details(
                session,
                product.id,
                now=_CHECKED_AT,
                client=client,
            )

    result = asyncio.run(refresh())

    assert result.status == "unavailable"
    assert result.details is None
    assert "page_details" not in product.attributes
    session.close()
    engine.dispose()


def test_refresh_product_details_uses_fresh_cache_and_preserves_stale_cache_on_error():
    from app.ingest.product_details import refresh_product_details

    engine, session = _session()
    fresh_cache = _cached_page_details(_CHECKED_AT - timedelta(hours=1))
    product = Product(
        source_key="fresh-product",
        title="Cactus cartridge",
        source_url=_PRODUCT_URL,
        attributes={"page_details": fresh_cache},
    )
    session.add(product)
    session.commit()
    requests = []

    def handle(request):
        requests.append(request)
        raise httpx.ConnectError("offline", request=request)

    async def refresh():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await refresh_product_details(
                session,
                product.id,
                now=_CHECKED_AT,
                client=client,
            )

    fresh_result = asyncio.run(refresh())
    assert fresh_result.status == "fresh"
    assert not requests

    stale_cache = _cached_page_details(_CHECKED_AT - timedelta(hours=25))
    product.attributes = {"page_details": stale_cache}
    session.commit()
    stale_result = asyncio.run(refresh())

    assert stale_result.status == "stale"
    assert stale_result.details.stock_evidence is None
    assert stale_result.details.compatibility == []
    assert product.attributes["page_details"] == stale_cache
    assert len(requests) == 1
    session.close()
    engine.dispose()


def test_force_refresh_bypasses_fresh_product_detail_cache():
    from app.ingest.product_details import refresh_product_details

    engine, session = _session()
    cached = _cached_page_details(_CHECKED_AT - timedelta(hours=1))
    product = Product(
        source_key="force-refresh-product",
        title="Cactus cartridge",
        source_url=_PRODUCT_URL,
        attributes={"page_details": cached},
    )
    session.add(product)
    session.commit()
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="<html><body><p>В наличии &gt;100 шт.</p></body></html>",
            request=request,
        )

    async def refresh():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await refresh_product_details(
                session,
                product.id,
                force_refresh=True,
                now=_CHECKED_AT,
                client=client,
            )

    result = asyncio.run(refresh())

    assert result.status == "fresh"
    assert result.details.stock_evidence.status == "in_stock"
    assert len(requests) == 1
    session.close()
    engine.dispose()


def test_failed_force_refresh_returns_stale_details():
    from app.ingest.product_details import refresh_product_details

    engine, session = _session()
    cached = {
        **_cached_page_details(_CHECKED_AT - timedelta(hours=1)),
        "stock_evidence": {
            "status": "in_stock",
            "text": "В наличии >100 шт.",
            "source_url": _PRODUCT_URL,
            "checked_at": (_CHECKED_AT - timedelta(hours=1)).isoformat(),
        },
        "compatibility": [],
    }
    product = Product(
        source_key="failed-force-refresh-product",
        title="Cactus cartridge",
        source_url=_PRODUCT_URL,
        attributes={"page_details": cached},
    )
    session.add(product)
    session.commit()
    requests = []

    def handle(request):
        requests.append(request)
        raise httpx.ConnectError("offline", request=request)

    async def refresh():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await refresh_product_details(
                session,
                product.id,
                force_refresh=True,
                now=_CHECKED_AT,
                client=client,
            )

    result = asyncio.run(refresh())

    assert result.status == "stale"
    assert result.details.stock_evidence.status == "in_stock"
    assert len(requests) == 1
    assert product.attributes["page_details"] == cached
    session.close()
    engine.dispose()


def test_refresh_product_details_returns_unavailable_without_cache_on_error():
    from app.ingest.product_details import refresh_product_details

    engine, session = _session()
    product = Product(
        source_key="unavailable-product",
        title="Cactus cartridge",
        source_url=_PRODUCT_URL,
        attributes={"available": True},
    )
    session.add(product)
    session.commit()

    def handle(request):
        raise httpx.ConnectError("offline", request=request)

    async def refresh():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await refresh_product_details(
                session,
                product.id,
                now=_CHECKED_AT,
                client=client,
            )

    result = asyncio.run(refresh())

    assert result.status == "unavailable"
    assert result.details is None
    assert "page_details" not in product.attributes
    session.close()
    engine.dispose()


def test_execute_product_details_tool_returns_fresh_evidence_without_quote():
    from app.ingest.product_details import execute_product_details_tool

    engine, session = _session()
    cached = _cached_page_details(datetime.utcnow() - timedelta(hours=1))
    product = Product(
        source_key="tool-product",
        title="Cactus cartridge",
        source_url=_PRODUCT_URL,
        attributes={"page_details": cached},
    )
    session.add(product)
    session.commit()

    result, quote_value = asyncio.run(
        execute_product_details_tool(session, json.dumps({"product_id": product.id}))
    )

    assert quote_value is None
    assert result["status"] == "fresh"
    assert result["details"]["buyer_eligibility"]["allowed_buyer_types"] == [
        "individual_entrepreneur",
        "legal_entity",
    ]
    session.close()
    engine.dispose()


def test_execute_product_details_tool_rejects_invalid_and_unknown_product_ids():
    from app.ingest.product_details import execute_product_details_tool

    engine, session = _session()

    async def execute(arguments):
        return await execute_product_details_tool(session, arguments)

    invalid, invalid_quote = asyncio.run(execute('{"product_id":0}'))
    malformed, malformed_quote = asyncio.run(execute("{"))
    missing, missing_quote = asyncio.run(execute('{"product_id":999}'))

    assert invalid == {"error": "invalid_arguments"}
    assert malformed == {"error": "invalid_arguments"}
    assert missing == {"error": "not_found"}
    assert invalid_quote is malformed_quote is missing_quote is None
    session.close()
    engine.dispose()


def _run_store_search(handler, *, query="AnyDesk", limit=3):
    from app.ingest.product_details import search_store_products

    async def search():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_store_products(query, client=client, limit=limit)

    return asyncio.run(search())


def test_search_store_products_returns_bounded_source_linked_product_text():
    requests = []
    search_html = """
    <html><body><main>
      <a href="/anydesk/anydesk/?search_request=AnyDesk&amp;position=1">AnyDesk</a>
    </main></body></html>
    """
    product_html = (
        "<html><body><nav>Navigation</nav><main><h1>AnyDesk</h1>"
        "<p>Solo is intended for entrepreneurs without employees.</p>"
        f"<p>{'A' * 6000}</p><script>tracking code</script></main></body></html>"
    )

    def handle(request):
        requests.append(request)
        if request.url.path == "/search/":
            assert request.url.params["query"] == "AnyDesk"
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=search_html,
                request=request,
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=product_html,
            request=request,
        )

    result = _run_store_search(handle)

    assert result.status == "complete"
    assert len(result.results) == 1
    evidence = result.results[0]
    assert evidence.title == "AnyDesk"
    assert evidence.source_url.startswith("https://store.softline.ru/anydesk/anydesk/")
    assert "Solo is intended for entrepreneurs without employees." in evidence.text
    assert "Navigation" not in evidence.text
    assert "tracking code" not in evidence.text
    assert len(evidence.text) <= 5000
    assert evidence.checked_at.tzinfo is not None
    assert len(requests) == 2


def test_search_store_products_fetches_result_pages_concurrently():
    active_page_requests = 0
    max_active_page_requests = 0
    search_html = """
    <html><body><main>
      <a href="/anydesk/a/?search_request=AnyDesk&amp;position=1">AnyDesk A</a>
      <a href="/anydesk/b/?search_request=AnyDesk&amp;position=2">AnyDesk B</a>
      <a href="/anydesk/c/?search_request=AnyDesk&amp;position=3">AnyDesk C</a>
    </main></body></html>
    """
    product_html = "<html><body><main><h1>AnyDesk</h1><p>License details.</p></main></body></html>"

    async def handle(request):
        nonlocal active_page_requests, max_active_page_requests
        if request.url.path == "/search/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=search_html,
                request=request,
            )
        active_page_requests += 1
        max_active_page_requests = max(
            max_active_page_requests,
            active_page_requests,
        )
        await asyncio.sleep(0.02)
        active_page_requests -= 1
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=product_html,
            request=request,
        )

    result = _run_store_search(handle, limit=3)

    assert len(result.results) == 3
    assert max_active_page_requests == 3


def test_search_store_products_keeps_prices_after_long_page_intro():
    search_html = """
    <html><body><main>
      <a href="/kaspersky/standard/?search_request=Kaspersky%20Standard&amp;position=1">
        Kaspersky Standard
      </a>
    </main></body></html>
    """
    product_html = (
        "<html><body><main><h1>Kaspersky Standard</h1>"
        f"<p>{'Catalog navigation ' * 400}</p>"
        "<p>Kaspersky Standard, лицензия на 1 год</p>"
        "<p>Электронная лицензия на 1 устройство</p>"
        "<p>SKU-1</p><p>Доставка на почту</p><p>2 242,27 ₽</p>"
        "<p>Kaspersky Standard, лицензия на 1 год</p>"
        "<p>Электронная лицензия на 3 устройства</p>"
        "<p>SKU-3</p><p>Доставка на почту</p><p>2 749 ₽</p>"
        "</main></body></html>"
    )

    def handle(request):
        body = search_html if request.url.path == "/search/" else product_html
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=body,
            request=request,
        )

    result = _run_store_search(handle, query="Kaspersky Standard")

    assert result.status == "complete"
    assert len(result.results) == 1
    assert "2 242,27 ₽" in result.results[0].text
    assert "2 749 ₽" in result.results[0].text
    assert "Электронная лицензия на 3 устройства" in result.results[0].text
    assert "лицензия на 1 год" in result.results[0].text
    assert len(result.results[0].text) <= 5000


def test_search_store_products_distinguishes_complete_empty_results():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=(
                "<html><body><main><h1>"
                "По запросу AnyDesk ничего не найдено"
                "</h1></main></body></html>"
            ),
            request=request,
        )

    result = _run_store_search(handle)

    assert result.status == "complete"
    assert result.results == []
    assert len(requests) == 1


def test_search_store_products_marks_unconfirmed_empty_page_incomplete():
    def handle(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="<html><body><main><h1>Задан пустой поисковый запрос</h1></main></body></html>",
            request=request,
        )

    result = _run_store_search(handle)

    assert result.status == "incomplete"
    assert result.results == []


def test_search_store_products_marks_request_failure_incomplete():
    def handle(request):
        raise httpx.ConnectError("offline", request=request)

    result = _run_store_search(handle)

    assert result.status == "incomplete"
    assert result.results == []


def test_search_store_products_rejects_external_result_hosts():
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path == "/search/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=(
                    '<a href="https://attacker.example/product?search_request=AnyDesk'
                    '&amp;position=1">AnyDesk</a>'
                ),
                request=request,
            )
        raise AssertionError(f"Unexpected request URL: {request.url}")

    result = _run_store_search(handle)

    assert result.status == "incomplete"
    assert result.results == []
    assert all(request.url.host == "store.softline.ru" for request in requests)


def test_search_store_products_rejects_product_redirect_outside_store():
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path == "/search/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=(
                    '<a href="/anydesk/product/?search_request=AnyDesk'
                    '&amp;position=1">AnyDesk</a>'
                ),
                request=request,
            )
        return httpx.Response(
            302,
            headers={"location": "https://attacker.example/landing"},
            request=request,
        )

    result = _run_store_search(handle)

    assert result.status == "incomplete"
    assert result.results == []
    assert all(request.url.host == "store.softline.ru" for request in requests)


def test_search_store_products_obeys_result_limit():
    requests = []
    links = "".join(
        f'<a href="/brand/product-{index}/?search_request=AnyDesk&amp;position={index}">'
        f"Product {index}</a>"
        for index in range(1, 4)
    )

    def handle(request):
        requests.append(request)
        if request.url.path == "/search/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=f"<html><body><main>{links}</main></body></html>",
                request=request,
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=f"<html><body><h1>{request.url.path}</h1></body></html>",
            request=request,
        )

    result = _run_store_search(handle, limit=2)

    assert result.status == "incomplete"
    assert len(result.results) == 2
    assert len(requests) == 3

import json
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.agent.evidence import KnowledgeEvidence, ProductEvidence
from app.db import Base
from app.models import KbChunk, Product
from app.search import ensure_search_indexes, search_knowledge, search_products


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    return engine, Session(engine)


def test_exact_sku_ranks_before_title_substring_and_returns_json_evidence():
    engine, db = _session()
    exact = Product(
        source_key="offer-exact",
        sku="SKU-EXACT",
        title="Business license",
        price=Decimal("125.50"),
        currency="RUB",
        attributes={"catalog_source": "softline_yml", "catalog_active": True},
    )
    title_match = Product(
        source_key="offer-title",
        sku="SKU-OTHER",
        title="SKU-EXACT add-on",
        attributes={"catalog_source": "softline_yml", "catalog_active": True},
    )
    db.add_all([exact, title_match])
    db.commit()

    evidence = search_products(db, "SKU-EXACT", limit=5)

    assert [item.id for item in evidence[:2]] == [exact.id, title_match.id]
    assert isinstance(evidence[0], ProductEvidence)
    assert evidence[0].price == Decimal("125.50")
    json.dumps([item.model_dump(mode="json") for item in evidence])
    db.close()
    engine.dispose()


def test_russian_knowledge_search_excludes_examples_and_returns_excerpt():
    engine, db = _session()
    factual = KbChunk(
        title="Доставка и оформление",
        source_url="https://store.softline.ru/delivery_info/example",
        text="Доставка и оформление заказа описаны в этом разделе.",
        metadata_json={
            "kind": "knowledge",
            "product_domain": "store_delivery",
            "audience": "store_customer",
        },
    )
    example = KbChunk(
        title="Пример диалога",
        source_url="masked-example://delivery.txt",
        text="Доставка и оформление заказа доступны после покупки.",
        metadata_json={"kind": "example"},
    )
    db.add_all([factual, example])
    db.commit()

    evidence = search_knowledge(db, "доставка оформление", limit=5)

    assert len(evidence) == 1
    assert isinstance(evidence[0], KnowledgeEvidence)
    assert evidence[0].chunk_id == factual.id
    assert evidence[0].excerpt in factual.text
    assert evidence[0].product_domain == "store_delivery"
    json.dumps([item.model_dump(mode="json") for item in evidence])
    db.close()
    engine.dispose()


def test_knowledge_search_can_scope_results_to_product_domain():
    engine, db = _session()
    store_policy = KbChunk(
        title="Store order payment",
        source_url="https://store.softline.ru/delivery_info/",
        text="Payment for a store order can be made by card.",
        metadata_json={
            "kind": "knowledge",
            "product_domain": "store_delivery",
            "audience": "store_customer",
        },
    )
    docs_policy = KbChunk(
        title="Subscription order payment",
        source_url="https://docs.softline.com/ru-ru/subscriptions/payment",
        text="Payment for a subscription order can be made from the client balance.",
        metadata_json={
            "kind": "knowledge",
            "product_domain": "softline_docs",
            "audience": "public_docs",
        },
    )
    db.add_all([store_policy, docs_policy])
    db.commit()

    evidence = search_knowledge(
        db, "payment order", limit=5, product_domain="store_delivery"
    )

    assert [item.chunk_id for item in evidence] == [store_policy.id]
    db.close()
    engine.dispose()


def test_scoped_knowledge_search_falls_back_to_partial_keyword_match():
    engine, db = _session()
    store_policy = KbChunk(
        title="Store order payments",
        source_url="https://store.softline.ru/delivery_info/",
        text="Available payment options include a bank card.",
        metadata_json={
            "kind": "knowledge",
            "product_domain": "store_delivery",
            "audience": "store_customer",
        },
    )
    docs_policy = KbChunk(
        title="Subscription payment methods",
        source_url="https://docs.softline.com/ru-ru/subscriptions/payment",
        text="Payment methods for subscription orders.",
        metadata_json={
            "kind": "knowledge",
            "product_domain": "softline_docs",
            "audience": "public_docs",
        },
    )
    db.add_all([store_policy, docs_policy])
    db.commit()

    evidence = search_knowledge(
        db, "payment methods", limit=5, product_domain="store_delivery"
    )

    assert [item.chunk_id for item in evidence] == [store_policy.id]
    db.close()
    engine.dispose()


def test_search_excludes_inactive_feed_rows_but_preserves_unknown_availability():
    engine, db = _session()
    inactive = Product(
        source_key="inactive-feed",
        sku="INACTIVE",
        title="Лицензия common",
        attributes={
            "catalog_source": "softline_yml",
            "catalog_active": False,
            "available": True,
        },
    )
    unavailable = Product(
        source_key="unavailable-feed",
        sku="UNAVAILABLE",
        title="Лицензия common",
        attributes={
            "catalog_source": "softline_yml",
            "catalog_active": True,
            "available": False,
        },
    )
    unknown = Product(
        source_key="external-inactive",
        sku="UNKNOWN",
        title="Лицензия common",
        attributes={"catalog_source": "softline_yml", "catalog_active": True},
    )
    db.add_all([inactive, unavailable, unknown])
    db.commit()

    evidence = search_products(db, "Лицензия", limit=5)
    by_sku = {item.sku: item for item in evidence}

    assert "INACTIVE" not in by_sku
    assert by_sku["UNAVAILABLE"].available is False
    assert by_sku["UNKNOWN"].available is None
    db.close()
    engine.dispose()


def test_search_excludes_untagged_legacy_catalog_rows():
    engine, db = _session()
    legacy = Product(
        source_key="legacy-row",
        sku="LEGACY-001",
        title="Legacy catalog license",
    )
    db.add(legacy)
    db.commit()

    assert search_products(db, "LEGACY-001", limit=5) == []
    assert search_products(db, "Legacy catalog license", limit=5) == []
    db.close()
    engine.dispose()


def test_search_results_are_capped_at_five():
    engine, db = _session()
    db.add_all(
        Product(
            source_key=f"monitor-{index}",
            sku=f"MON-{index}",
            title=f"Монитор {index}",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        for index in range(8)
    )
    db.commit()

    assert len(search_products(db, "Монитор", limit=50)) == 5
    db.close()
    engine.dispose()


def test_product_search_falls_back_to_relevant_terms_when_full_query_has_no_match():
    engine, db = _session()
    kaspersky = Product(
        source_key="kaspersky-standard-renewal",
        sku="KASPERSKY-100",
        title="Kaspersky Endpoint Security для бизнеса Стандартный на 2 года",
        attributes={"catalog_source": "softline_yml", "catalog_active": True},
    )
    db.add(kaspersky)
    db.commit()

    evidence = search_products(
        db,
        "Kaspersky Endpoint Security business 100 users 3 years",
        limit=5,
    )

    assert [item.sku for item in evidence] == ["KASPERSKY-100"]
    db.close()
    engine.dispose()

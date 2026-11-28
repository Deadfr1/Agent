import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import KbChunk, Product
from app.search import ensure_search_indexes, search_knowledge, search_products


def test_search_products_exact_sku_then_title():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        db.add_all(
            [
                Product(
                    source_key="1",
                    sku="SKU-001",
                    title="Microsoft 365 Business",
                    vendor="Microsoft",
                    attributes={"catalog_source": "softline_yml", "catalog_active": True},
                ),
                Product(
                    source_key="2",
                    sku="SKU-002",
                    title="Microsoft 365 Copilot",
                    vendor="Microsoft",
                    attributes={"catalog_source": "softline_yml", "catalog_active": True},
                ),
                Product(
                    source_key="3",
                    sku="SKU-003",
                    title="Adobe Acrobat",
                    attributes={"catalog_source": "softline_yml", "catalog_active": True},
                ),
            ]
        )
        db.commit()
        exact = search_products(db, "SKU-001", {}, 5)
        assert exact[0].sku == "SKU-001"
        russian = search_products(db, "Microsoft", {"vendor": "Microsoft"}, 5)
        assert len(russian) == 2
        assert search_products(db, "", {}, 5) == []


def test_search_knowledge_and_empty_query():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        db.add(
            KbChunk(
                title="Delivery",
                source_url="https://store.softline.ru/delivery",
                text="Delivery is confirmed after payment.",
                metadata_json={"kind": "knowledge"},
            )
        )
        db.commit()
        found = search_knowledge(db, "delivery", 5)
        assert found and found[0].source_url.endswith("/delivery")
        assert search_knowledge(db, "", 5) == []


def test_postgres_russian_full_text_search_when_configured():
    database_url = os.getenv("TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("TEST_POSTGRES_URL is not configured")

    engine = create_engine(database_url)
    try:
        Base.metadata.create_all(engine)
        ensure_search_indexes(engine)
        marker = str(uuid4())
        with Session(engine) as db:
            weak_match = KbChunk(
                title=f"Порядок {marker}",
                source_url=f"https://store.softline.ru/delivery_info/{marker}",
                text=f"Доставка заказа {marker}.",
                metadata_json={
                    "kind": "knowledge",
                    "product_domain": "store_delivery",
                },
            )
            strong_match = KbChunk(
                title=f"Доставка {marker}",
                source_url=f"https://store.softline.ru/delivery_info/{marker}/strong",
                text=f"Доставка и доставка заказа {marker}.",
                metadata_json={
                    "kind": "knowledge",
                    "product_domain": "store_delivery",
                },
            )
            docs_match = KbChunk(
                title=f"Доставка {marker} docs",
                source_url=f"https://docs.softline.com/ru-ru/delivery/{marker}",
                text=f"Доставка заказа {marker} in docs.",
                metadata_json={
                    "kind": "knowledge",
                    "product_domain": "softline_docs",
                },
            )
            db.add_all([weak_match, strong_match, docs_match])
            db.flush()

            results = search_knowledge(db, "доставка", limit=5)

            assert [item.chunk_id for item in results[:2]] == [
                strong_match.id,
                weak_match.id,
            ]
            store_results = search_knowledge(
                db,
                "доставка",
                limit=5,
                product_domain="store_delivery",
            )
            assert [item.chunk_id for item in store_results] == [
                strong_match.id,
                weak_match.id,
            ]
    finally:
        engine.dispose()

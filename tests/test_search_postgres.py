from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import KbChunk, Product
from app.search import search_knowledge, search_products


def test_search_products_exact_sku_then_title():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            [
                Product(source_key="1", sku="SKU-001", title="Microsoft 365 Business", vendor="Microsoft"),
                Product(source_key="2", sku="SKU-002", title="Microsoft 365 Copilot", vendor="Microsoft"),
                Product(source_key="3", sku="SKU-003", title="Adobe Acrobat"),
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
    with Session(engine) as db:
        db.add(
            KbChunk(
                title="Delivery",
                source_url="https://store.softline.ru/delivery",
                text="Delivery is confirmed after payment.",
            )
        )
        db.commit()
        found = search_knowledge(db, "delivery", 5)
        assert found and found[0].source_url.endswith("/delivery")
        assert search_knowledge(db, "", 5) == []

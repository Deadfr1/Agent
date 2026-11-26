from decimal import Decimal

import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import Conversation, Product, QuoteDraft
from app.quotes import create_quote_draft


def test_quote_requires_confirmation_and_calculates_exact_totals():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="quote-test", status="open")
        product = Product(
            source_key="q1",
            sku="SKU-1",
            title="Товар",
            price=Decimal("100.10"),
            currency="RUB",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.commit()

        quote = create_quote_draft(
            db,
            conversation.id,
            [(product.id, 2)],
            {"name": None},
        )
        assert quote.status == "draft"
        assert quote.subtotal == Decimal("200.20")
        assert quote.grand_total == Decimal("200.20")
        assert quote.items[0].line_total == Decimal("200.20")
        assert "requires manager input" in quote.preview_html

def test_quote_rejects_source_unavailable_product():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="unavailable-quote", status="open")
        product = Product(
            source_key="unavailable",
            sku="SKU-UNAVAILABLE",
            title="Unavailable product",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "available": False,
            },
        )
        db.add_all([conversation, product])
        db.commit()

        with pytest.raises(ValueError, match="unavailable"):
            create_quote_draft(
                db,
                conversation.id,
                [(product.id, 1)],
                {},
            )

        assert db.query(QuoteDraft).count() == 0


def test_quote_rejects_inactive_catalog_product():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="inactive-quote", status="open")
        product = Product(
            source_key="inactive",
            sku="SKU-INACTIVE",
            title="Inactive product",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": False,
            },
        )
        db.add_all([conversation, product])
        db.commit()

        with pytest.raises(LookupError, match="Unknown product"):
            create_quote_draft(
                db,
                conversation.id,
                [(product.id, 1)],
                {},
            )

        assert db.query(QuoteDraft).count() == 0

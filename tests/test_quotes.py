from decimal import Decimal

import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import Conversation, Product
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
        )
        db.add_all([conversation, product])
        db.commit()

        quote = create_quote_draft(
            db,
            conversation.id,
            [(product.id, 2)],
            {"name": None},
            confirmed=True,
        )
        assert quote.status == "draft"
        assert quote.subtotal == Decimal("200.20")
        assert quote.grand_total == Decimal("200.20")
        assert quote.items[0].line_total == Decimal("200.20")
        assert "requires manager input" in quote.preview_html

        with pytest.raises(ValueError):
            create_quote_draft(
                db,
                conversation.id,
                [(product.id, 1)],
                {},
                confirmed=False,
            )

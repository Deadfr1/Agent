from datetime import datetime
from decimal import Decimal

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.db import Base
from app.models import (
    Conversation,
    KbChunk,
    LlmUsage,
    Message,
    Product,
    QuoteDraft,
    QuoteItem,
)


def test_models_round_trip_with_relationships():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as db:
        conversation = Conversation(
            session_token="opaque-token",
            status="open",
            stage="discovery",
            state={"need": "security"},
        )
        db.add(conversation)
        db.flush()

        message = Message(
            conversation_id=conversation.id,
            role="customer",
            text="Нужен Microsoft 365",
            masked_text="Нужен Microsoft 365",
        )
        product = Product(
            source_key="ms-365-business",
            sku="CFQ7TTC0LDPB",
            title="Microsoft 365 Business",
            vendor="Microsoft",
            category="Software",
            price=Decimal("1000.00"),
            currency="RUB",
            source_url="https://store.softline.ru/product",
            attributes={"users": 1},
        )
        kb = KbChunk(
            title="Доставка",
            source_url="https://store.softline.ru/delivery",
            text="Доставка согласовывается",
        )
        quote = QuoteDraft(
            conversation_id=conversation.id,
            status="draft",
            subtotal=Decimal("2000.00"),
            vat=Decimal("400.00"),
            grand_total=Decimal("2400.00"),
            buyer_fields={"name": None},
        )
        db.add_all([message, product, kb, quote])
        db.flush()

        item = QuoteItem(
            quote_id=quote.id,
            product_id=product.id,
            sku=product.sku,
            title=product.title,
            quantity=2,
            unit_price=Decimal("1000.00"),
            line_total=Decimal("2000.00"),
        )
        usage = LlmUsage(
            conversation_id=conversation.id,
            model="test/model",
            input_tokens=10,
            output_tokens=5,
            cost=Decimal("0.00042"),
        )
        db.add_all([item, usage])
        db.commit()

        assert conversation.messages[0].role == "customer"
        assert conversation.quote_drafts[0].items[0].quantity == 2
        assert product.attributes["users"] == 1
        assert isinstance(quote.subtotal, Decimal)
        assert usage.created_at


def test_expected_tables_exist():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    names = set(inspect(engine).get_table_names())
    assert {
        "conversations",
        "messages",
        "products",
        "kb_chunks",
        "quote_drafts",
        "quote_items",
        "llm_usage",
    } <= names

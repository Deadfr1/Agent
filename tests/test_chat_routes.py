from decimal import Decimal

from fastapi.testclient import TestClient

from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import Conversation, Message, Product, QuoteDraft
from app.quotes import create_quote_draft, quote_preview_text


def test_health_and_chat_page():
    Base.metadata.create_all(engine)
    client = TestClient(app)
    assert client.get("/health").json() == {"status": "ok"}
    response = client.get("/chat")
    assert response.status_code == 200


def _pending_quote(session_token, persist_preview=True):
    with SessionLocal() as db:
        conversation = Conversation(session_token=session_token, status="open")
        product = Product(
            source_key=f"quote-{session_token}",
            sku="SKU-QUOTE",
            title="Support license",
            price=Decimal("100.00"),
            currency="RUB",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.flush()
        quote = create_quote_draft(
            db,
            conversation.id,
            [(product.id, 1)],
            {},
        )
        preview = None
        if persist_preview:
            preview = Message(
                conversation_id=conversation.id,
                role="agent",
                text=quote_preview_text(quote),
                masked_text=quote_preview_text(quote),
            )
            db.add(preview)
            db.flush()
        conversation.state = {
            "pending_quote_id": quote.id,
            "quote_preview_message_id": preview.id if preview is not None else None,
        }
        db.commit()
        return conversation.id, quote.id


def test_quote_confirmation_requires_a_persisted_preview():
    conversation_id, quote_id = _pending_quote("no-preview", persist_preview=False)
    client = TestClient(app)
    client.cookies.set("session_token", "no-preview")

    response = client.post(
        f"/api/conversations/{conversation_id}/quotes/{quote_id}/confirm"
    )

    assert response.status_code == 409


def test_quote_confirmation_is_cookie_bound_and_still_requires_manager_review():
    conversation_id, quote_id = _pending_quote("quote-owner")
    with SessionLocal() as db:
        conversation = db.get(Conversation, conversation_id)
        quote = db.get(QuoteDraft, quote_id)
        preview = db.get(Message, conversation.state["quote_preview_message_id"])
        assert preview.text == quote_preview_text(quote)
    client = TestClient(app)
    client.cookies.set("session_token", "quote-owner")

    response = client.post(
        f"/api/conversations/{conversation_id}/quotes/{quote_id}/confirm"
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "manager_review",
        "quote_draft_id": quote_id,
    }
    with SessionLocal() as db:
        conversation = db.get(Conversation, conversation_id)
        quote = db.get(QuoteDraft, quote_id)
        confirmation = (
            db.query(Message)
            .filter_by(conversation_id=conversation_id, role="customer")
            .order_by(Message.id.desc())
            .first()
        )
        assert conversation.status == "manager_review"
        assert conversation.state["confirmed_quote_id"] == quote_id
        assert quote.status == "draft"
        assert quote.reviewed_at is None
        assert confirmation.text == (
            "Подтверждаю подготовку черновика коммерческого предложения."
        )


def test_quote_confirmation_rejects_another_conversations_cookie():
    conversation_id, quote_id = _pending_quote("foreign-owner")
    client = TestClient(app)
    client.cookies.set("session_token", "different-owner")

    response = client.post(
        f"/api/conversations/{conversation_id}/quotes/{quote_id}/confirm"
    )

    assert response.status_code == 404


def test_customer_messages_include_persisted_citations():
    token = "citation-owner"
    with SessionLocal() as db:
        conversation = Conversation(session_token=token, status="open")
        db.add(conversation)
        db.flush()
        db.add(
            Message(
                conversation_id=conversation.id,
                role="agent",
                text="Условия доставки приведены в источнике.",
                citations=[{
                    "title": "Доставка",
                    "url": "https://store.softline.ru/delivery_info/",
                }],
            )
        )
        db.commit()
        conversation_id = conversation.id
    client = TestClient(app)
    client.cookies.set("session_token", token)

    response = client.get(
        f"/api/conversations/{conversation_id}/messages"
    )

    assert response.status_code == 200
    assert response.json()[0]["citations"] == [{
        "title": "Доставка",
        "url": "https://store.softline.ru/delivery_info/",
    }]

from fastapi.testclient import TestClient
from decimal import Decimal

from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import Conversation, Message, Product, QuoteDraft
from app.quotes import create_quote_draft


def test_manager_prototype_has_no_login_and_links_to_chat():
    response = TestClient(app).get("/manager")

    assert response.status_code == 200
    assert 'id="manager-login"' not in response.text
    assert 'type="password"' not in response.text
    assert 'href="/chat"' in response.text


def test_manager_page_has_inbox_and_conversation_regions():
    response = TestClient(app).get("/manager")

    assert response.status_code == 200
    assert 'id="manager-nav"' in response.text
    assert 'aria-label="Очередь разговоров"' in response.text
    assert 'id="queue-search"' in response.text
    assert 'id="queue-filter"' in response.text
    assert 'id="conversation-placeholder"' in response.text
    assert 'id="conversation-summary"' in response.text
    assert 'id="manager-details"' in response.text
    assert 'id="quote-approve"' in response.text
    assert 'id="quote-clarify"' in response.text
    assert 'src="/static/manager.js?v=6"' in response.text
    assert 'href="/static/support-ui.css?v=5"' in response.text


def test_manager_queue_includes_latest_message_preview_and_role():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        conversation = Conversation(
            session_token="manager-queue-preview",
            status="manager_review",
        )
        db.add(conversation)
        db.flush()
        db.add_all([
            Message(
                conversation_id=conversation.id,
                role="customer",
                text="Подберите лицензию для пяти сотрудников.",
            ),
            Message(
                conversation_id=conversation.id,
                role="agent",
                text="Уточню, на каких устройствах будут работать сотрудники.",
            ),
        ])
        db.commit()
        conversation_id = conversation.id

    response = TestClient(app).get("/api/manager/conversations")

    assert response.status_code == 200
    item = next(row for row in response.json() if row["id"] == conversation_id)
    assert item["latest_message_preview"] == (
        "Уточню, на каких устройствах будут работать сотрудники."
    )
    assert item["latest_message_role"] == "agent"
    assert item["latest_message_at"]


def test_manager_conversation_includes_product_cards():
    from app.models import MessageProductCard

    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        conversation = Conversation(
            session_token="manager-transcript-product-card",
            status="open",
        )
        product = Product(
            source_key="manager-transcript-product-card",
            title="Compatible toner",
            source_url="https://store.softline.ru/toner/compatible/",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.flush()
        message = Message(
            conversation_id=conversation.id,
            role="agent",
            text="Вот совместимый товар.",
            citations=[{
                "title": product.title,
                "url": product.source_url,
            }],
        )
        db.add(message)
        db.flush()
        card = {
            "product_id": product.id,
            "title": product.title,
            "source_url": product.source_url,
            "sku": None,
            "price": None,
            "currency": None,
            "available": None,
            "reason": "Совместимый товар",
            "evidence_source_url": "https://store.softline.ru/source/product/",
            "evidence_text": "Совместимый товар: Compatible toner",
        }
        db.add(
            MessageProductCard(
                message_id=message.id,
                product_id=product.id,
                position=0,
                snapshot=card,
            )
        )
        db.commit()
        conversation_id = conversation.id
        token = conversation.session_token

    client = TestClient(app)
    client.cookies.set("session_token", token)
    customer_history = client.get("/api/chat/history")
    manager_transcript = client.get(
        f"/api/manager/conversations/{conversation_id}"
    )

    assert customer_history.status_code == 200
    assert manager_transcript.status_code == 200
    assert customer_history.json()[0]["product_cards"] == [card]
    assert manager_transcript.json()["messages"][0]["product_cards"] == (
        customer_history.json()[0]["product_cards"]
    )
    assert manager_transcript.json()["messages"][0]["show_citations"] is True


def test_manager_conversation_summarizes_quote_and_price_reconciliation():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        conversation = Conversation(
            session_token="manager-summary-quote",
            status="manager_review",
        )
        product = Product(
            source_key="manager-summary-quote-product",
            sku="SKU-QUOTE",
            title="Support license",
            price=Decimal("100.00"),
            currency="RUB",
            source_url="https://store.softline.ru/support/license/",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.flush()
        quote = create_quote_draft(
            db,
            conversation.id,
            [(product.id, 1)],
            {"organization": "ООО Пример"},
        )
        product.price = Decimal("120.00")
        conversation.state = {"confirmed_quote_id": quote.id}
        db.add_all([
            Message(
                conversation_id=conversation.id,
                role="customer",
                text="Нужна лицензия для пяти удалённых сотрудников.",
            ),
            Message(
                conversation_id=conversation.id,
                role="agent",
                text="Подготовил черновик на одну лицензию; итог пока требует проверки.",
            ),
            Message(
                conversation_id=conversation.id,
                role="customer",
                text="Подтверждаю подготовку черновика коммерческого предложения.",
            ),
        ])
        db.commit()
        conversation_id = conversation.id
        quote_id = quote.id

    response = TestClient(app).get(
        f"/api/manager/conversations/{conversation_id}"
    )

    assert response.status_code == 200
    summary = response.json()["summary"]
    assert "пяти удалённых сотрудников" in summary["request"]
    assert "Support license" in summary["outcome"]
    assert "цена" in summary["next_action"].lower()
    assert response.json()["quote"]["id"] == quote_id
    assert response.json()["quote"]["print_url"].endswith(
        f"/quotes/{quote_id}/print"
    )
    assert response.json()["quote"]["items"] == [{
        "sku": "SKU-QUOTE",
        "title": "Support license",
        "quantity": 1,
        "unit_price": "100",
        "line_total": "100",
        "currency": "RUB",
        "source_url": "https://store.softline.ru/support/license/",
    }]
    assert response.json()["quote"]["grand_total"]
    assert response.json()["quote"]["buyer_fields"] == {"organization": "ООО Пример"}


def test_manager_can_review_a_confirmed_quote_without_creating_an_order():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        conversation = Conversation(
            session_token="manager-review-quote",
            status="manager_review",
        )
        product = Product(
            source_key="manager-review-quote-product",
            title="Reviewed license",
            price=Decimal("250.00"),
            currency="RUB",
            source_url="https://store.softline.ru/licenses/reviewed/",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.flush()
        quote = create_quote_draft(db, conversation.id, [(product.id, 1)], {})
        conversation.state = {"confirmed_quote_id": quote.id}
        db.commit()
        conversation_id = conversation.id
        quote_id = quote.id

    response = TestClient(app).post(
        f"/api/manager/conversations/{conversation_id}/quotes/{quote_id}/approve"
    )

    assert response.status_code == 200
    assert response.json() == {
        "status": "manager_assigned",
        "quote_status": "reviewed",
        "quote_draft_id": quote_id,
    }
    with SessionLocal() as db:
        conversation = db.get(Conversation, conversation_id)
        quote = db.get(QuoteDraft, quote_id)
        assert conversation.status == "manager_assigned"
        assert quote.status == "reviewed"
        assert quote.reviewed_at is not None
        assert db.query(Message).filter_by(
            conversation_id=conversation_id,
            role="manager",
        ).one().text == (
            "Черновик КП проверен менеджером и передан в работу. "
            "Это не является оформлением заказа."
        )


def test_manager_can_open_print_ready_quote_using_the_supplied_layout():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        conversation = Conversation(
            session_token="manager-print-quote",
            status="manager_review",
        )
        product = Product(
            source_key="manager-print-quote-product",
            sku="SKU-PRINT",
            title="Software subscription",
            price=Decimal("1234.50"),
            currency="RUB",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.flush()
        quote = create_quote_draft(
            db,
            conversation.id,
            [(product.id, 2)],
            {"organization": "ООО Пример"},
        )
        conversation.state = {"confirmed_quote_id": quote.id}
        db.commit()
        conversation_id = conversation.id
        quote_id = quote.id

    response = TestClient(app).get(
        f"/api/manager/conversations/{conversation_id}/quotes/{quote_id}/print"
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "ООО Пример" in response.text
    assert "SKU-PRINT" in response.text
    assert "Software subscription" in response.text
    assert "1234.5000" not in response.text
    assert "2469.0000" not in response.text
    assert "1234.5 RUB" in response.text
    assert "2469 RUB" in response.text
    assert "В т.ч. НДС" in response.text
    assert "Условия оплаты" in response.text
    assert "Срок поставки" in response.text
    assert "Проект КП" in response.text


def test_manager_queue_takeover_reply_and_close_without_auth():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        existing = db.query(Conversation).filter_by(session_token="manager-test").one_or_none()
        if existing is not None:
            db.delete(existing)
            db.commit()
        conversation = Conversation(session_token="manager-test", status="open")
        db.add(conversation)
        db.commit()
        conversation_id = conversation.id

    client = TestClient(app)
    queue = client.get("/api/manager/conversations")
    assert queue.status_code == 200
    assert any(item["id"] == conversation_id for item in queue.json())

    takeover = client.post(
        f"/api/manager/conversations/{conversation_id}/takeover",
    )
    assert takeover.json()["status"] == "manager_assigned"

    reply = client.post(
        f"/api/manager/conversations/{conversation_id}/messages",
        json={"text": "Test reply"},
    )
    assert reply.status_code == 200

    close = client.post(
        f"/api/manager/conversations/{conversation_id}/close",
    )
    assert close.json()["status"] == "closed"

import json
from decimal import Decimal
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import Conversation, Message, Product, QuoteDraft
from app.quotes import create_quote_draft, quote_preview_text
from app.search import ensure_search_indexes
from app.agent.evidence import (
    ProductDetailsResult,
    ProductPageDetails,
    ProductPageFact,
    ProductStockEvidence,
)


def test_chat_history_is_cookie_scoped_and_includes_product_cards():
    from app.models import MessageProductCard

    Base.metadata.create_all(engine)
    token = "chat-history-card-owner"
    with SessionLocal() as db:
        conversation = Conversation(session_token=token, status="open")
        product = Product(
            source_key=f"{token}-product",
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
                "title": "Compatible toner",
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
        message_id = message.id
        message_citations = message.citations

    client = TestClient(app)
    client.cookies.set("session_token", token)
    response = client.get("/api/chat/history")

    assert response.status_code == 200
    history = response.json()
    assert len(history) == 1
    assert history[0]["id"] == message_id
    assert history[0]["citations"] == message_citations
    assert history[0]["product_cards"] == [card]

    client.cookies.set("session_token", "different-chat-history-owner")
    assert client.get("/api/chat/history").json() == []
    assert TestClient(app).get("/api/chat/history").json() == []


def test_chat_reopens_routine_post_takeover_message_without_manager_handoff(monkeypatch):
    Base.metadata.create_all(engine)
    token = "chat-after-takeover"
    with SessionLocal() as db:
        conversation = Conversation(
            session_token=token,
            status="manager_assigned",
        )
        db.add(conversation)
        db.commit()
        conversation_id = conversation.id

    settings = SimpleNamespace(
        openrouter_api_key="test-key",
        openrouter_model="fake/model",
        openrouter_timeout=1,
        openrouter_max_output_tokens=64,
        openrouter_proxy=None,
        input_token_rate=0,
        output_token_rate=0,
        model_rate_version="test",
    )
    class Client:
        async def complete(self, messages, tools):
            return type("Result", (), {
                "content": "Уточните название позиции и нужный срок.",
                "tool_calls": [],
                "model": "fake/model",
                "input_tokens": 1,
                "output_tokens": 1,
            })()
    monkeypatch.setattr("app.routes.get_settings", lambda: settings)
    monkeypatch.setattr("app.agent.orchestrator.get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.routes.OpenRouterClient",
        lambda *args, **kwargs: Client(),
    )
    client = TestClient(app)
    client.cookies.set("session_token", token)

    response = client.post(
        "/api/chat",
        json={"text": "Я дополнительно хочу уточнить детали"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["conversation_id"] == conversation_id
    assert body["status"] == "open"
    assert "менеджер" not in body["text"].lower()
    assert body["product_cards"] == []

    with SessionLocal() as db:
        messages = db.query(Message).filter_by(
            conversation_id=conversation_id
        ).order_by(Message.id).all()
        assert [message.role for message in messages] == [
            "customer",
            "agent",
        ]


def test_chat_response_does_not_persist_unverified_product_cards(monkeypatch):
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    token = "chat-post-product-card"
    product_url = "https://store.softline.ru/cactus/cs-w2120a-503722/"
    related_url = "https://store.softline.ru/toner/compatible/"
    with SessionLocal() as db:
        conversation = Conversation(session_token=token, status="open")
        source = Product(
            source_key=f"{token}-source",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=product_url,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": {
                    "source_url": product_url,
                    "checked_at": (
                        datetime.utcnow() - timedelta(minutes=5)
                    ).isoformat(),
                    "related_products": [{
                        "url": related_url,
                        "title": "Compatible toner",
                        "relationship": "Compatible",
                        "source_url": product_url,
                        "evidence_text": "Совместимый товар: Compatible toner",
                    }],
                },
            },
        )
        related = Product(
            source_key=f"{token}-related",
            sku="TONER-1",
            title="Compatible toner",
            source_url=related_url,
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, source, related])
        db.commit()
        source_id = source.id
        related_id = related.id
        conversation_id = conversation.id

    settings = SimpleNamespace(
        openrouter_api_key="test-key",
        openrouter_model="fake/model",
        openrouter_timeout=1,
        openrouter_max_output_tokens=64,
        openrouter_proxy=None,
        input_token_rate=0,
        output_token_rate=0,
        model_rate_version="test",
    )

    class Client:
        calls = 0

        async def complete(self, messages, tools):
            self.calls += 1
            result = {
                "content": None,
                "tool_calls": [{
                    "id": "recommend-products",
                    "function": {
                        "name": "recommend_products",
                        "arguments": json.dumps({"product_id": source_id}),
                    },
                }] if self.calls == 1 else [],
                "model": "fake/model",
                "input_tokens": 1,
                "output_tokens": 1,
            }
            if self.calls > 1:
                result["content"] = "Вот совместимый тонер."
            return type("Result", (), result)()

    monkeypatch.setattr("app.routes.get_settings", lambda: settings)
    monkeypatch.setattr("app.agent.orchestrator.get_settings", lambda: settings)
    monkeypatch.setattr("app.routes.OpenRouterClient", lambda *args, **kwargs: Client())

    async def verified_refresh(session, product_id, *, force_refresh=False):
        checked_at = datetime.utcnow()
        details = ProductPageDetails(
            source_url=related_url,
            checked_at=checked_at,
            stock_evidence=ProductStockEvidence(
                status="in_stock",
                text="В наличии",
                source_url=related_url,
                checked_at=checked_at,
            ),
            compatibility=[
                ProductPageFact(
                    text="Совместим с HP M554",
                    source_url=related_url,
                )
            ],
        )
        return ProductDetailsResult(status="fresh", details=details)

    monkeypatch.setattr(
        "app.agent.tools.refresh_product_details",
        verified_refresh,
    )
    monkeypatch.setattr(
        "app.agent.orchestrator.execute_recommend_products_tool",
        lambda session, product_id, **kwargs: __import__(
            "app.agent.tools",
            fromlist=["execute_recommend_products_tool"],
        ).execute_recommend_products_tool(
            session,
            product_id,
            **kwargs,
        ),
    )
    client = TestClient(app)
    client.cookies.set("session_token", token)

    response = client.post(
        "/api/chat",
        json={"text": "Подберите совместимый товар"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["product_cards"] == []


def test_chat_page_has_standalone_header_transcript_and_composer():
    response = TestClient(app).get("/chat")

    assert response.status_code == 200
    assert '<body class="chat-page chat-page-v2">' in response.text
    assert '<header class="chat-header chat-header-v2">' in response.text
    assert 'href="/static/support-ui.css?v=5"' in response.text
    assert 'src="/static/app.js?v=5"' in response.text
    assert 'href="/manager"' in response.text
    assert 'id="messages" class="messages messages-v2" aria-live="polite"' in response.text
    assert 'id="chat-form"' in response.text
    assert "Здравствуйте" in response.text


def test_chat_page_offers_a_form_to_start_a_fresh_conversation():
    response = TestClient(app).get("/chat")

    assert response.status_code == 200
    assert 'action="/chat/new"' in response.text
    assert 'method="post"' in response.text
    assert "Новый чат" in response.text


def test_starting_a_new_chat_rotates_cookie_and_keeps_old_conversation():
    Base.metadata.create_all(engine)
    token = "new-chat-old-session"
    with SessionLocal() as db:
        old_conversation = Conversation(session_token=token, status="open")
        db.add(old_conversation)
        db.flush()
        db.add(
            Message(
                conversation_id=old_conversation.id,
                role="customer",
                text="Сохранённая переписка.",
            )
        )
        db.commit()
        old_conversation_id = old_conversation.id

    client = TestClient(app)
    client.cookies.set("session_token", token)
    response = client.post("/chat/new", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/chat"
    new_token = response.cookies.get("session_token")
    assert new_token and new_token != token
    client.cookies.clear()
    client.cookies.set("session_token", new_token)
    assert client.get("/api/chat/history").json() == []
    with SessionLocal() as db:
        old_conversation = db.get(Conversation, old_conversation_id)
        assert old_conversation is not None
        assert old_conversation.messages[0].text == "Сохранённая переписка."


def test_chat_response_exposes_product_citations_without_link_request(monkeypatch):
    from types import SimpleNamespace

    from app.agent.orchestrator import AgentTurnResult

    token = "chat-default-citations"
    citation = {
        "title": "Kaspersky Standard",
        "url": "https://store.softline.ru/kaspersky/kaspersky-standard/",
    }
    settings = SimpleNamespace(
        openrouter_api_key="test-key",
        openrouter_model="fake/model",
        openrouter_timeout=1,
        openrouter_max_output_tokens=64,
        openrouter_proxy=None,
    )
    monkeypatch.setattr("app.routes.get_settings", lambda: settings)
    monkeypatch.setattr("app.routes.OpenRouterClient", lambda *args, **kwargs: object())

    async def fake_run_turn(db, conversation_id, *args, **kwargs):
        db.add(Message(
            conversation_id=conversation_id,
            role="agent",
            text="Нашёл карточку Kaspersky Standard.",
            citations=[citation],
        ))
        db.commit()
        return AgentTurnResult(
            text="Нашёл карточку Kaspersky Standard.",
            citations=[citation],
            quote_draft_id=None,
            status="open",
        )

    monkeypatch.setattr("app.routes.run_turn", fake_run_turn)
    client = TestClient(app)
    client.cookies.set("session_token", token)

    response = client.post("/api/chat", json={"text": "Какая цена Kaspersky Standard?"})

    assert response.status_code == 200
    assert response.json()["show_citations"] is True
    history = client.get("/api/chat/history").json()
    assert history[0]["show_citations"] is True


def test_chat_template_exposes_accessible_product_carousel_region():
    response = TestClient(app).get("/chat")

    assert response.status_code == 200
    assert 'role="region"' in response.text
    assert 'aria-label="Рекомендованные товары"' in response.text
    assert 'id="quick-actions"' in response.text
    assert 'id="chat-form"' in response.text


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


def test_chat_history_shows_quote_details_after_the_assistant_answer():
    conversation_id, quote_id = _pending_quote("quote-history-details")
    client = TestClient(app)
    client.cookies.set("session_token", "quote-history-details")
    with SessionLocal() as db:
        preview_id = db.get(Conversation, conversation_id).state[
            "quote_preview_message_id"
        ]

    in_progress = client.get("/api/chat/history")
    assert in_progress.status_code == 200
    assert all(message["id"] != preview_id for message in in_progress.json())

    answer_text = "Подготовил черновик. Проверьте сумму и позиции."
    with SessionLocal() as db:
        answer = Message(
            conversation_id=conversation_id,
            role="agent",
            text=answer_text,
            masked_text=answer_text,
        )
        db.add(answer)
        db.commit()
        answer_id = answer.id

    response = client.get("/api/chat/history")

    assert response.status_code == 200
    answer = next(
        message for message in response.json()
        if message["id"] == answer_id
    )
    assert all(message["id"] != preview_id for message in response.json())
    assert answer["text"] == answer_text
    assert answer["quote_details"]["id"] == quote_id
    assert answer["quote_details"]["conversation_id"] == conversation_id
    assert answer["quote_details"]["status"] == "pending"
    assert answer["quote_details"]["items"][0]["title"] == "Support license"
    assert answer["quote_details"]["grand_total"] == "100"


def test_chat_history_shows_when_a_manager_has_reviewed_a_quote():
    conversation_id, quote_id = _pending_quote("reviewed-quote-history")
    client = TestClient(app)
    client.cookies.set("session_token", "reviewed-quote-history")

    confirmed = client.post(
        f"/api/conversations/{conversation_id}/quotes/{quote_id}/confirm"
    )
    assert confirmed.status_code == 200
    with SessionLocal() as db:
        db.add(Message(
            conversation_id=conversation_id,
            role="agent",
            text="Ответ после подтверждения.",
            masked_text="Ответ после подтверждения.",
        ))
        db.commit()
    reviewed = client.post(
        f"/api/manager/conversations/{conversation_id}/quotes/{quote_id}/approve"
    )
    assert reviewed.status_code == 200
    history = client.get("/api/chat/history")

    assert history.status_code == 200
    answer = next(
        message for message in history.json()
        if message.get("quote_details", {}).get("id") == quote_id
    )
    assert answer["quote_details"]["status"] == "reviewed"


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
        assert conversation.state["quote_preview_message_id"] == preview.id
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

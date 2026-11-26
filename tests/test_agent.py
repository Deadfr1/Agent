import asyncio
import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.agent.orchestrator import run_turn
from app.agent.tools import TOOL_SCHEMAS, execute_tool
from app.db import Base
from app.models import Conversation, KbChunk, Message, Product, QuoteDraft
from app.search import ensure_search_indexes


class FakeClient:
    def __init__(self):
        self.calls = 0

    async def complete(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            return type("Result", (), {
                "content": None,
                "tool_calls": [{"id": "1", "function": {
                    "name": "search_products",
                    "arguments": '{"query":"Microsoft","filters":{},"limit":5}',
                }}],
                "model": "fake/model",
                "input_tokens": 20,
                "output_tokens": 10,
            })()
        return type("Result", (), {
            "content": "Найден Microsoft 365.",
            "tool_calls": [],
            "model": "fake/model",
            "input_tokens": 5,
            "output_tokens": 3,
        })()


def test_agent_search_loop_persists_masked_message():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="agent-test", status="open")
        db.add_all([
            conversation,
            Product(
                source_key="m1",
                sku="MS365",
                title="Microsoft 365",
                vendor="Microsoft",
                source_url="https://store.softline.ru/catalog/microsoft-365",
                attributes={"catalog_source": "softline_yml", "catalog_active": True},
            ),
        ])
        db.commit()

        result = asyncio.run(run_turn(
            db,
            conversation.id,
            "Нужен Microsoft 365, моя почта user@example.ru",
            FakeClient(),
        ))
        assert result.text == "Найден Microsoft 365."
        assert result.citations == [{
            "title": "Microsoft 365",
            "url": "https://store.softline.ru/catalog/microsoft-365",
        }]
        assert db.get(Conversation, conversation.id).status == "open"


class MultiToolClient:
    def __init__(self):
        self.calls = []

    async def complete(self, messages, tools):
        self.calls.append(messages)
        if len(self.calls) == 1:
            return type("Result", (), {
                "content": None,
                "tool_calls": [
                    {"id": "product-call", "function": {
                        "name": "search_products",
                        "arguments": '{"query":"Microsoft","filters":{},"limit":5}',
                    }},
                    {"id": "knowledge-call", "function": {
                        "name": "search_knowledge",
                        "arguments": '{"query":"доставка","limit":5}',
                    }},
                ],
                "model": "fake/model",
                "input_tokens": 20,
                "output_tokens": 10,
            })()
        return type("Result", (), {
            "content": "Найден Microsoft 365. Условия доставки приведены в источнике.",
            "tool_calls": [],
            "model": "fake/model",
            "input_tokens": 5,
            "output_tokens": 3,
        })()


def test_agent_processes_every_tool_call_and_persists_deduplicated_citations():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="multi-tool", status="open")
        source_url = "https://docs.softline.com/ru-ru/support/"
        db.add_all(
            [
                conversation,
                Product(
                    source_key="multi-tool-product",
                    sku="MS365",
                    title="Microsoft 365",
                    source_url=source_url,
                    attributes={"catalog_source": "softline_yml", "catalog_active": True},
                ),
                Product(
                    source_key="unsafe-source",
                    sku="MS365-UNSAFE",
                    title="Microsoft 365 extra",
                    source_url="https://evil.example/product",
                    attributes={"catalog_source": "softline_yml", "catalog_active": True},
                ),
                KbChunk(
                    title="Условия: доставка",
                    source_url=source_url,
                    text="Информация: доставка, условия и сроки оформления заказа.",
                    metadata_json={"kind": "knowledge"},
                ),
            ]
        )
        db.commit()
        client = MultiToolClient()

        result = asyncio.run(
            run_turn(db, conversation.id, "Нужен Microsoft 365 и доставка", client)
        )

        tool_messages = [
            item for item in client.calls[1] if item["role"] == "tool"
        ]
        assert len(tool_messages) == 2
        product_output, knowledge_output = [
            json.loads(item["content"]) for item in tool_messages
        ]
        assert product_output[0]["sku"] == "MS365"
        assert knowledge_output[0]["source_url"] == source_url
        assert result.citations == [{"title": "Microsoft 365", "url": source_url}]
        agent_message = (
            db.query(Message)
            .filter_by(conversation_id=conversation.id, role="agent")
            .one()
        )
        assert agent_message.citations == result.citations
        assert client.calls[0][0]["role"] == "system"
        assert "only source" in client.calls[0][0]["content"].lower()


class UnsupportedAnswerClient:
    def __init__(self, tool_name="search_knowledge"):
        self.calls = []
        self.tool_name = tool_name

    async def complete(self, messages, tools):
        self.calls.append(messages)
        if len(self.calls) == 1:
            return type("Result", (), {
                "content": None,
                "tool_calls": [{"id": "empty-search", "function": {
                    "name": self.tool_name,
                    "arguments": '{"query":"неизвестный вопрос","limit":5}',
                }}],
                "model": "fake/model",
                "input_tokens": 10,
                "output_tokens": 4,
            })()
        return type("Result", (), {
            "content": "Обещаю доставку завтра.",
            "tool_calls": [],
            "model": "fake/model",
            "input_tokens": 5,
            "output_tokens": 3,
        })()


def test_agent_replaces_unsupported_factual_answer_with_safe_clarification():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="no-evidence", status="open")
        db.add(conversation)
        db.commit()
        client = UnsupportedAnswerClient()

        result = asyncio.run(
            run_turn(db, conversation.id, "Когда доставят?", client)
        )

        tool_message = next(
            item for item in client.calls[1] if item["role"] == "tool"
        )
        assert json.loads(tool_message["content"]) == {
            "status": "no_evidence",
            "results": [],
        }
        assert "завтра" not in result.text.lower()
        assert result.citations == []


def test_agent_requires_factual_retrieval_before_accepting_an_answer():
    class NoToolClient:
        async def complete(self, messages, tools):
            return type("Result", (), {
                "content": "Доставка будет завтра.",
                "tool_calls": [],
                "model": "fake/model",
                "input_tokens": 5,
                "output_tokens": 3,
            })()

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="no-tool-answer", status="open")
        db.add(conversation)
        db.commit()

        result = asyncio.run(
            run_turn(db, conversation.id, "Когда доставка?", NoToolClient())
        )

        assert result.text == (
            "Не нашёл подтверждённых сведений в актуальной базе. Уточните, "
            "пожалуйста, какой именно продукт или условие вас интересует, "
            "либо я передам вопрос менеджеру."
        )
        assert result.citations == []


def test_agent_rejects_answer_when_any_factual_search_has_no_evidence():
    class ProductAndEmptyKnowledgeClient:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools):
            self.calls += 1
            if self.calls == 1:
                return type("Result", (), {
                    "content": None,
                    "tool_calls": [
                        {"id": "product", "function": {
                            "name": "search_products",
                            "arguments": '{"query":"Microsoft","filters":{},"limit":5}',
                        }},
                        {"id": "knowledge", "function": {
                            "name": "search_knowledge",
                            "arguments": '{"query":"доставка","limit":5}',
                        }},
                    ],
                    "model": "fake/model",
                    "input_tokens": 10,
                    "output_tokens": 4,
                })()
            return type("Result", (), {
                "content": "Microsoft 365 доступен, доставка будет завтра.",
                "tool_calls": [],
                "model": "fake/model",
                "input_tokens": 5,
                "output_tokens": 3,
            })()

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="partial-evidence", status="open")
        db.add_all([
            conversation,
            Product(
                source_key="partial-evidence-product",
                sku="MS365",
                title="Microsoft 365",
                source_url="https://store.softline.ru/catalog/microsoft-365",
                attributes={"catalog_source": "softline_yml", "catalog_active": True},
            ),
        ])
        db.commit()

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Нужен Microsoft 365 и информация о доставке",
                ProductAndEmptyKnowledgeClient(),
            )
        )

        assert "завтра" not in result.text.lower()
        assert result.citations == []


def test_agent_uses_safe_acknowledgment_after_quote_draft():
    class QuoteOnlyClient:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools):
            self.calls += 1
            if self.calls == 1:
                return type("Result", (), {
                    "content": None,
                    "tool_calls": [{"id": "quote", "function": {
                        "name": "create_quote_draft",
                        "arguments": '{"items":[{"product_id":1,"quantity":1}],"buyer_fields":{}}',
                    }}],
                    "model": "fake/model",
                    "input_tokens": 10,
                    "output_tokens": 4,
                })()
            return type("Result", (), {
                "content": "Доставка будет завтра.",
                "tool_calls": [],
                "model": "fake/model",
                "input_tokens": 5,
                "output_tokens": 3,
            })()

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="quote-ack", status="open")
        db.add_all([
            conversation,
            Product(
                source_key="quote-ack-product",
                sku="SKU-1",
                title="License",
                attributes={"catalog_source": "softline_yml", "catalog_active": True},
            ),
        ])
        db.commit()

        result = asyncio.run(
            run_turn(db, conversation.id, "Подготовьте черновик", QuoteOnlyClient())
        )

        assert result.text == (
            "Черновик подготовлен и ожидает подтверждения; окончательные "
            "условия проверит менеджер."
        )
        assert "License" in result.quote_preview


def test_agent_reports_retrieval_errors_without_unsupported_claims(monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    import app.agent.orchestrator as orchestrator

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="retrieval-error", status="open")
        db.add(conversation)
        db.commit()

        def fail_retrieval(*args, **kwargs):
            raise SQLAlchemyError("database unavailable")

        monkeypatch.setattr(orchestrator, "execute_tool", fail_retrieval)
        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Какие условия доставки?",
                UnsupportedAnswerClient(),
            )
        )

        assert "завтра" not in result.text.lower()
        assert result.citations == []


def test_agent_invalid_tool_cannot_be_followed_by_an_unsupported_claim():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="invalid-tool", status="open")
        db.add(conversation)
        db.commit()
        client = UnsupportedAnswerClient(tool_name="unknown_tool")

        result = asyncio.run(
            run_turn(db, conversation.id, "Какие условия?", client)
        )

        assert "завтра" not in result.text.lower()
        assert result.status == "manager_review"


def test_model_confirmation_flag_only_creates_a_pending_quote_preview():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="quote-tool", status="open")
        product = Product(
            source_key="quote-tool-product",
            sku="SKU-1",
            title="Support license",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.commit()
        quote_schema = next(
            item["function"]["parameters"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "create_quote_draft"
        )

        result, quote_id = execute_tool(
            db,
            conversation,
            "create_quote_draft",
            json.dumps({
                "items": [{"product_id": product.id, "quantity": 1}],
                "confirmed": True,
            }),
        )

        quote = db.get(QuoteDraft, int(quote_id))
        db.refresh(conversation)
        preview = (
            db.query(Message)
            .filter_by(conversation_id=conversation.id, role="agent")
            .one()
        )
        assert "confirmed" not in quote_schema["properties"]
        assert result["quote_draft_id"] == quote.id
        assert quote.status == "draft"
        assert conversation.status == "open"
        assert conversation.state["pending_quote_id"] == quote.id
        assert conversation.state["quote_preview_message_id"] == preview.id
        assert result["preview"] == preview.text
        assert "Support license" in preview.text


def test_product_tools_return_typed_fields_and_hide_inactive_catalog_rows():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="product-evidence", status="open")
        active = Product(
            source_key="active-product",
            sku="SKU-ACTIVE",
            title="Active license",
            category="Software",
            source_url="https://store.softline.ru/catalog/active",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "available": False,
            },
        )
        inactive = Product(
            source_key="inactive-product",
            sku="SKU-INACTIVE",
            title="Inactive license",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": False,
            },
        )
        db.add_all([conversation, active, inactive])
        db.commit()

        evidence, _ = execute_tool(
            db,
            conversation,
            "get_product",
            json.dumps({"product_id": active.id}),
        )
        comparison, _ = execute_tool(
            db,
            conversation,
            "compare_products",
            json.dumps({"product_ids": [active.id]}),
        )
        hidden, _ = execute_tool(
            db,
            conversation,
            "get_product",
            json.dumps({"product_id": inactive.id}),
        )

        assert evidence["category"] == "Software"
        assert evidence["available"] is False
        assert isinstance(evidence["imported_at"], str)
        assert comparison[0] == evidence
        assert hidden == {"error": "not_found"}

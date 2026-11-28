import asyncio
import json
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import app.agent.tools as agent_tools
import app.agent.orchestrator as orchestrator
from app.agent.evidence import (
    BuyerEligibilityEvidence,
    ProductDetailsResult,
    ProductPageDetails,
    ProductPageFact,
    ProductStockEvidence,
    StoreSearchEvidence,
    StoreSearchResponse,
)
from app.agent.orchestrator import run_turn
from app.agent.tools import TOOL_SCHEMAS, execute_tool
from app.db import Base
from app.models import Conversation, KbChunk, Message, Product, QuoteDraft
from app.search import ensure_search_indexes


_PRODUCT_URL = "https://store.softline.ru/cactus/cs-w2120a-503722/"


def _cached_product_details(related_products=None):
    return {
        "source_url": _PRODUCT_URL,
        "checked_at": (datetime.utcnow() - timedelta(hours=1)).isoformat(),
        "buyer_eligibility": {
            "allowed_buyer_types": ["individual_entrepreneur", "legal_entity"],
            "text": "Доступно только юридическим лицам и ИП",
            "source_url": _PRODUCT_URL,
        },
        "benefits": [
            {
                "text": "22% НДС можно вернуть",
                "source_url": _PRODUCT_URL,
            }
        ],
        "related_products": related_products or [],
    }


def _tool_call(name, arguments):
    return {
        "id": f"{name}-call",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments, ensure_ascii=False),
        },
    }


class ScriptedToolClient:
    def __init__(self, tool_rounds, answer):
        self.tool_rounds = tool_rounds
        self.answer = answer
        self.calls = []
        self.schemas = []
        self.tools_by_call = []
        self.tool_choices_by_call = []

    async def complete(self, messages, tools, tool_choice=None):
        self.calls.append(messages)
        self.schemas = tools
        self.tools_by_call.append(tools)
        self.tool_choices_by_call.append(tool_choice)
        if len(self.calls) <= len(self.tool_rounds):
            return type("Result", (), {
                "content": None,
                "tool_calls": self.tool_rounds[len(self.calls) - 1],
                "model": "fake/model",
                "input_tokens": 1,
                "output_tokens": 1,
            })()
        return type("Result", (), {
            "content": self.answer,
            "tool_calls": [],
            "model": "fake/model",
            "input_tokens": 1,
            "output_tokens": 1,
        })()


def test_agent_reserves_a_tool_free_call_to_summarize_retrieved_evidence():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="final-synthesis-call",
            status="open",
        )
        product = Product(
            source_key="final-synthesis-product",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([conversation, product])
        db.commit()
        answer = (
            "По проверенной карточке это расходный материал для принтера. "
            "Уточните модель устройства, чтобы проверить совместимость."
        )
        client = ScriptedToolClient(
            [
                [_tool_call("get_product_details", {"product_id": product.id})]
                for _ in range(4)
            ],
            answer,
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Опишите CS-W2120A.",
                client,
            )
        )

        assert result.text == answer
        assert len(client.calls) == 5
        assert client.tools_by_call[-1]
        assert client.tool_choices_by_call[-1] == "none"


def test_agent_retries_an_empty_completion_when_retrieval_found_evidence():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="retry-empty-evidence-answer",
            status="open",
        )
        product = Product(
            source_key="retry-empty-evidence-product",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([conversation, product])
        db.commit()
        answer = "Для проверки совместимости уточните модель принтера."

        class EmptyThenAnswerClient:
            def __init__(self):
                self.calls = []
                self.tool_choices = []

            async def complete(self, messages, tools, tool_choice=None):
                self.calls.append(messages)
                self.tool_choices.append(tool_choice)
                if len(self.calls) == 1:
                    return type("Result", (), {
                        "content": None,
                        "tool_calls": [
                            _tool_call(
                                "get_product_details",
                                {"product_id": product.id},
                            )
                        ],
                        "model": "fake/model",
                        "input_tokens": 1,
                        "output_tokens": 1,
                    })()
                if len(self.calls) == 2:
                    return type("Result", (), {
                        "content": None,
                        "tool_calls": [],
                        "model": "fake/model",
                        "input_tokens": 1,
                        "output_tokens": 0,
                    })()
                return type("Result", (), {
                    "content": answer,
                    "tool_calls": [],
                    "model": "fake/model",
                    "input_tokens": 1,
                    "output_tokens": 1,
                })()

        client = EmptyThenAnswerClient()
        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Опишите CS-W2120A.",
                client,
            )
        )

        assert result.text == answer
        assert len(client.calls) == 3
        assert client.tool_choices[-1] == "none"


def _product_detail_rounds(product_id):
    return [
        [
            _tool_call(
                "search_products",
                {"query": "CS-W2120A", "filters": {}, "limit": 5},
            )
        ],
        [_tool_call("get_product_details", {"product_id": product_id})],
    ]


def _recommendation_page(
    url,
    *,
    stock_status="in_stock",
    compatibility=(),
    allowed_buyer_types=None,
    checked_at=None,
):
    checked_at = checked_at or datetime.utcnow()
    return ProductPageDetails(
        source_url=url,
        checked_at=checked_at,
        stock_evidence=ProductStockEvidence(
            status=stock_status,
            text=f"Stock status: {stock_status}",
            source_url=url,
            checked_at=checked_at,
        ) if stock_status is not None else None,
        compatibility=[
            ProductPageFact(text=fact, source_url=url)
            for fact in compatibility
        ],
        buyer_eligibility=BuyerEligibilityEvidence(
            allowed_buyer_types=allowed_buyer_types,
            text="Buyer restriction",
            source_url=url,
        ) if allowed_buyer_types is not None else None,
    )


def _recommendation_catalog(relationships, *, source_compatibility=()):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    db = Session(engine)
    source_url = _PRODUCT_URL
    source = Product(
        source_key="source-cartridge",
        sku="CS-W2120A",
        title="Cactus source cartridge",
        source_url=source_url,
        attributes={
            "catalog_source": "softline_yml",
            "catalog_active": True,
            "page_details": {
                **_cached_product_details(relationships),
                "compatibility": [
                    {"text": fact, "source_url": source_url}
                    for fact in source_compatibility
                ],
            },
        },
    )
    candidates = []
    for index, relationship in enumerate(relationships, start=1):
        url = relationship["url"]
        candidates.append(Product(
            source_key=f"candidate-{index}",
            sku=f"CANDIDATE-{index}",
            title=relationship.get("title", f"Candidate {index}"),
            source_url=url,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "available": True,
            },
        ))
    db.add_all([source, *candidates])
    db.commit()
    return engine, db, source, candidates


def _recommendation_relationship(url, *, title="Compatible replacement", relationship="Совместимые товары"):
    return {
        "url": url,
        "title": title,
        "relationship": relationship,
        "source_url": _PRODUCT_URL,
        "evidence_text": f"{relationship}: {title}",
    }


def _mock_recommendation_refresh(monkeypatch, pages, *, statuses=None):
    calls = []

    async def refresh(session, product_id, *, force_refresh=False):
        calls.append((product_id, force_refresh))
        return ProductDetailsResult(
            status=(statuses or {}).get(product_id, "fresh"),
            details=pages.get(product_id),
        )

    monkeypatch.setattr(
        agent_tools, "refresh_product_details", refresh, raising=False
    )
    return calls


def _run_recommendation(session, product_id, *, buyer_type=None, device_model=None):
    execute = getattr(agent_tools, "execute_recommend_products_tool", None)
    assert callable(execute), "recommendation helper should verify candidates asynchronously"
    return asyncio.run(execute(
        session,
        product_id,
        buyer_type=buyer_type,
        device_model=device_model,
    ))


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
        system_prompt = " ".join(client.calls[0][0]["content"].lower().split())
        assert "only source" in system_prompt
        assert "same language as the customer's latest message" in system_prompt
        assert "lead with the direct answer" in system_prompt
        assert "ordinary answers to 2-4 short sentences" in system_prompt
        assert "about 60-100 words" in system_prompt
        assert "one focused question at most" in system_prompt
        assert "not stock on hand" in system_prompt
        assert "never say it can be ordered or purchased based on this flag alone" in system_prompt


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
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="no-tool-answer", status="open")
        db.add(conversation)
        db.commit()

        result = asyncio.run(
            run_turn(db, conversation.id, "Когда доставка?", NoToolClient())
        )

        assert "не нашёл подтверждённых сведений" in result.text.lower()
        assert "товар" in result.text.lower()
        assert "регион" in result.text.lower()
        assert result.citations == []


def test_agent_never_derives_total_price_or_term_from_catalog_search():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="price-never-derive",
            status="open",
        )
        db.add_all([
            conversation,
            Product(
                source_key="kes-2year",
                sku="KL4863LAQDR",
                title="Kaspersky Endpoint Security для бизнеса, продление на 2 года",
                price=Decimal("326025"),
                currency="RUB",
                source_url="https://store.softline.ru/kaspersky/kl4863laqdr-4946/",
                attributes={
                    "catalog_source": "softline_yml",
                    "catalog_active": True,
                    "available": True,
                },
            ),
        ])
        db.commit()
        client = ScriptedToolClient(
            [[_tool_call(
                "search_products",
                {
                    "query": "Kaspersky Endpoint Security",
                    "filters": {},
                    "limit": 5,
                },
            )]],
            "Общая стоимость составляет 326025 рублей на 3 года.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Сколько стоит лицензия Kaspersky Endpoint Security "
                "для 100 пользователей на 3 года?",
                client,
            )
        )

        assert "3" in result.text
        assert "100" in result.text
        assert "подтверждённой цены" in result.text.lower()
        assert "менеджер" not in result.text.lower()
        assert "326025" not in result.text
        assert "подскажите" in result.text.lower()
        assert result.product_cards == []


def test_kaspersky_price_request_checks_catalog_without_waiting_for_model_tool_call(
    monkeypatch,
):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    async def empty_store_search(query, *, client=None, limit=3):
        return StoreSearchResponse(status="complete", results=[])

    monkeypatch.setattr(
        orchestrator,
        "search_store_products",
        empty_store_search,
        raising=False,
    )
    with Session(engine) as db:
        conversation = Conversation(
            session_token="kaspersky-price-without-tool",
            status="open",
        )
        db.add_all([
            conversation,
            Product(
                source_key="kes-price-2year",
                sku="KL4863LAQDR",
                title="Kaspersky Endpoint Security для бизнеса, продление на 2 года",
                price=Decimal("326025"),
                currency="RUB",
                source_url="https://store.softline.ru/kaspersky/kl4863laqdr-4946/",
                attributes={
                    "catalog_source": "softline_yml",
                    "catalog_active": True,
                },
            ),
        ])
        db.commit()
        client = ScriptedToolClient(
            [],
            "Цена составляет 326025 рублей для 100 пользователей на 3 года.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Сколько стоит Kaspersky Endpoint Security для 100 пользователей на 3 года?",
                client,
            )
        )

        assert "новая лицензия или продление" in result.text.lower()
        assert "326025" not in result.text
        assert client.calls == []


def test_plain_answer_sanitizes_markdown_and_links():
    raw = (
        "Подойдет эта [альтернатива](https://store.softline.ru/test/). "
        "**Цена:** 1990 ₽.\n- Проверьте наличие"
    )

    answer = orchestrator._sanitize_plain_answer(raw)

    assert "[" not in answer
    assert "](" not in answer
    assert "https://" not in answer
    assert "**" not in answer
    assert "\n- " not in answer
    assert "альтернатива" in answer


def test_kaspersky_100_nodes_3_year_answer_uses_available_catalog_terms():
    tool_result = [
        {
            "sku": "KL4863LAQDR",
            "title": (
                "Kaspersky Endpoint Security для бизнеса Стандартный "
                "продление на 2 года. Количество узлов от 50 до 99"
            ),
            "price": "163012.50",
            "currency": "RUR",
            "source_url": "https://store.softline.ru/kaspersky/kl4863laqdr-4946/",
        }
    ]

    answer = orchestrator._catalog_price_answer(
        "Сколько стоит лицензия Kaspersky Endpoint Security "
        "для бизнеса для 100 пользователей на 3 года?",
        tool_result,
    )

    assert "100 пользователей" in answer.lower()
    assert "3 года" in answer.lower()
    assert "новая лицензия или продление" in answer.lower()
    assert "количество и срок" not in answer.lower()
    assert "менеджер" not in answer.lower()
    assert "163012" not in answer


def test_kaspersky_price_followup_asks_only_for_missing_configuration():
    answer = orchestrator._catalog_price_answer(
        "Сколько стоит Kaspersky Endpoint Security для 100 пользователей?",
        [],
    )

    assert "срок лицензии" in answer.lower()
    assert "новая лицензия или продление" in answer.lower()
    assert "количество пользователей" not in answer.lower()
    assert "100 пользователей" in answer.lower()


def test_kaspersky_price_answer_repeats_the_requested_license_term():
    answer = orchestrator._catalog_price_answer(
        "Сколько стоит Kaspersky Endpoint Security для 100 пользователей на 2 года?",
        [{
            "sku": "KL4863LAQDR",
            "title": "Kaspersky Endpoint Security, продление на 1 год",
            "price": "163012.50",
        }],
    )

    assert "100 пользователей на 2 года" in answer.lower()
    assert "3 года" not in answer.lower()


def test_links_are_added_only_for_explicit_link_request():
    assert orchestrator._is_link_requested("Покажите ссылку на товар")
    assert orchestrator._is_link_requested("Пришлите ссылку")
    assert not orchestrator._is_link_requested("Подойдет ли этот картридж?")


def test_retrieval_limit_keeps_conversation_open_without_manager_handoff():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    class LoopClient:
        async def complete(self, messages, tools, tool_choice=None):
            return type("Result", (), {
                "content": None,
                "tool_calls": [
                    _tool_call("search_products", {
                        "query": "unknown",
                        "filters": {},
                        "limit": 5,
                    })
                ],
                "model": "fake/model",
                "input_tokens": 1,
                "output_tokens": 1,
            })()

    with Session(engine) as db:
        conversation = Conversation(
            session_token="ordinary-loop",
            status="open",
        )
        db.add(conversation)
        db.commit()

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Есть ли товар unknown?",
                LoopClient(),
            )
        )

        assert result.status == "open"
        assert "передаю вопрос менеджеру" not in result.text.lower()
        assert "уточните" in result.text.lower()


@pytest.mark.parametrize(
    ("question", "required_phrase"),
    [
        ("Сколько стоит лицензия на 100 пользователей?", "название и артикул"),
        ("Нужна спецификация сервера с 64 ГБ памяти", "конфигурацию"),
        ("Можно ли купить Microsoft 365 юридическому лицу?", "тип покупателя"),
        ("Я не дозвонился и жду ответ по номеру заявки", "номер заявки"),
        ("Есть ли скидка для организации на 20 лицензий?", "количество"),
        ("Могу ли я купить как физлицо и как ИП?", "тип покупателя"),
        ("Как оформить закупку для бюджетного учреждения?", "процедуру"),
        ("Пришлите счет на лицензию для ООО", "реквизиты"),
        ("Подскажите, как купить программу для дома?", "название"),
    ],
)
def test_real_history_scenarios_request_only_missing_specifics(
    question,
    required_phrase,
):
    answer = orchestrator._next_step_for_real_history_question(question)

    assert required_phrase in answer.lower()
    assert "цена" not in answer.lower() or "уточните" in answer.lower()
    assert "скидк" not in answer.lower() or "уточните" in answer.lower()
    assert "оплата прошла" not in answer.lower()


def test_agent_uses_contextual_reply_instead_of_repeating_no_evidence_template():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="contextual-frustrated-followup",
            status="open",
        )
        db.add_all([
            conversation,
            Message(
                conversation=conversation,
                role="customer",
                text="Можно ли купить Astra Linux Смоленск как физлицо?",
                masked_text="Можно ли купить Astra Linux Смоленск как физлицо?",
            ),
            Message(
                conversation=conversation,
                role="agent",
                text=(
                    "На странице указано, что товар доступен юридическим лицам "
                    "и ИП, но не физлицам."
                ),
                masked_text=(
                    "На странице указано, что товар доступен юридическим лицам "
                    "и ИП, но не физлицам."
                ),
                citations=[{
                    "title": "Astra Linux Смоленск",
                    "url": "https://store.softline.ru/astralinux/smolensk/",
                }],
            ),
        ])
        db.commit()
        answer = (
            "Понимаю: вы спрашиваете про тот же вариант Astra Linux для "
            "Смоленска и покупку как физлицо. Я уже вижу это в переписке."
        )
        client = ScriptedToolClient([], answer)

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Ты снова не ответил нормально, помоги по этому товару.",
                client,
            )
        )

        assert result.text == answer
        assert any(
            "Можно ли купить Astra Linux Смоленск как физлицо?" in str(message)
            for message in client.calls[0]
        )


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
        assert result.status == "open"
        assert "уточните" in result.text.lower()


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


def test_search_knowledge_tool_filters_to_requested_product_domain():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="knowledge-domain",
            status="open",
        )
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
        db.add_all([conversation, store_policy, docs_policy])
        db.commit()
        search_schema = next(
            item["function"]["parameters"]
            for item in TOOL_SCHEMAS
            if item["function"]["name"] == "search_knowledge"
        )

        evidence, _ = execute_tool(
            db,
            conversation,
            "search_knowledge",
            json.dumps({
                "query": "payment order",
                "product_domain": "store_delivery",
                "limit": 5,
            }),
        )

        assert "product_domain" in search_schema["properties"]
        assert [item["source_url"] for item in evidence] == [
            "https://store.softline.ru/delivery_info/"
        ]


def test_agent_prompt_separates_store_policies_from_softline_docs():
    class PromptCaptureClient:
        async def complete(self, messages, tools):
            self.messages = messages
            return type("Result", (), {
                "content": "No evidence.",
                "tool_calls": [],
                "model": "fake/model",
                "input_tokens": 1,
                "output_tokens": 1,
            })()

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="knowledge-domain-prompt",
            status="open",
        )
        db.add(conversation)
        db.commit()
        client = PromptCaptureClient()

        asyncio.run(
            run_turn(db, conversation.id, "How do I pay for my store order?", client)
        )

        system_prompt = client.messages[0]["content"].lower()
        assert "store_delivery" in system_prompt
        assert "softline_docs" in system_prompt
        assert "store" in system_prompt and "subscription" in system_prompt


def test_agent_uses_prior_buyer_status_and_explicit_product_restriction():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="buyer-eligibility", status="open")
        product = Product(
            source_key="eligibility-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "available": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([
            conversation,
            product,
            Message(
                conversation=conversation,
                role="customer",
                text="Я физическое лицо.",
                masked_text="Я физическое лицо.",
            ),
        ])
        db.commit()
        answer = (
            "Понимаю. В карточке товара указано, что он доступен только "
            "юридическим лицам и ИП, поэтому физлицу оформить заказ нельзя."
        )
        client = ScriptedToolClient(
            _product_detail_rounds(product.id),
            answer,
        )

        result = asyncio.run(
            run_turn(db, conversation.id, "Можно заказать CS-W2120A?", client)
        )

        history = client.calls[0]
        assert any(
            item["role"] == "user" and "физическое лицо" in item["content"]
            for item in history
        )
        assert "get_product_details" in {
            item["function"]["name"] for item in client.schemas
        }
        assert "юридическим лицам и ип" in result.text.lower()
        assert "оформить заказ как физлицо нельзя" in result.text.lower()
        assert result.status == "open"
        assert result.citations == [
            {"title": "Cactus cartridge", "url": _PRODUCT_URL}
        ]


def test_agent_uses_business_buyer_context_and_attributes_vat_benefit():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="business-buyer", status="open")
        product = Product(
            source_key="business-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "available": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([
            conversation,
            product,
            Message(
                conversation=conversation,
                role="customer",
                text="Я оформляю заказ как ИП.",
                masked_text="Я оформляю заказ как ИП.",
            ),
        ])
        db.commit()
        answer = (
            "На странице указано, что товар доступен ИП, и сказано: "
            "«22% НДС можно вернуть». Это формулировка магазина, а возможность "
            "вычета зависит от ваших налоговых обстоятельств."
        )
        client = ScriptedToolClient(
            _product_detail_rounds(product.id),
            answer,
        )

        result = asyncio.run(
            run_turn(db, conversation.id, "А что с НДС?", client)
        )

        assert any(
            item["role"] == "user" and "как ИП" in item["content"]
            for item in client.calls[0]
        )
        assert "22% ндс можно вернуть" in result.text.lower()
        assert "формулировка магазина" in result.text.lower()
        assert "зависит от вашей ситуации" in result.text.lower()
        assert result.status == "open"
        assert result.citations == [
            {"title": "Cactus cartridge", "url": _PRODUCT_URL}
        ]


def test_agent_asks_naturally_when_buyer_type_is_unknown():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="unknown-buyer", status="open")
        product = Product(
            source_key="unknown-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([conversation, product])
        db.commit()
        answer = (
            f"Карточка товара: {_PRODUCT_URL}. Уточните, пожалуйста, вы "
            "оформляете заказ как физлицо, ИП или юридическое лицо?"
        )
        client = ScriptedToolClient(
            _product_detail_rounds(product.id),
            answer,
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Можно приобрести картридж CS-W2120A?",
                client,
            )
        )

        assert "https://" not in result.text
        assert "физлицо, ИП или юридическое лицо" in result.text
        assert result.status == "open"
        assert result.citations == [
            {"title": "Cactus cartridge", "url": _PRODUCT_URL}
        ]


def test_agent_asks_when_buyer_context_conflicts():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="conflicting-buyer", status="open")
        product = Product(
            source_key="conflicting-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([
            conversation,
            product,
            Message(
                conversation=conversation,
                role="customer",
                text="Я физическое лицо.",
                masked_text="Я физическое лицо.",
            ),
        ])
        db.commit()
        answer = (
            "Чтобы ответить точно, уточните, пожалуйста: заказ оформляется "
            "от юридического лица или как физическое лицо?"
        )
        client = ScriptedToolClient(
            _product_detail_rounds(product.id),
            answer,
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Заказ будет от компании, но покупаю как физлицо. Подойдет?",
                client,
            )
        )

        assert "уточните" in result.text.lower()
        assert result.status == "open"
        assert result.citations == [
            {"title": "Cactus cartridge", "url": _PRODUCT_URL}
        ]


def test_recommend_products_returns_only_explicitly_related_active_items(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="recommendations", status="open")
        related_urls = [
            "https://store.softline.ru/related/product-1/",
            "https://store.softline.ru/related/inactive/",
            "https://store.softline.ru/related/product-2/",
            "https://store.softline.ru/related/product-3/",
            "https://store.softline.ru/related/product-4/",
        ]
        relationships = [
            {
                "url": url,
                "title": f"Related product {index}",
                "relationship": "Совместимые товары",
                "source_url": _PRODUCT_URL,
                "evidence_text": f"Совместимые товары: Related product {index}",
            }
            for index, url in enumerate(related_urls, start=1)
        ]
        source = Product(
            source_key="recommendation-source",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details(relationships),
            },
        )
        first = Product(
            source_key="related-1",
            sku="RELATED-1",
            title="Related product 1",
            source_url=related_urls[0],
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        inactive = Product(
            source_key="inactive",
            sku="INACTIVE",
            title="Inactive product",
            source_url=related_urls[1],
            attributes={"catalog_source": "softline_yml", "catalog_active": False},
        )
        second = Product(
            source_key="related-2",
            sku="RELATED-2",
            title="Related product 3",
            source_url=related_urls[2],
            price=Decimal("125.50"),
            currency="RUB",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "available": True,
            },
        )
        third = Product(
            source_key="related-3",
            sku="RELATED-3",
            title="Related product 4",
            source_url=related_urls[3],
            price=Decimal("200"),
            currency="RUB",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "available": False,
            },
        )
        fourth = Product(
            source_key="related-4",
            title="Related product 5",
            source_url=related_urls[4],
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        unrelated = Product(
            source_key="unrelated",
            title="Unrelated product",
            source_url="https://store.softline.ru/other/unrelated/",
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, source, first, inactive, second, third, fourth, unrelated])
        db.commit()

        cards, _ = execute_tool(
            db,
            conversation,
            "recommend_products",
            json.dumps({"product_id": source.id, "limit": 3}),
        )

        assert cards == []


def test_recommendation_returns_only_fresh_in_stock_compatible_candidate_for_buyer(monkeypatch):
    urls = [
        f"https://store.softline.ru/related/candidate-{index}/"
        for index in range(1, 5)
    ]
    relationships = [
        _recommendation_relationship(url, title=f"Replacement {index}")
        for index, url in enumerate(urls, start=1)
    ]
    engine, db, source, candidates = _recommendation_catalog(relationships)
    try:
        pages = {
            candidates[0].id: _recommendation_page(
                urls[0], compatibility=["Compatible with HP M554"]
            ),
            candidates[1].id: _recommendation_page(
                urls[1], stock_status=None, compatibility=["Compatible with HP M554"]
            ),
            candidates[2].id: _recommendation_page(
                urls[2], compatibility=["Compatible with HP M555"]
            ),
            candidates[3].id: _recommendation_page(
                urls[3],
                compatibility=["Compatible with HP M554"],
                allowed_buyer_types=["individual_entrepreneur", "legal_entity"],
            ),
        }
        calls = _mock_recommendation_refresh(monkeypatch, pages)

        cards = _run_recommendation(
            db,
            source.id,
            buyer_type="individual",
            device_model="HP M554",
        )

        assert [card.product_id for card in cards] == [candidates[0].id]
        assert cards[0].stock_evidence.status == "in_stock"
        assert cards[0].compatibility[0].text == "Compatible with HP M554"
        assert calls == [(candidate.id, True) for candidate in candidates]
    finally:
        db.close()
        engine.dispose()


def test_recommendation_accepts_page_fetched_after_freshness_check(monkeypatch):
    candidate_url = "https://store.softline.ru/related/fresh-result/"
    relationship = _recommendation_relationship(candidate_url)
    engine, db, source, candidates = _recommendation_catalog([relationship])
    base_time = datetime.now().astimezone()

    class AdvancingClock:
        calls = 0

        @classmethod
        def now(cls, tz=None):
            current = base_time + timedelta(seconds=cls.calls * 2)
            cls.calls += 1
            return current.astimezone(tz) if tz else current

    async def refresh(session, product_id, *, force_refresh=False):
        return ProductDetailsResult(
            status="fresh",
            details=_recommendation_page(
                candidate_url,
                compatibility=["Compatible with HP M554"],
                checked_at=base_time + timedelta(seconds=1),
            ),
        )

    monkeypatch.setattr(agent_tools, "datetime", AdvancingClock)
    monkeypatch.setattr(
        agent_tools, "refresh_product_details", refresh, raising=False
    )
    try:
        cards = _run_recommendation(db, source.id, device_model="HP M554")

        assert [card.product_id for card in cards] == [candidates[0].id]
    finally:
        db.close()
        engine.dispose()


def test_recommendation_searches_exact_device_and_source_terms(monkeypatch):
    engine, db, source, _ = _recommendation_catalog([])
    try:
        candidate_url = "https://store.softline.ru/related/search-result/"
        candidate = Product(
            source_key="searched-hp-replacement",
            sku="HP-M554-REPLACEMENT",
            title="Replacement for CS-W2120A HP M554",
            source_url=candidate_url,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
            },
        )
        db.add(candidate)
        db.commit()
        _mock_recommendation_refresh(
            monkeypatch,
            {
                candidate.id: _recommendation_page(
                    candidate_url,
                    compatibility=[
                        "Replacement for CS-W2120A; compatible with HP M554"
                    ],
                ),
            },
        )

        cards = _run_recommendation(
            db, source.id, buyer_type="individual", device_model="HP M554"
        )

        assert [card.product_id for card in cards] == [candidate.id]
    finally:
        db.close()
        engine.dispose()


def test_recommendation_checks_at_most_five_candidates_and_returns_at_most_three(
    monkeypatch,
):
    urls = [
        f"https://store.softline.ru/related/bounded-{index}/"
        for index in range(1, 8)
    ]
    relationships = [
        _recommendation_relationship(url, title=f"Replacement {index}")
        for index, url in enumerate(urls, start=1)
    ]
    engine, db, source, candidates = _recommendation_catalog(relationships)
    try:
        pages = {
            candidate.id: _recommendation_page(
                candidate.source_url,
                stock_status="out_of_stock" if index < 3 else "in_stock",
                compatibility=["Compatible with HP M554"],
            )
            for index, candidate in enumerate(candidates, start=1)
        }
        calls = _mock_recommendation_refresh(monkeypatch, pages)

        cards = _run_recommendation(
            db, source.id, buyer_type="individual", device_model="HP M554"
        )

        assert len(cards) == 3
        assert calls == [(candidate.id, True) for candidate in candidates[:5]]
    finally:
        db.close()
        engine.dispose()


def test_recommendation_never_uses_feed_available_as_stock_confirmation(monkeypatch):
    url = "https://store.softline.ru/related/no-stock-evidence/"
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(url),
    ])
    try:
        _mock_recommendation_refresh(
            monkeypatch,
            {
                candidates[0].id: _recommendation_page(
                    url, stock_status=None, compatibility=["Compatible with HP M554"]
                ),
            },
        )

        cards = _run_recommendation(
            db, source.id, buyer_type="individual", device_model="HP M554"
        )

        assert cards == []
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("refresh_status", "stock_status"),
    [
        ("fresh", "out_of_stock"),
        ("fresh", "preorder"),
        ("fresh", "unknown"),
        ("stale", "in_stock"),
    ],
)
def test_recommendation_omits_stale_out_of_stock_preorder_and_fetch_failure(
    monkeypatch, refresh_status, stock_status
):
    url = "https://store.softline.ru/related/unavailable/"
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(url),
    ])
    try:
        calls = _mock_recommendation_refresh(
            monkeypatch,
            {
                candidates[0].id: _recommendation_page(
                    url,
                    stock_status=stock_status,
                    compatibility=["Compatible with HP M554"],
                ),
            },
            statuses={candidates[0].id: refresh_status},
        )

        cards = _run_recommendation(
            db, source.id, buyer_type="individual", device_model="HP M554"
        )

        assert cards == []
        assert calls == [(candidates[0].id, True)]
    finally:
        db.close()
        engine.dispose()


def test_recommendation_excludes_candidate_incompatible_with_known_device(monkeypatch):
    url = "https://store.softline.ru/related/wrong-device/"
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(url),
    ])
    try:
        _mock_recommendation_refresh(
            monkeypatch,
            {
                candidates[0].id: _recommendation_page(
                    url, compatibility=["Compatible with HP M555"]
                ),
            },
        )

        cards = _run_recommendation(
            db, source.id, buyer_type="individual", device_model="HP M554"
        )

        assert cards == []
    finally:
        db.close()
        engine.dispose()


def test_recommendation_excludes_buyer_restricted_candidate(monkeypatch):
    url = "https://store.softline.ru/related/business-only/"
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(url),
    ])
    try:
        _mock_recommendation_refresh(
            monkeypatch,
            {
                candidates[0].id: _recommendation_page(
                    url,
                    compatibility=["Compatible with HP M554"],
                    allowed_buyer_types=[
                        "individual_entrepreneur",
                        "legal_entity",
                    ],
                ),
            },
        )

        cards = _run_recommendation(
            db, source.id, buyer_type="individual", device_model="HP M554"
        )

        assert cards == []
    finally:
        db.close()
        engine.dispose()


def test_recommendation_ignores_accessory_links_without_compatibility_evidence(
    monkeypatch,
):
    url = "https://store.softline.ru/related/accessory/"
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(
            url,
            title="Accessory",
            relationship="Аксессуары",
        ),
    ])
    try:
        calls = _mock_recommendation_refresh(
            monkeypatch,
            {
                candidates[0].id: _recommendation_page(
                    url, compatibility=["Compatible with HP M554"]
                ),
            },
        )

        cards = _run_recommendation(
            db, source.id, buyer_type="individual", device_model="HP M554"
        )

        assert cards == []
        assert calls == []
    finally:
        db.close()
        engine.dispose()


def test_recommendation_does_not_assume_source_compatibility_models_are_customers_device(
    monkeypatch,
):
    engine, db, source, _ = _recommendation_catalog(
        [], source_compatibility=["Compatible with HP M554"]
    )
    try:
        candidate = Product(
            source_key="unlinked-hp-replacement",
            sku="HP-M554-REPLACEMENT",
            title="HP M554 replacement cartridge",
            source_url="https://store.softline.ru/related/unlinked-hp/",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
            },
        )
        db.add(candidate)
        db.commit()
        _mock_recommendation_refresh(
            monkeypatch,
            {
                candidate.id: _recommendation_page(
                    candidate.source_url,
                    compatibility=["Compatible with HP M554"],
                ),
            },
        )

        cards = _run_recommendation(db, source.id)

        assert cards == []
    finally:
        db.close()
        engine.dispose()


def test_restricted_product_reply_offers_only_verified_alternatives(monkeypatch):
    url = "https://store.softline.ru/related/verified-replacement/"
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(url),
    ])
    try:
        candidate = candidates[0]
        _mock_recommendation_refresh(
            monkeypatch,
            {
                candidate.id: _recommendation_page(
                    url,
                    compatibility=["Compatible with HP M554"],
                ),
            },
        )
        conversation = Conversation(
            session_token="verified-restricted-reply",
            status="open",
        )
        db.add(conversation)
        db.commit()
        cards = _run_recommendation(
            db,
            source.id,
            buyer_type="individual",
            device_model="HP M554",
        )

        assert len(cards) == 1
        assert cards[0].stock_evidence.status == "in_stock"
        assert cards[0].compatibility
        assert cards[0].source_url == url
    finally:
        db.close()
        engine.dispose()


def test_agent_guards_alternative_question_for_previously_restricted_product(
    monkeypatch,
):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="restricted-alternative-followup",
            status="open",
        )
        product = Product(
            source_key="restricted-alternative-source",
            sku="CS-W2120A",
            title="Cactus cartridge for HP Color LJ M554",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details(),
            },
        )
        unrelated_product = Product(
            source_key="unrelated-office-product",
            sku="OFFICE-HOME",
            title="Microsoft Office для дома",
            source_url="https://store.softline.ru/microsoft/office-home/",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
            },
        )
        printer_product = Product(
            source_key="unrelated-printer-product",
            sku="HP-M554DN",
            title="HP Inc. LaserJet Enterprise M554dn",
            category="Принтеры и МФУ",
            source_url="https://store.softline.ru/hp/7zu81a-410378/",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
            },
        )
        db.add_all([conversation, product, unrelated_product, printer_product])
        db.flush()
        db.add_all([
            Message(
                conversation_id=conversation.id,
                role="customer",
                text=(
                    "Я физлицо. Могу ли я купить Cactus CS-W2120A "
                    "для HP LaserJet M554dn?"
                ),
            ),
            Message(
                conversation_id=conversation.id,
                role="agent",
                text="Для физлица эта позиция недоступна.",
                citations=[{"title": product.title, "url": _PRODUCT_URL}],
            ),
            Message(
                conversation_id=conversation.id,
                role="customer",
                text="Покажите ссылку на Microsoft Office для дома.",
            ),
            Message(
                conversation_id=conversation.id,
                role="agent",
                text="Вот информация о Microsoft Office для дома.",
                citations=[
                    {
                        "title": unrelated_product.title,
                        "url": unrelated_product.source_url,
                    },
                    {
                        "title": printer_product.title,
                        "url": printer_product.source_url,
                    },
                ],
            ),
        ])
        db.commit()

        async def no_verified_alternatives(*args, **kwargs):
            return []

        async def fresh_restricted_details(*args, **kwargs):
            return {"status": "fresh", "details": _cached_product_details()}, None

        monkeypatch.setattr(
            orchestrator,
            "execute_recommend_products_tool",
            no_verified_alternatives,
        )
        monkeypatch.setattr(
            orchestrator,
            "execute_product_details_tool",
            fresh_restricted_details,
        )
        client = ScriptedToolClient(
            [],
            "Картридж CS-W2120A можно купить физлицу за 2043 рубля.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "А есть аналог для физлица для HP LaserJet M554dn?",
                client,
            )
        )

        assert "нельзя" in result.text.lower()
        assert "замен" in result.text.lower()
        assert "2043" not in result.text
        assert any(
            citation["url"] == _PRODUCT_URL for citation in result.citations
        )
        assert all(
            citation["url"] != unrelated_product.source_url
            for citation in result.citations
        )
        assert all(
            citation["url"] != printer_product.source_url
            for citation in result.citations
        )
        assert client.calls == []


def test_restricted_reply_offers_next_step_when_no_verified_alternative_is_found(
    monkeypatch,
):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="restricted-no-alternative",
            status="open",
        )
        product = Product(
            source_key="restricted-no-alternative-source",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([conversation, product])
        db.commit()

        async def no_verified_alternatives(*args, **kwargs):
            return []

        monkeypatch.setattr(
            orchestrator,
            "execute_recommend_products_tool",
            no_verified_alternatives,
        )
        details = _cached_product_details()
        result = asyncio.run(
            orchestrator._answer_product_policy(
                db,
                conversation,
                product.id,
                "Я физлицо. Могу ли я купить картридж Cactus CS-W2120A "
                "для принтера HP LaserJet M554dn?",
                [],
                None,
                {"status": "fresh", "details": details},
            )
        )

        assert "замен" in result.text.lower()
        assert "модель принтера" not in result.text.lower()
        assert "HP LaserJet M554" in result.text
        assert result.status == "open"


def test_restricted_product_reply_asks_for_missing_device_model_without_guessing(
    monkeypatch,
):
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(
            "https://store.softline.ru/related/no-device-evidence/"
        ),
    ])
    try:
        _mock_recommendation_refresh(
            monkeypatch,
            {
                candidates[0].id: _recommendation_page(
                    candidates[0].source_url,
                    compatibility=[],
                ),
            },
        )

        cards = _run_recommendation(db, source.id, buyer_type="individual")

        assert cards == []
    finally:
        db.close()
        engine.dispose()


def test_recommend_products_requires_device_model_even_with_related_candidate(
    monkeypatch,
):
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(
            "https://store.softline.ru/related/hp-m554/",
        ),
    ])
    try:
        _mock_recommendation_refresh(
            monkeypatch,
            {
                candidates[0].id: _recommendation_page(
                    candidates[0].source_url,
                    compatibility=["Совместим с HP M554"],
                ),
            },
        )

        cards = _run_recommendation(db, source.id, buyer_type="individual")

        assert cards == []
    finally:
        db.close()
        engine.dispose()


def test_recommendation_uses_exact_device_model_from_conversation_without_reasking(
    monkeypatch,
):
    engine, db, source, candidates = _recommendation_catalog([
        _recommendation_relationship(
            "https://store.softline.ru/related/hp-m554/",
        ),
    ])
    try:
        calls = _mock_recommendation_refresh(
            monkeypatch,
            {
                candidates[0].id: _recommendation_page(
                    candidates[0].source_url,
                    compatibility=["HP Color LaserJet M554"],
                ),
            },
        )

        cards = _run_recommendation(
            db,
            source.id,
            buyer_type="individual",
            device_model="HP Color LaserJet M554",
        )

        assert [card.product_id for card in cards] == [candidates[0].id]
        assert calls == [(candidates[0].id, True)]
    finally:
        db.close()
        engine.dispose()


def test_agent_result_contains_only_retrieved_product_cards(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="agent-product-cards", status="open")
        related_url = "https://store.softline.ru/related/toner/"
        source = Product(
            source_key="card-source",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details([
                    {
                        "url": related_url,
                        "title": "Compatible toner",
                        "relationship": "Совместимые товары",
                        "source_url": _PRODUCT_URL,
                        "evidence_text": "Совместимые товары: Compatible toner",
                    }
                ]),
            },
        )
        related = Product(
            source_key="card-related",
            sku="TONER-1",
            title="Compatible toner",
            source_url=related_url,
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, source, related])
        db.commit()
        _mock_recommendation_refresh(
            monkeypatch,
            {
                related.id: _recommendation_page(
                    related_url,
                    compatibility=["Совместим с HP M554"],
                ),
            },
        )
        recommendation = _tool_call("recommend_products", {"product_id": source.id})
        client = ScriptedToolClient(
            [[recommendation, recommendation]],
            "Вот проверенная совместимая позиция.",
        )

        result = asyncio.run(run_turn(
            db,
            conversation.id,
            "Посоветуйте совместимый товар для HP M554",
            client,
        ))

        assert len(result.product_cards) == 1
        assert result.product_cards[0].product_id == related.id
        assert result.product_cards[0].title == "Compatible toner"


def test_agent_fetches_product_details_when_model_omits_tool_for_policy_question():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="auto-product-details", status="open")
        product = Product(
            source_key="auto-details-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "available": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([conversation, product])
        db.commit()
        client = ScriptedToolClient(
            [[_tool_call(
                "search_products",
                {"query": "CS-W2120A", "filters": {}, "limit": 5},
            )]],
            "Этот товар доступен для покупки.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Можно заказать Cactus CS-W2120A?",
                client,
            )
        )

        assert result.text.startswith("На странице товара указано:")
        assert "юридическим лицам и ип" in result.text.lower()
        assert "доступен для покупки" not in result.text
        assert result.status == "open"
        assert result.citations == [{"title": "Cactus cartridge", "url": _PRODUCT_URL}]


def test_agent_uses_prior_product_context_for_eligibility_and_vat_followup():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="prior-product-vat", status="open")
        product = Product(
            source_key="prior-product-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": _cached_product_details(),
            },
        )
        db.add_all([
            conversation,
            product,
            Message(
                conversation=conversation,
                role="customer",
                text="Я физическое лицо.",
                masked_text="Я физическое лицо.",
            ),
            Message(
                conversation=conversation,
                role="agent",
                text="Карточка товара Cactus CS-W2120A.",
                masked_text="Карточка товара Cactus CS-W2120A.",
                citations=[{"title": "Cactus cartridge", "url": _PRODUCT_URL}],
            ),
        ])
        db.commit()
        client = ScriptedToolClient(
            [],
            "Возврат товара возможен в течение семи дней.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "А если оформить заказ как ИП? Что с НДС?",
                client,
            )
        )

        assert "как ип" in result.text.lower()
        assert "22% ндс можно вернуть" in result.text.lower()
        assert "на странице" in result.text.lower()
        assert "возврат товара" not in result.text.lower()
        assert result.status == "open"
        assert result.citations == [{"title": "Cactus cartridge", "url": _PRODUCT_URL}]


def test_agent_preserves_early_buyer_context_after_long_conversation():
    class PromptCaptureClient:
        async def complete(self, messages, tools):
            self.messages = messages
            return type("Result", (), {
                "content": "Уточните, пожалуйста, вопрос.",
                "tool_calls": [],
                "model": "fake/model",
                "input_tokens": 1,
                "output_tokens": 1,
            })()

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="long-context", status="open")
        db.add(conversation)
        db.flush()
        db.add(Message(
            conversation_id=conversation.id,
            role="customer",
            text="Я оформляю заказ как ИП.",
            masked_text="Я оформляю заказ как ИП.",
        ))
        for index in range(20):
            db.add_all([
                Message(
                    conversation_id=conversation.id,
                    role="customer",
                    text=f"Вопрос {index}",
                    masked_text=f"Вопрос {index}",
                ),
                Message(
                    conversation_id=conversation.id,
                    role="agent",
                    text=f"Ответ {index}",
                    masked_text=f"Ответ {index}",
                ),
            ])
        db.commit()
        client = PromptCaptureClient()

        asyncio.run(
            run_turn(db, conversation.id, "Что с доставкой?", client)
        )

        assert len(client.messages) == 43
        assert client.messages[1] == {
            "role": "user",
            "content": "Я оформляю заказ как ИП.",
        }
        assert client.messages[-1] == {
            "role": "user",
            "content": "Что с доставкой?",
        }


def test_agent_asks_to_select_product_when_policy_context_is_ambiguous():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="ambiguous-policy-product", status="open")
        first_url = "https://store.softline.ru/brand/product-one/"
        second_url = "https://store.softline.ru/brand/product-two/"
        db.add_all([
            conversation,
            Product(
                source_key="ambiguous-product-one",
                sku="PRODUCT-1",
                title="Product one",
                source_url=first_url,
                attributes={"catalog_source": "softline_yml", "catalog_active": True},
            ),
            Product(
                source_key="ambiguous-product-two",
                sku="PRODUCT-2",
                title="Product two",
                source_url=second_url,
                attributes={"catalog_source": "softline_yml", "catalog_active": True},
            ),
        ])
        db.flush()
        db.add(Message(
            conversation_id=conversation.id,
            role="agent",
            text="Рассматривали два товара.",
            citations=[
                {"title": "Product one", "url": first_url},
                {"title": "Product two", "url": second_url},
            ],
        ))
        db.commit()
        client = ScriptedToolClient([], "Оба товара доступны для покупки.")

        result = asyncio.run(
            run_turn(db, conversation.id, "Можно заказать?", client)
        )

        assert "product one" in result.text.lower()
        assert "product two" in result.text.lower()
        assert result.status == "open"


def test_agent_does_not_escalate_routine_product_policy_question():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="routine-policy-clarification", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient(
            [[_tool_call("escalate", {"reason": "Неизвестны условия покупки"})]],
            "Передаю вопрос менеджеру.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Можно ли оформить заказ как ИП?",
                client,
            )
        )

        assert result.status == "open"
        assert "менеджеру" not in result.text.lower()
        assert "товар" in result.text.lower()


def test_agent_gives_general_purchase_guidance_before_asking_for_product():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="general-policy-guidance", status="open")
        db.add_all([
            conversation,
            KbChunk(
                title="Payment and delivery",
                source_url="https://store.softline.ru/delivery_info/",
                text="Оплата заказа банковской картой. Условия доставки.",
                metadata_json={
                    "kind": "knowledge",
                    "product_domain": "store_delivery",
                    "audience": "store_customer",
                },
            ),
        ])
        db.commit()
        client = ScriptedToolClient(
            [[_tool_call(
                "search_knowledge",
                {
                    "query": "условия доставки заказа",
                    "product_domain": "store_delivery",
                    "limit": 5,
                },
            )]],
            "Чтобы оформить заказ как ИП, укажите ИНН и юридический адрес.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Можно ли оформить заказ как ИП?",
                client,
            )
        )

        assert "обычно" in result.text.lower()
        assert "физлиц" in result.text.lower()
        assert "компан" in result.text.lower()
        assert "артикул" in result.text.lower()
        assert "инн" not in result.text.lower()
        assert result.status == "open"


def test_agent_does_not_reuse_product_policy_for_checkout_failure():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="checkout-problem-after-product", status="open")
        db.add_all([
            conversation,
            Product(
                source_key="checkout-problem-cs-w2120a",
                sku="CS-W2120A",
                title="Cactus cartridge",
                source_url=_PRODUCT_URL,
                attributes={
                    "catalog_source": "softline_yml",
                    "catalog_active": True,
                    "page_details": _cached_product_details(),
                },
            ),
        ])
        db.flush()
        db.add(Message(
            conversation_id=conversation.id,
            role="agent",
            text="Карточка товара Cactus CS-W2120A.",
            citations=[{"title": "Cactus cartridge", "url": _PRODUCT_URL}],
        ))
        db.commit()
        client = ScriptedToolClient([], "Не удалось сформировать ответ.")

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Я уже час пытаюсь оформить заказ, но он не проходит. "
                "Это очень раздражает. Что можно сделать?",
                client,
            )
        )

        assert "текст ошибки" in result.text.lower()
        assert "доступно только юридическим лицам" not in result.text.lower()
        assert result.citations == []
        assert client.calls == []


def test_agent_handles_checkout_failure_with_an_empathic_next_step():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="checkout-failure-followup", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient([], "Не удалось сформировать ответ.")

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Я уже час пытаюсь оформить заказ, но он не проходит. "
                "Это очень раздражает. Что можно сделать?",
                client,
            )
        )

        assert "заказ не проходит" in result.text.lower()
        assert "текст ошибки" in result.text.lower()
        assert "не вижу данные" in result.text.lower()
        assert "передаю вопрос менеджеру" not in result.text.lower()
        assert result.status == "open"
        assert client.calls == []


def test_agent_does_not_claim_eligibility_when_auto_detail_is_unavailable(monkeypatch):
    async def unavailable_details(session, arguments):
        return {"status": "unavailable", "details": None}, None

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="unavailable-policy-details", status="open")
        product = Product(
            source_key="unavailable-policy-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.flush()
        db.add(Message(
            conversation_id=conversation.id,
            role="agent",
            text="Карточка товара.",
            citations=[{"title": "Cactus cartridge", "url": _PRODUCT_URL}],
        ))
        db.commit()
        monkeypatch.setattr(
            orchestrator,
            "execute_product_details_tool",
            unavailable_details,
        )
        client = ScriptedToolClient([], "Товар можно купить без ограничений.")

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Я физлицо, можно заказать?",
                client,
            )
        )

        assert "не удалось проверить" in result.text.lower()
        assert "можно купить" not in result.text.lower()
        assert result.citations == [{"title": "Cactus cartridge", "url": _PRODUCT_URL}]
        assert result.status == "open"


def test_agent_returns_unavailable_evidence_when_detail_cache_commit_fails(monkeypatch):
    async def detail_refresh_fails(session, arguments):
        raise SQLAlchemyError("database write failed")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token="policy-detail-commit-failure",
            status="open",
        )
        product = Product(
            source_key="policy-commit-failure-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        db.add_all([conversation, product])
        db.flush()
        db.add(Message(
            conversation_id=conversation.id,
            role="agent",
            text="Карточка товара Cactus CS-W2120A.",
            citations=[{"title": "Cactus cartridge", "url": _PRODUCT_URL}],
        ))
        db.commit()
        monkeypatch.setattr(
            orchestrator,
            "execute_product_details_tool",
            detail_refresh_fails,
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Можно ли оформить заказ Cactus CS-W2120A как ИП?",
                ScriptedToolClient([], "Можно купить без ограничений."),
            )
        )

        assert "не удалось проверить актуальные условия" in result.text.lower()
        assert "можно купить без ограничений" not in result.text.lower()
        assert result.status == "open"
        assert db.query(Message).filter_by(
            conversation_id=conversation.id,
            role="agent",
        ).count() == 2


def test_agent_uses_approved_default_for_fresh_page_without_buyer_restriction():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="fresh-unrestricted-product", status="open")
        product = Product(
            source_key="fresh-unrestricted-cs-w2120a",
            sku="CS-W2120A",
            title="Cactus cartridge",
            source_url=_PRODUCT_URL,
            attributes={"catalog_source": "softline_yml", "catalog_active": True},
        )
        details = _cached_product_details()
        details["buyer_eligibility"] = None
        details["benefits"] = []
        product.attributes["page_details"] = details
        db.add_all([conversation, product])
        db.flush()
        db.add(Message(
            conversation_id=conversation.id,
            role="agent",
            text="Карточка товара.",
            citations=[{"title": "Cactus cartridge", "url": _PRODUCT_URL}],
        ))
        db.commit()
        client = ScriptedToolClient([], "Не могу подтвердить возможность заказа.")

        result = asyncio.run(
            run_turn(db, conversation.id, "Можно заказать?", client)
        )

        assert "обычно оформить заказ может и физлицо, и компания" in result.text.lower()
        assert "не гарантирует наличие" in result.text.lower()
        assert result.status == "open"


def test_agent_prompt_requires_specific_empathy_without_unsupported_promises():
    class PromptCaptureClient:
        async def complete(self, messages, tools):
            self.messages = messages
            return type("Result", (), {
                "content": "Подскажите, пожалуйста, чем я могу помочь?",
                "tool_calls": [],
                "model": "fake/model",
                "input_tokens": 1,
                "output_tokens": 1,
            })()

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="empathy-prompt", status="open")
        db.add(conversation)
        db.commit()
        client = PromptCaptureClient()

        asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Заказ задерживается, я весь день ждал.",
                client,
            )
        )

        prompt = " ".join(client.messages[0]["content"].lower().split())
        assert "recognize the specific impact" in prompt
        assert "available action" in prompt
        assert "address the customer politely" in prompt
        assert "in russian" in prompt
        assert "do not claim to be human" in prompt
        assert "one-time security codes" in prompt


def test_anydesk_question_uses_store_evidence_when_catalog_is_empty(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/anydesk/solo/"
    searches = []

    async def search_store(query, *, client=None, limit=3):
        searches.append(query)
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="AnyDesk Solo",
                source_url=store_url,
                text="Solo is intended for individual entrepreneurs without employees.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="anydesk-live-search", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient(
            [],
            "На странице AnyDesk Solo указано, что вариант предназначен для ИП без сотрудников.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Можно ли оформить AnyDesk Solo для физлица, если я работаю в России?",
                client,
            )
        )

        assert searches
        assert result.text == client.answer
        assert "Solo is intended for individual entrepreneurs" in "\n".join(
            message.get("content", "")
            for call in client.calls
            for message in call
            if message.get("role") == "tool"
        )
        assert result.citations == [{"title": "AnyDesk Solo", "url": store_url}]


def test_model_can_reuse_prefetched_store_results_for_a_refined_query(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/anydesk/solo/"
    searches = []

    async def search_store(query, *, client=None, limit=3):
        searches.append(query)
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="AnyDesk Solo",
                source_url=store_url,
                text="Solo is intended for individual entrepreneurs without employees.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(
            session_token="anydesk-refined-search",
            status="open",
        )
        db.add(conversation)
        db.commit()
        answer = (
            "В найденной карточке AnyDesk Solo указано, что она предназначена "
            "для ИП без сотрудников. Для пяти пользователей этот вариант не "
            "подходит; уточню нужное число одновременных сеансов."
        )
        client = ScriptedToolClient(
            [[_tool_call(
                "search_store_products",
                {"query": "AnyDesk Standard for five users", "limit": 3},
            )]],
            answer,
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Подберите AnyDesk для пяти сотрудников компании.",
                client,
            )
        )

        assert len(searches) == 1
        assert result.text == answer
        assert result.citations == [{"title": "AnyDesk Solo", "url": store_url}]


def test_store_search_query_does_not_forward_customer_pii(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    queries = []

    async def search_store(query, *, client=None, limit=3):
        queries.append(query)
        return StoreSearchResponse(status="complete", results=[])

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="store-search-pii", status="open")
        db.add(conversation)
        db.commit()

        asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Можно ли оформить AnyDesk Solo? Моя почта test@example.org.",
                ScriptedToolClient([], "Не удалось проверить."),
            )
        )

        assert queries
        assert "AnyDesk" in queries[0]
        assert "test" not in queries[0]
        assert "example.org" not in queries[0]


@pytest.mark.parametrize(
    ("question", "expected_term"),
    [
        ("Какие антивирусы для компании у вас есть в наличии?", "антивирус"),
        ("Есть ли Kaspersky Endpoint Security?", "Kaspersky"),
    ],
)
def test_store_search_query_recognizes_russian_product_questions(
    question,
    expected_term,
):
    query = orchestrator._store_search_query(question, [])

    assert query is not None
    assert expected_term.casefold() in query.casefold()


def test_store_search_query_does_not_treat_delivery_example_as_product():
    assert orchestrator._store_search_query(
        "Какие условия тестовой доставки?",
        [],
    ) is None


def test_kaspersky_answer_does_not_claim_fstec_without_page_evidence(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/kaspersky/endpoint/"

    async def search_store(query, *, client=None, limit=3):
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="Kaspersky Endpoint Security",
                source_url=store_url,
                text="Защита рабочих станций и серверов.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="kaspersky-fstec-search", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient(
            [],
            "Продукт сертифицирован ФСТЭК.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Есть ли у Kaspersky Endpoint Security сертификат ФСТЭК?",
                client,
            )
        )

        assert "сертифицирован" not in result.text.lower()
        assert "фстэк" in result.text.lower()
        assert any(citation["url"] == store_url for citation in result.citations)


def test_empty_store_search_does_not_claim_kaspersky_is_unavailable(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)

    async def search_store(query, *, client=None, limit=3):
        return StoreSearchResponse(status="complete", results=[])

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="empty-kaspersky-fstec", status="open")
        db.add(conversation)
        db.commit()

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Есть ли у Kaspersky Endpoint Security сертификат ФСТЭК?",
                ScriptedToolClient([], "Kaspersky не существует."),
            )
        )

        assert "фстэк" in result.text.lower()
        assert "редакцию продукта" in result.text.lower()
        assert "на найденной карточке" not in result.text.lower()
        assert "не существует" not in result.text.lower()
        assert "товар отсутствует" not in result.text.lower()


def test_incomplete_store_search_is_reported_as_unverified(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)

    async def search_store(query, *, client=None, limit=3):
        return StoreSearchResponse(status="incomplete", results=[])

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="incomplete-store-search", status="open")
        db.add(conversation)
        db.commit()

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Подходит ли AnyDesk для работы в России?",
                ScriptedToolClient([], "Товар не найден."),
            )
        )

        assert "не получается подтвердить" in result.text.lower()
        assert "товар не найден" not in result.text.lower()
        assert result.citations == []


def test_incomplete_store_search_with_partial_results_cannot_claim_no_product(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    evidence = StoreSearchEvidence(
        title="AnyDesk Solo",
        source_url="https://store.softline.ru/anydesk/solo/",
        text="AnyDesk Solo license",
        checked_at=datetime.utcnow(),
    )

    async def search_store(query, *, client=None, limit=3):
        return StoreSearchResponse(status="incomplete", results=[evidence])

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(
            session_token="partial-incomplete-store-search",
            status="open",
        )
        db.add(conversation)
        db.commit()

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Подходит ли AnyDesk Solo для работы в России?",
                ScriptedToolClient([], "Товар не найден."),
            )
        )

        assert "завершилась не полностью" in result.text.lower()
        assert "товар не найден" not in result.text.lower()
        assert result.citations == [{
            "title": "AnyDesk Solo",
            "url": evidence.source_url,
        }]


def test_multiple_store_candidates_prompt_customer_to_choose(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    products = [
        StoreSearchEvidence(
            title="Kaspersky Endpoint Security Standard",
            source_url="https://store.softline.ru/kaspersky/endpoint-standard/",
            text="Защита рабочих станций и серверов; централизованное управление.",
            checked_at=datetime.utcnow(),
        ),
        StoreSearchEvidence(
            title="Kaspersky Small Office Security",
            source_url="https://store.softline.ru/kaspersky/small-office/",
            text="Защита компьютеров и мобильных устройств малого бизнеса.",
            checked_at=datetime.utcnow(),
        ),
    ]
    queries = []

    async def search_store(query, *, client=None, limit=3):
        queries.append(query)
        return StoreSearchResponse(status="complete", results=products)

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="ambiguous-store-search", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient(
            [],
            "Нашёл Kaspersky Endpoint Security Standard для рабочих "
            "станций и серверов и Kaspersky Small Office Security для "
            "компьютеров и мобильных устройств малого бизнеса. Сколько "
            "устройств нужно защитить и есть ли среди них серверы?",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Какие антивирусы для компании у вас есть в наличии?",
                client,
            )
        )

        assert queries == ["антивирус"]
        assert result.text.startswith("Нашёл Kaspersky Endpoint Security Standard")
        assert "Сколько устройств" in result.text
        assert len(result.citations) == 2
        assert client.calls
        tool_content = "\n".join(
            message.get("content", "")
            for message in client.calls[0]
            if message.get("role") == "tool"
        )
        assert "централизованное управление" in tool_content
        assert "мобильных устройств малого бизнеса" in tool_content


@pytest.mark.parametrize(
    ("question", "page_text", "answer"),
    [
        (
            "Как рассчитывается доставка по Москве?",
            "Доставка по Москве рассчитывается для конкретного заказа.",
            "Стоимость доставки по Москве рассчитывается для конкретного заказа.",
        ),
        (
            "Как купить товар?",
            "Оформление заказа доступно после выбора товара.",
            "На странице описан порядок оформления заказа.",
        ),
    ],
)
def test_store_policy_question_prefetches_relevant_knowledge(
    question,
    page_text,
    answer,
):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    source_url = "https://store.softline.ru/delivery_info/"

    with Session(engine) as db:
        conversation = Conversation(
            session_token="store-delivery-prefetch",
            status="open",
        )
        db.add(conversation)
        db.add(
            KbChunk(
                title="Условия доставки",
                source_url=source_url,
                text=page_text,
                metadata_json={
                    "kind": "knowledge",
                    "product_domain": "store_delivery",
                    "audience": "customer",
                },
            )
        )
        db.commit()

        client = ScriptedToolClient(
            [],
            answer,
        )
        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                question,
                client,
            )
        )

        assert result.text == client.answer
        assert result.citations == [{
            "title": "Условия доставки",
            "url": source_url,
        }]
        tool_content = "\n".join(
            message.get("content", "")
            for message in client.calls[0]
            if message.get("role") == "tool"
        )
        assert page_text in tool_content


def test_kaspersky_price_uses_store_evidence_without_inventing_a_price(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/kaspersky/endpoint/"
    searches = []

    async def search_store(query, *, client=None, limit=3):
        searches.append(query)
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="Kaspersky Endpoint Security",
                source_url=store_url,
                text="Лицензия на защиту 100 узлов. Цена на странице не указана.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="kaspersky-live-price", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient([], "Цена составляет 999 рублей на 3 года.")

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Сколько стоит Kaspersky Endpoint Security для 100 пользователей на 3 года?",
                client,
            )
        )

        assert searches
        assert "999" not in result.text
        assert "new license or renewal" not in result.text.lower()
        assert "новая лицензия или продление" in result.text.lower()


def test_kaspersky_price_uses_prices_from_live_store_page(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/kaspersky/kaspersky-standard/"

    async def search_store(query, *, client=None, limit=3):
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="Kaspersky Standard",
                source_url=store_url,
                text=(
                    "1 устройство на 1 год — 2 242,27 ₽; "
                    "3 устройства на 1 год — 2 749 ₽; "
                    "5 устройств на 1 год — 3 124,03 ₽."
                ),
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(
            session_token="kaspersky-live-current-price",
            status="open",
        )
        db.add(conversation)
        db.commit()
        answer = (
            "На странице Kaspersky Standard указаны цены: "
            "2 242,27 ₽ за 1 устройство, 2 749 ₽ за 3 и "
            "3 124,03 ₽ за 5 устройств."
        )
        client = ScriptedToolClient([], answer)

        result = asyncio.run(
            run_turn(db, conversation.id, "Какая цена Kaspersky Standard?", client)
        )

        assert result.text == answer
        assert client.calls
        assert any(citation["url"] == store_url for citation in result.citations)


def test_siem_alternatives_answer_lists_only_retrieved_store_results(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/ipswitch/event-tracker/"

    async def search_store(query, *, client=None, limit=3):
        assert query == "SIEM"
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="Ipswitch Event Tracker SIEM",
                source_url=store_url,
                text="SIEM monitoring software.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="siem-alternatives", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient([], "В каталоге есть только MaxPatrol SIEM.")

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "У вас из SIEM только MaxPatrol или есть и другие SIEM?",
                client,
            )
        )

        assert "Ipswitch Event Tracker SIEM" in result.text
        assert "только MaxPatrol" not in result.text
        assert "не полный перечень" in result.text
        assert not client.calls
        assert result.citations == [{
            "title": "Ipswitch Event Tracker SIEM",
            "url": store_url,
        }]


def test_abbreviated_physical_person_is_recognized_for_product_policy():
    question = (
        "Можно ли приобрести Astra Linux Special Edition как физ. лицо?"
    )

    assert orchestrator._is_product_policy_question(question)
    assert orchestrator._buyer_context([], "Я физ. лицо.") == (
        "individual",
        False,
    )


def test_policy_question_searches_current_sku_instead_of_prior_cited_product():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    old_url = "https://store.softline.ru/astralinux/voronezh/"
    current_url = "https://store.softline.ru/astralinux/smolensk/"
    current_sku = "OS2101X8618DIGSKTSR01-PO12"
    checked_at = datetime.utcnow()
    current_details = {
        "source_url": current_url,
        "checked_at": checked_at.isoformat(),
        "buyer_eligibility": {
            "allowed_buyer_types": [
                "individual_entrepreneur",
                "legal_entity",
            ],
            "text": "Доступно только юридическим лицам и ИП",
            "source_url": current_url,
        },
        "benefits": [],
        "related_products": [],
    }

    with Session(engine) as db:
        conversation = Conversation(
            session_token="current-policy-product",
            status="open",
        )
        old_product = Product(
            source_key="astra-voronezh",
            sku="OLD-ASTRA-1",
            title="Astra Linux Special Edition Воронеж",
            source_url=old_url,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
            },
        )
        current_product = Product(
            source_key="astra-smolensk",
            sku=current_sku,
            title="Astra Linux Special Edition Смоленск",
            source_url=current_url,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": current_details,
            },
        )
        db.add_all([conversation, old_product, current_product])
        db.flush()
        db.add(Message(
            conversation_id=conversation.id,
            role="agent",
            text="Проверил вариант для Воронежа.",
            citations=[{"title": old_product.title, "url": old_url}],
        ))
        db.commit()
        client = ScriptedToolClient([], "No evidence.")
        question = (
            "Можно ли приобрести Astra Linux Special Edition Смоленск "
            f"как физ. лицо? Артикул {current_sku}"
        )

        result = asyncio.run(
            run_turn(db, conversation.id, question, client)
        )

        assert "оформить заказ как физлицо нельзя" in result.text.lower()
        assert "модель принтера" not in result.text.lower()
        assert result.citations == [{
            "title": current_product.title,
            "url": current_url,
        }]
        assert not client.calls


def test_policy_question_checks_same_title_variants_before_asking(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    checked_at = datetime.utcnow()
    products = []
    for index in (12, 24):
        source_url = f"https://store.softline.ru/astralinux/smolensk-{index}/"
        products.append(Product(
            source_key=f"astra-smolensk-{index}",
            sku=f"ASTRA-SMOLENSK-{index}",
            title="Astra Linux Special Edition Смоленск",
            source_url=source_url,
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
                "page_details": {
                    "source_url": source_url,
                    "checked_at": checked_at.isoformat(),
                    "buyer_eligibility": {
                        "allowed_buyer_types": [
                            "individual_entrepreneur",
                            "legal_entity",
                        ],
                        "text": "Доступно только юридическим лицам и ИП",
                        "source_url": source_url,
                    },
                    "benefits": [],
                    "related_products": [],
                },
            },
        ))

    with Session(engine) as db:
        conversation = Conversation(
            session_token="policy-product-family",
            status="open",
        )
        db.add_all([conversation, *products])
        db.commit()
        client = ScriptedToolClient([], "No evidence.")

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Можно ли приобрести Astra Linux Special Edition Смоленск как физ. лицо?",
                client,
            )
        )

        assert "оформить заказ как физлицо нельзя" in result.text.lower()
        assert "вариантов" in result.text.lower()
        assert "проверил карточки всех найденных вариантов" not in result.text.lower()
        assert "для всех найденных вариантов" in result.text.lower()
        assert "ссылка на товар:" in result.text.lower()
        assert len(result.citations) == 1
        assert result.citations[0]["url"] in {
            product.source_url for product in products
        }
        assert not client.calls


def test_kaspersky_price_and_fstec_request_reports_both_unverified_facts(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/kaspersky/endpoint/"

    async def search_store(query, *, client=None, limit=3):
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="Kaspersky Endpoint Security",
                source_url=store_url,
                text="Защита рабочих станций и серверов.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="kaspersky-price-fstec", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient(
            [],
            "Продукт сертифицирован ФСТЭК. Цена составляет 999 рублей.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Сколько стоит Kaspersky Endpoint Security для 100 пользователей "
                "на 3 года и есть ли сертификат ФСТЭК?",
                client,
            )
        )

        assert "сертифицирован" not in result.text.lower()
        assert "999" not in result.text
        assert "фстэк" in result.text.lower()
        assert "новая лицензия или продление" in result.text.lower()
        assert any(citation["url"] == store_url for citation in result.citations)


def test_agent_does_not_invent_anydesk_price_missing_from_store_page(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/anydesk/solo/"

    async def search_store(query, *, client=None, limit=3):
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="AnyDesk Solo",
                source_url=store_url,
                text="Solo is intended for individual entrepreneurs without employees.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="anydesk-unpriced", status="open")
        db.add(conversation)
        db.commit()

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Сколько стоит AnyDesk Solo для 1 пользователя на 1 год?",
                ScriptedToolClient([], "Цена составляет 999 рублей."),
            )
        )

        assert "999" not in result.text
        assert "цен" in result.text.lower()
        assert any(citation["url"] == store_url for citation in result.citations)


def test_agent_does_not_apply_store_price_to_a_different_license_term(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/acronis/advanced/"

    async def search_store(query, *, client=None, limit=3):
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="Acronis Advanced",
                source_url=store_url,
                text="Для 50 пользователей на 1 год. Цена: 1000 рублей.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="wrong-store-price-term", status="open")
        db.add(conversation)
        db.commit()

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Сколько стоит Acronis Advanced для 100 пользователей на 3 года?",
                ScriptedToolClient([], "Цена составляет 1000 рублей на 3 года."),
            )
        )

        assert "1000" not in result.text
        assert "нет подтверждённой цены для запрошенной конфигурации" in result.text.lower()
        assert any(citation["url"] == store_url for citation in result.citations)


def test_agent_can_search_official_store_when_model_requests_it(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    store_url = "https://store.softline.ru/anydesk/solo/"

    async def search_store(query, *, client=None, limit=3):
        assert query == "AnyDesk"
        return StoreSearchResponse(
            status="complete",
            results=[StoreSearchEvidence(
                title="AnyDesk Solo",
                source_url=store_url,
                text="Solo is intended for individual entrepreneurs without employees.",
                checked_at=datetime.utcnow(),
            )],
        )

    monkeypatch.setattr(
        orchestrator, "search_store_products", search_store, raising=False
    )
    with Session(engine) as db:
        conversation = Conversation(session_token="model-store-search", status="open")
        db.add(conversation)
        db.commit()
        client = ScriptedToolClient(
            [[_tool_call(
                "search_store_products",
                {"query": "AnyDesk", "limit": 3},
            )]],
            "На странице AnyDesk Solo указаны условия для ИП без сотрудников.",
        )

        result = asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Подскажите условия лицензирования.",
                client,
            )
        )

        assert result.text == client.answer
        assert result.citations == [{"title": "AnyDesk Solo", "url": store_url}]

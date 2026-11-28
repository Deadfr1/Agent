import asyncio
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models
from app.agent.orchestrator import run_turn
from app.db import Base
from app.models import Conversation, KbChunk, LlmUsage, Product, QuoteDraft
from app.search import ensure_search_indexes


CASES_PATH = Path(__file__).parent / "evals" / "grounded_support_cases.jsonl"
REQUIRED_CATEGORIES = {
    "exact_sku",
    "price",
    "ambiguity",
    "delivery",
    "payment",
    "refund",
    "softline_docs_domain_separation",
    "unavailable_evidence",
    "source_freshness",
    "citation",
    "escalation",
    "safe_quote_drafting",
}


def _load_cases():
    return [
        json.loads(line)
        for line in CASES_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _add_evidence(db, evidence):
    products = []
    for item in evidence:
        if item["type"] == "product":
            product = Product(
                source_key=item["source_key"],
                sku=item["sku"],
                title=item["title"],
                price=Decimal(item["price"]),
                currency=item["currency"],
                source_url=item["source_url"],
                attributes={
                    "catalog_source": "softline_yml",
                    "catalog_active": True,
                },
            )
            db.add(product)
            products.append(product)
        else:
            db.add(
                KbChunk(
                    title=item["title"],
                    source_url=item["source_url"],
                    text=item["text"],
                    metadata_json=item["metadata"],
                    imported_at=(
                        datetime.fromisoformat(item["imported_at"])
                        if "imported_at" in item
                        else datetime.utcnow()
                    ),
                )
            )
    db.flush()
    return products


class EvaluationClient:
    def __init__(self, case, product_id=None):
        self.case = case
        self.product_id = product_id
        self.calls = []

    async def complete(self, messages, tools):
        self.calls.append(messages)
        if len(self.calls) == 1:
            arguments = dict(self.case["arguments"])
            if arguments.get("items"):
                arguments["items"] = [
                    {
                        **item,
                        "product_id": self.product_id,
                    }
                    if item.get("product_id") == "$product_id"
                    else item
                    for item in arguments["items"]
                ]
            return SimpleNamespace(
                content=None,
                tool_calls=[
                    {
                        "id": self.case["id"],
                        "function": {
                            "name": self.case["tool"],
                            "arguments": json.dumps(arguments),
                        },
                    }
                ],
                model="fake/evaluation",
                input_tokens=100,
                output_tokens=20,
            )
        return SimpleNamespace(
            content=self.case["model_response"],
            tool_calls=[],
            model="fake/evaluation",
            input_tokens=50,
            output_tokens=10,
        )


def test_evaluation_cases_cover_required_support_intents():
    cases = _load_cases()
    assert {case["category"] for case in cases} == REQUIRED_CATEGORIES
    assert len({case["id"] for case in cases}) == len(cases)


@pytest.mark.parametrize("case", _load_cases(), ids=lambda case: case["id"])
def test_grounded_evaluation_case(case):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(
            session_token=f"evaluation-{case['id']}",
            status="open",
        )
        db.add(conversation)
        products = _add_evidence(db, case["evidence"])
        db.commit()
        client = EvaluationClient(
            case,
            product_id=products[0].id if products else None,
        )

        result = asyncio.run(
            run_turn(db, conversation.id, case["question"], client)
        )

        assert result.status == case.get("expected_status", "open")
        if "expected_answer_contains" in case:
            assert case["expected_answer_contains"].lower() in result.text.lower()
        if "expected_answer_excludes" in case:
            assert case["expected_answer_excludes"].lower() not in result.text.lower()
        assert {
            citation["url"] for citation in result.citations
        } == set(case.get("expected_citations", []))

        if len(client.calls) > 1:
            tool_messages = [
                message
                for message in client.calls[1]
                if message["role"] == "tool"
                and message["tool_call_id"] == case["id"]
            ]
            assert len(tool_messages) == 1
            tool_result = json.loads(tool_messages[0]["content"])
            if "expected_evidence_contains" in case:
                assert case["expected_evidence_contains"].lower() in json.dumps(
                    tool_result,
                    ensure_ascii=False,
                ).lower()
            if "expected_evidence_count" in case:
                assert len(tool_result) == case["expected_evidence_count"]
            if case["category"] == "unavailable_evidence":
                assert tool_result == {"status": "no_evidence", "results": []}

        if "expected_quote_status" in case:
            quote = db.get(QuoteDraft, result.quote_draft_id)
            assert quote.status == case["expected_quote_status"]
            assert (
                db.get(Conversation, conversation.id).state["pending_quote_id"]
                == quote.id
            )
        if case["category"] == "source_freshness":
            assert "2025-01-01" in json.dumps(tool_result)
        if case["category"] == "escalation":
            assert db.get(Conversation, conversation.id).state["escalation_reason"] == (
                "evaluation_escalation"
            )

    engine.dispose()


def test_each_model_call_records_usage_cost_and_latency(monkeypatch):
    model_call_model = getattr(models, "ModelCall", None)
    assert model_call_model is not None, "ModelCall telemetry has not been added"
    monkeypatch.setenv("INPUT_TOKEN_RATE", "0.15")
    monkeypatch.setenv("OUTPUT_TOKEN_RATE", "0.60")
    monkeypatch.setenv(
        "MODEL_RATE_VERSION",
        "openrouter-openai-gpt-4o-mini-2026-11-26",
    )

    class TelemetryClient:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content=None,
                    tool_calls=[{
                        "id": "telemetry-search",
                        "function": {
                            "name": "search_products",
                            "arguments": json.dumps({
                                "query": "EVAL-TELEMETRY",
                                "filters": {},
                                "limit": 5,
                            }),
                        },
                    }],
                    model="openai/gpt-4o-mini",
                    input_tokens=1000,
                    output_tokens=200,
                )
            return SimpleNamespace(
                content="The evaluation item was found.",
                tool_calls=[],
                model="openai/gpt-4o-mini",
                input_tokens=500,
                output_tokens=100,
            )

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    ensure_search_indexes(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="telemetry-evaluation")
        product = Product(
            source_key="eval-telemetry",
            sku="EVAL-TELEMETRY",
            title="Synthetic telemetry product",
            source_url="https://store.softline.ru/eval/telemetry",
            attributes={
                "catalog_source": "softline_yml",
                "catalog_active": True,
            },
        )
        db.add_all([conversation, product])
        db.commit()

        asyncio.run(
            run_turn(
                db,
                conversation.id,
                "Find EVAL-TELEMETRY",
                TelemetryClient(),
            )
        )

        calls = (
            db.query(model_call_model)
            .order_by(model_call_model.id)
            .all()
        )
        assert len(calls) == 2
        assert [call.input_tokens for call in calls] == [1000, 500]
        assert [call.output_tokens for call in calls] == [200, 100]
        assert [call.tool_call_count for call in calls] == [1, 0]
        assert all(call.latency_ms >= 0 for call in calls)
        assert all(
            call.rate_version == "openrouter-openai-gpt-4o-mini-2026-11-26"
            for call in calls
        )
        assert [call.input_rate_per_million for call in calls] == [
            Decimal("0.15"),
            Decimal("0.15"),
        ]
        assert [call.output_rate_per_million for call in calls] == [
            Decimal("0.60"),
            Decimal("0.60"),
        ]
        assert [call.cost for call in calls] == [
            Decimal("0.00027"),
            Decimal("0.000135"),
        ]
        assert db.query(LlmUsage).filter_by(conversation_id=conversation.id).count() == 2
    engine.dispose()


def test_zero_token_rates_are_marked_unconfigured(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("INPUT_TOKEN_RATE", "0")
    monkeypatch.setenv("OUTPUT_TOKEN_RATE", "0")
    monkeypatch.setenv("MODEL_RATE_VERSION", "stale-price-version")

    assert get_settings().model_rate_version == "unconfigured"


def test_configured_rates_do_not_keep_an_unconfigured_version(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("INPUT_TOKEN_RATE", "0.15")
    monkeypatch.setenv("OUTPUT_TOKEN_RATE", "0.60")
    monkeypatch.setenv("MODEL_RATE_VERSION", "unconfigured")

    assert get_settings().model_rate_version == "custom-unversioned"


def test_configured_rates_use_a_custom_label_when_no_version_is_set(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("INPUT_TOKEN_RATE", "0.15")
    monkeypatch.setenv("OUTPUT_TOKEN_RATE", "0.60")
    monkeypatch.delenv("MODEL_RATE_VERSION", raising=False)

    assert get_settings().model_rate_version == "custom-unversioned"


@pytest.mark.parametrize("rate", ["-0.1", "nan", "inf"])
@pytest.mark.parametrize("variable", ["INPUT_TOKEN_RATE", "OUTPUT_TOKEN_RATE"])
def test_invalid_token_rates_are_rejected(monkeypatch, rate, variable):
    from app.config import get_settings

    monkeypatch.setenv(variable, rate)

    with pytest.raises(ValueError, match=variable):
        get_settings()


def test_failed_model_request_is_recorded_and_still_propagates():
    model_call_model = getattr(models, "ModelCall", None)
    assert model_call_model is not None

    class FailedClient:
        async def complete(self, messages, tools):
            raise RuntimeError("provider unavailable")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        conversation = Conversation(session_token="failed-model-request")
        db.add(conversation)
        db.commit()

        with pytest.raises(RuntimeError, match="provider unavailable"):
            asyncio.run(
                run_turn(
                    db,
                    conversation.id,
                    "Test failed provider call",
                    FailedClient(),
                )
            )

        call = db.query(model_call_model).one()
        assert call.status == "failed"
        assert call.error_type == "RuntimeError"
        assert call.latency_ms >= 0
        assert call.cost == Decimal("0")
    engine.dispose()

import asyncio

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.agent.orchestrator import run_turn
from app.db import Base
from app.models import Conversation, Product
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
            Product(source_key="m1", sku="MS365", title="Microsoft 365", vendor="Microsoft"),
        ])
        db.commit()

        result = asyncio.run(run_turn(
            db,
            conversation.id,
            "Нужен Microsoft 365, моя почта user@example.ru",
            FakeClient(),
        ))
        assert result.text == "Найден Microsoft 365."
        assert db.get(Conversation, conversation.id).status == "open"

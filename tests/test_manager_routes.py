from fastapi.testclient import TestClient

from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import Conversation


def test_manager_auth_queue_takeover_and_close():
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
    assert client.get("/api/manager/conversations").status_code == 401

    auth = ("manager", "demo")
    queue = client.get("/api/manager/conversations", auth=auth)
    assert queue.status_code == 200
    assert any(item["id"] == conversation_id for item in queue.json())

    takeover = client.post(
        f"/api/manager/conversations/{conversation_id}/takeover",
        auth=auth,
    )
    assert takeover.json()["status"] == "manager_assigned"

    close = client.post(
        f"/api/manager/conversations/{conversation_id}/close",
        auth=auth,
    )
    assert close.json()["status"] == "closed"

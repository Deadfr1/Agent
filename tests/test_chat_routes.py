from fastapi.testclient import TestClient

from app.db import Base, engine
from app.main import app


def test_health_and_chat_page():
    Base.metadata.create_all(engine)
    client = TestClient(app)
    assert client.get("/health").json() == {"status": "ok"}
    response = client.get("/chat")
    assert response.status_code == 200

from fastapi.testclient import TestClient

from app.db import Base, engine
from app.main import app


def test_workspace_links_to_standalone_screens():
    Base.metadata.create_all(engine)
    client = TestClient(app)

    response = client.get("/workspace")

    assert response.status_code == 200
    assert 'href="/manager"' in response.text
    assert 'href="/chat"' in response.text
    assert "<iframe" not in response.text
    manager = client.get("/manager")
    assert manager.status_code == 200
    assert 'type="password"' not in manager.text
    assert client.get("/chat").status_code == 200

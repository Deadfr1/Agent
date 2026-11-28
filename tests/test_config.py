from app.config import get_settings


def test_database_url_defaults_to_the_full_local_catalog(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    settings = get_settings()

    assert settings.database_url == "sqlite:///./real-data-ui-live.sqlite"


def test_openrouter_proxy_defaults_to_unset(monkeypatch):
    monkeypatch.delenv("OPENROUTER_PROXY", raising=False)

    settings = get_settings()

    assert settings.openrouter_proxy == ""

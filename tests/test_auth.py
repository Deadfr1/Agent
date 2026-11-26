import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from httpx2 import MockTransport, Response
from joserfc import jwt
from joserfc.jwk import RSAKey

from app.main import create_app


def _configure_oidc(
    monkeypatch,
    email="manager@example.com",
    issuer="https://identity.example",
):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.setenv("OIDC_ISSUER", issuer)
    monkeypatch.setenv("OIDC_CLIENT_ID", "support-agent")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("OIDC_REDIRECT_URL", "https://support.example/auth/callback")
    monkeypatch.setenv("OIDC_SIGNING_SECRET", "test-signing-secret-that-is-long-enough")
    monkeypatch.setenv("PILOT_MANAGER_EMAILS", email)


def _mock_oidc_provider(
    monkeypatch,
    email,
    issuer="https://identity.example",
    claim_overrides=None,
):
    from app import auth
    from authlib.integrations.starlette_client import OAuth

    provider_base = issuer.rstrip("/")
    signing_key = RSAKey.generate_key(
        2048,
        parameters={"kid": "mock-key", "use": "sig"},
    )
    nonce = None

    async def handle_provider_request(request):
        nonlocal nonce
        if request.url.path == "/.well-known/openid-configuration":
            return Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": f"{provider_base}/authorize",
                    "token_endpoint": f"{provider_base}/token",
                    "jwks_uri": f"{provider_base}/jwks",
                    "id_token_signing_alg_values_supported": ["RS256"],
                },
            )
        if request.url.path == "/token":
            claims = {
                "iss": issuer,
                "sub": "pilot-manager",
                "aud": "support-agent",
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "nonce": nonce,
                "email": email,
                "email_verified": True,
            }
            claims.update(claim_overrides or {})
            token = jwt.encode(
                {"alg": "RS256", "kid": "mock-key"},
                claims,
                signing_key,
            )
            return Response(
                200,
                json={
                    "access_token": "mock-access-token",
                    "token_type": "Bearer",
                    "expires_in": 300,
                    "id_token": token,
                },
            )
        if request.url.path == "/jwks":
            return Response(
                200,
                json={"keys": [signing_key.as_dict(private=False)]},
            )
        raise AssertionError(f"Unexpected OIDC request: {request.method} {request.url}")

    transport = MockTransport(handle_provider_request)

    def get_test_oidc_client():
        oauth = OAuth()
        return oauth.register(
            name="softline_oidc",
            client_id="support-agent",
            client_secret="client-secret",
            server_metadata_url=(
                f"{provider_base}/.well-known/openid-configuration"
            ),
            client_kwargs={
                "scope": "openid email profile",
                "transport": transport,
            },
        )

    monkeypatch.setattr(auth, "get_oidc_client", get_test_oidc_client)

    def set_nonce(value):
        nonlocal nonce
        nonce = value

    return set_nonce


def test_local_mode_keeps_customer_and_manager_screens_passwordless(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("AUTH_MODE", "disabled")

    with TestClient(create_app(), follow_redirects=False) as client:
        assert client.get("/chat").status_code == 200
        assert client.get("/manager").status_code == 200
        assert client.get("/api/manager/conversations").status_code == 200
        assert client.get("/auth/callback?code=unused&state=unused").status_code == 303


def test_pilot_rejects_anonymous_manager_access(monkeypatch):
    _configure_oidc(monkeypatch)

    with TestClient(create_app(), follow_redirects=False) as client:
        page = client.get("/manager")
        manager_requests = [
            client.get("/api/manager/conversations"),
            client.get("/api/manager/conversations/1"),
            client.post("/api/manager/conversations/1/takeover"),
            client.post(
                "/api/manager/conversations/1/messages",
                json={"text": "test"},
            ),
            client.post("/api/manager/conversations/1/close"),
        ]

    assert page.status_code in {302, 303}
    assert page.headers["location"] == "/auth/login"
    assert [response.status_code for response in manager_requests] == [401] * 5


def test_oidc_login_callback_allows_configured_manager(monkeypatch):
    issuer = "https://identity.example/"
    _configure_oidc(monkeypatch, issuer=issuer)
    set_nonce = _mock_oidc_provider(monkeypatch, "manager@example.com", issuer)
    with TestClient(
        create_app(),
        base_url="https://support.example",
        follow_redirects=False,
    ) as client:
        login = client.get("/auth/login")
        query = parse_qs(urlparse(login.headers["location"]).query)
        state = query["state"][0]
        set_nonce(query["nonce"][0])
        callback = client.get(f"/auth/callback?code=valid&state={state}")
        manager_api = client.get("/api/manager/conversations")

    assert callback.status_code in {302, 303}
    assert callback.headers["location"] == "/manager"
    assert manager_api.status_code == 200


def test_oidc_rejects_email_outside_manager_allowlist(monkeypatch):
    _configure_oidc(monkeypatch)
    set_nonce = _mock_oidc_provider(monkeypatch, "intruder@example.com")
    with TestClient(
        create_app(),
        base_url="https://support.example",
        follow_redirects=False,
    ) as client:
        login = client.get("/auth/login")
        query = parse_qs(urlparse(login.headers["location"]).query)
        state = query["state"][0]
        set_nonce(query["nonce"][0])
        callback = client.get(f"/auth/callback?code=valid&state={state}")

    assert callback.status_code == 403


def test_oidc_rejects_invalid_id_token_claims(monkeypatch):
    _configure_oidc(monkeypatch)
    set_nonce = _mock_oidc_provider(
        monkeypatch,
        "manager@example.com",
        claim_overrides={"aud": "different-client"},
    )
    with TestClient(
        create_app(),
        base_url="https://support.example",
        follow_redirects=False,
    ) as client:
        login = client.get("/auth/login")
        query = parse_qs(urlparse(login.headers["location"]).query)
        state = query["state"][0]
        set_nonce(query["nonce"][0])
        callback = client.get(f"/auth/callback?code=valid&state={state}")

    assert callback.status_code == 400


def test_oidc_startup_requires_all_security_settings(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    monkeypatch.delenv("OIDC_CLIENT_ID", raising=False)

    with pytest.raises(RuntimeError, match="OIDC"):
        with TestClient(create_app()):
            pass


def test_disabled_auth_is_rejected_outside_development(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "disabled")

    with pytest.raises(RuntimeError, match="only in development"):
        with TestClient(create_app()):
            pass

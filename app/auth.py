from collections.abc import Mapping
from urllib.parse import urlsplit

from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from joserfc.errors import JoseError

from app.config import Settings, get_settings

router = APIRouter(prefix="/auth")
oauth = OAuth()


def validate_auth_settings(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    if settings.auth_mode == "disabled":
        if settings.app_env != "development":
            raise RuntimeError("AUTH_MODE=disabled is allowed only in development")
        return
    if settings.auth_mode != "oidc":
        raise RuntimeError("AUTH_MODE must be 'disabled' or 'oidc'")

    required = {
        "OIDC_ISSUER": settings.oidc_issuer,
        "OIDC_CLIENT_ID": settings.oidc_client_id,
        "OIDC_CLIENT_SECRET": settings.oidc_client_secret,
        "OIDC_REDIRECT_URL": settings.oidc_redirect_url,
        "OIDC_SIGNING_SECRET": settings.oidc_signing_secret,
        "PILOT_MANAGER_EMAILS": settings.pilot_manager_emails,
    }
    missing = [key for key, value in required.items() if not value]
    if missing:
        raise RuntimeError(f"OIDC configuration is incomplete: {', '.join(missing)}")
    issuer = urlsplit(settings.oidc_issuer)
    if (
        issuer.scheme != "https"
        or not issuer.netloc
        or issuer.username
        or issuer.password
        or issuer.query
        or issuer.fragment
    ):
        raise RuntimeError("OIDC_ISSUER must use HTTPS")
    redirect_url = urlsplit(settings.oidc_redirect_url)
    if (
        redirect_url.scheme != "https"
        or not redirect_url.netloc
        or redirect_url.username
        or redirect_url.password
        or redirect_url.path.rstrip("/") != "/auth/callback"
        or redirect_url.fragment
    ):
        raise RuntimeError(
            "OIDC_REDIRECT_URL must be an absolute HTTPS /auth/callback URL"
        )
    if len(settings.oidc_signing_secret) < 32:
        raise RuntimeError("OIDC_SIGNING_SECRET must contain at least 32 characters")


def get_oidc_client():
    settings = get_settings()
    return oauth.register(
        name="softline_oidc",
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret,
        server_metadata_url=(
            f"{settings.oidc_issuer.rstrip('/')}/.well-known/openid-configuration"
        ),
        client_kwargs={"scope": "openid email profile"},
    )


def is_manager_authenticated(request: Request) -> bool:
    settings = get_settings()
    if settings.auth_mode == "disabled":
        return True
    email = request.session.get("manager_email")
    return (
        isinstance(email, str)
        and email.lower() in settings.pilot_manager_emails
    )


async def require_manager(request: Request) -> None:
    if not is_manager_authenticated(request):
        raise HTTPException(status_code=401, detail="Manager authentication required")


@router.get("/login")
async def login(request: Request):
    settings = get_settings()
    if settings.auth_mode == "disabled":
        return RedirectResponse("/manager", status_code=303)
    return await get_oidc_client().authorize_redirect(
        request,
        settings.oidc_redirect_url,
    )


@router.get("/callback")
async def callback(request: Request):
    settings = get_settings()
    if settings.auth_mode == "disabled":
        return RedirectResponse("/manager", status_code=303)
    try:
        token = await get_oidc_client().authorize_access_token(request)
    except (OAuthError, JoseError) as error:
        raise HTTPException(status_code=400, detail="OIDC authentication failed") from error

    userinfo = token.get("userinfo")
    if not isinstance(userinfo, Mapping):
        raise HTTPException(status_code=401, detail="OIDC user information is missing")

    audience = userinfo.get("aud")
    audiences = audience if isinstance(audience, (list, tuple)) else (audience,)
    email = userinfo.get("email")
    if (
        userinfo.get("iss") != settings.oidc_issuer
        or settings.oidc_client_id not in audiences
        or userinfo.get("email_verified") is not True
        or not isinstance(email, str)
        or email.lower() not in settings.pilot_manager_emails
    ):
        request.session.clear()
        raise HTTPException(status_code=403, detail="Manager access is not allowed")

    request.session.clear()
    request.session["manager_email"] = email.lower()
    return RedirectResponse("/manager", status_code=303)

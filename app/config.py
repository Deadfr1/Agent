import math
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

_DEFAULT_KB_URLS = (
    "https://docs.softline.com/ru-ru/",
    "https://store.softline.ru/delivery_info/",
)


def _read_token_rate(name: str) -> float:
    try:
        rate = float(os.getenv(name, "0"))
    except ValueError as error:
        raise ValueError(f"{name} must be a finite non-negative number") from error
    if not math.isfinite(rate) or rate < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return rate


@dataclass(frozen=True)
class Settings:
    app_env: str
    auth_mode: str
    database_url: str
    secret_key: str
    oidc_issuer: str
    oidc_client_id: str
    oidc_client_secret: str
    oidc_redirect_url: str
    oidc_signing_secret: str
    pilot_manager_emails: tuple[str, ...]
    openrouter_api_key: str
    openrouter_model: str
    openrouter_proxy: str
    openrouter_timeout: float
    openrouter_max_output_tokens: int
    input_token_rate: float
    output_token_rate: float
    model_rate_version: str
    feed_url: str
    catalog_refresh_interval_hours: float
    kb_urls: tuple[str, ...]
    kb_max_pages: int
    kb_max_depth: int
    dialog_examples_dir: str


def get_settings() -> Settings:
    input_token_rate = _read_token_rate("INPUT_TOKEN_RATE")
    output_token_rate = _read_token_rate("OUTPUT_TOKEN_RATE")
    rate_version = os.getenv("MODEL_RATE_VERSION", "").strip()
    if input_token_rate == 0 and output_token_rate == 0:
        rate_version = "unconfigured"
    elif not rate_version or rate_version.lower() == "unconfigured":
        rate_version = "custom-unversioned"
    configured_kb_urls = os.getenv("KB_URLS", "").strip()
    kb_urls = tuple(
        url.strip()
        for url in (
            configured_kb_urls.split(",")
            if configured_kb_urls
            else _DEFAULT_KB_URLS
        )
        if url.strip()
    )
    return Settings(
        app_env=os.getenv("APP_ENV", "development").strip().lower(),
        auth_mode=os.getenv("AUTH_MODE", "disabled").strip().lower(),
        database_url=os.getenv(
            "DATABASE_URL",
            "sqlite:///./real-data-ui-live.sqlite",
        ),
        secret_key=os.getenv("SECRET_KEY", "change-me"),
        oidc_issuer=os.getenv("OIDC_ISSUER", "").strip(),
        oidc_client_id=os.getenv("OIDC_CLIENT_ID", "").strip(),
        oidc_client_secret=os.getenv("OIDC_CLIENT_SECRET", ""),
        oidc_redirect_url=os.getenv("OIDC_REDIRECT_URL", "").strip(),
        oidc_signing_secret=os.getenv("OIDC_SIGNING_SECRET", ""),
        pilot_manager_emails=tuple(
            email.strip().lower()
            for email in os.getenv("PILOT_MANAGER_EMAILS", "").split(",")
            if email.strip()
        ),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
        openrouter_model=os.getenv("OPENROUTER_MODEL", ""),
        openrouter_proxy=os.getenv("OPENROUTER_PROXY", "").strip(),
        openrouter_timeout=float(os.getenv("OPENROUTER_TIMEOUT", "30")),
        openrouter_max_output_tokens=int(
            os.getenv("OPENROUTER_MAX_OUTPUT_TOKENS", "2048")
        ),
        input_token_rate=input_token_rate,
        output_token_rate=output_token_rate,
        model_rate_version=rate_version,
        feed_url=os.getenv("FEED_URL", "https://store.softline.ru/feeds/Softline.yml.gz"),
        catalog_refresh_interval_hours=float(
            os.getenv("CATALOG_REFRESH_INTERVAL_HOURS", "6")
        ),
        kb_urls=kb_urls,
        kb_max_pages=int(os.getenv("KB_MAX_PAGES", "1000")),
        kb_max_depth=int(os.getenv("KB_MAX_DEPTH", "8")),
        dialog_examples_dir=os.getenv("DIALOG_EXAMPLES_DIR", "data/dialogues"),
    )

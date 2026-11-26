import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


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
    openrouter_timeout: float
    input_token_rate: float
    output_token_rate: float
    feed_url: str
    kb_urls: tuple[str, ...]
    kb_max_pages: int
    kb_max_depth: int
    dialog_examples_dir: str


def get_settings() -> Settings:
    kb_urls = tuple(
        url.strip()
        for url in os.getenv("KB_URLS", "").split(",")
        if url.strip()
    )
    return Settings(
        app_env=os.getenv("APP_ENV", "development").strip().lower(),
        auth_mode=os.getenv("AUTH_MODE", "disabled").strip().lower(),
        database_url=os.getenv("DATABASE_URL", "sqlite:///./support_agent.db"),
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
        openrouter_timeout=float(os.getenv("OPENROUTER_TIMEOUT", "30")),
        input_token_rate=float(os.getenv("INPUT_TOKEN_RATE", "0")),
        output_token_rate=float(os.getenv("OUTPUT_TOKEN_RATE", "0")),
        feed_url=os.getenv("FEED_URL", "https://store.softline.ru/feeds/Softline.yml.gz"),
        kb_urls=kb_urls,
        kb_max_pages=int(os.getenv("KB_MAX_PAGES", "1000")),
        kb_max_depth=int(os.getenv("KB_MAX_DEPTH", "8")),
        dialog_examples_dir=os.getenv("DIALOG_EXAMPLES_DIR", "data/dialogues"),
    )

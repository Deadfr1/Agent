from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from starlette.middleware.sessions import SessionMiddleware

from app.auth import router as auth_router, validate_auth_settings
from app.config import get_settings
from app.db import Base, engine
from app.search import ensure_search_indexes

# Импортируем модели, чтобы они зарегистрировались в Base.metadata
from app import models  # noqa: F401


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        validate_auth_settings(settings)
        Base.metadata.create_all(bind=engine)
        ensure_search_indexes(engine)
        yield
        engine.dispose()

    application = FastAPI(title="Support Agent", lifespan=lifespan)
    session_secret = (
        settings.oidc_signing_secret
        if settings.auth_mode == "oidc" and settings.oidc_signing_secret
        else settings.secret_key
    )
    application.add_middleware(
        SessionMiddleware,
        secret_key=session_secret,
        same_site="lax",
        https_only=settings.app_env != "development",
    )
    application.mount("/static", StaticFiles(directory="app/static"), name="static")
    application.include_router(auth_router)

    from app.routes import router as chat_router

    application.include_router(chat_router)

    @application.get("/health")
    async def health():
        return {"status": "ok"}

    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
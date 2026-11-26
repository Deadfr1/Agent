import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from app.db import engine, Base
from app.search import ensure_search_indexes

# Импортируем модели, чтобы они зарегистрировались в Base.metadata
from app import models  # noqa: F401


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: создаём таблицы
    Base.metadata.create_all(bind=engine)
    ensure_search_indexes(engine)
    yield
    # Shutdown: можно закрыть пул соединений
    engine.dispose()


app = FastAPI(title="Support Agent", lifespan=lifespan)

# Статические файлы
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Шаблоны
templates = Jinja2Templates(directory="app/templates")
from app.routes import router as chat_router
app.include_router(chat_router)


@app.get("/health")
async def health():
    return {"status": "ok"}


# Подключение роутеров будет в Task 8/9
# from app.routes import router as chat_router
# app.include_router(chat_router)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
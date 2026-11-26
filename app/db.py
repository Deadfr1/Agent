import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

# Получаем DATABASE_URL из переменной окружения
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://user:password@localhost/support_agent")

# Создаём движок
engine = create_engine(DATABASE_URL, echo=False, future=True)

# Создаём фабрику сессий
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

# Базовый класс для всех моделей
Base = declarative_base()
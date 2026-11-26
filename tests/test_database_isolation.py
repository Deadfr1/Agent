from pathlib import Path
import tempfile

from app.db import SessionLocal, engine
from app.models import Product


def test_global_engine_uses_temporary_database():
    database_path = Path(engine.url.database).resolve()
    temporary_root = Path(tempfile.gettempdir()).resolve()

    assert database_path != Path("support_agent.db").resolve()
    assert str(database_path).startswith(str(temporary_root))


def test_global_database_starts_empty():
    with SessionLocal() as session:
        assert session.query(Product).count() == 0

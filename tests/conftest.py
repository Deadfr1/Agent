import os
import tempfile
from pathlib import Path

import pytest


_test_database_directory = tempfile.TemporaryDirectory(prefix="support-agent-tests-")
_test_database_path = Path(_test_database_directory.name, "support_agent_test.sqlite")
os.environ["DATABASE_URL"] = f"sqlite:///{_test_database_path.as_posix()}"


@pytest.fixture(autouse=True)
def reset_application_database():
    from app import models  # noqa: F401
    from app.db import Base, engine

    if engine.dialect.name == "sqlite":
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE IF EXISTS product_search")
            connection.exec_driver_sql("DROP TABLE IF EXISTS knowledge_search")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    if engine.dialect.name == "sqlite":
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE IF EXISTS product_search")
            connection.exec_driver_sql("DROP TABLE IF EXISTS knowledge_search")
    Base.metadata.drop_all(bind=engine)


def pytest_unconfigure(config):
    from app.db import engine

    engine.dispose()
    _test_database_directory.cleanup()

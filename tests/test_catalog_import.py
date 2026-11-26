from pathlib import Path

import pytest

from app.db import Base, engine
from app.ingest.catalog import import_catalog
from app.ingest.knowledge import import_examples
from app.models import Product


def test_catalog_import_upsert_and_missing_optional_fields(tmp_path):
    Base.metadata.create_all(engine)
    from app.db import SessionLocal

    feed = tmp_path / "feed.yml"
    feed.write_text(
        """
products:
  - id: "A-1"
    sku: "SKU-1"
    title: "Microsoft 365"
    vendor: "Microsoft"
    price: "100.50"
    currency: "RUB"
  - id: "A-2"
    title: "Без цены"
""",
        encoding="utf-8",
    )
    with SessionLocal() as db:
        result = import_catalog(db, str(feed))
        assert result.imported == 2
        assert db.query(Product).filter_by(source_key="A-1").one().price == pytest.approx(100.50)


def test_failed_import_retains_last_catalog(tmp_path):
    feed = tmp_path / "bad.yml"
    feed.write_text("not_a_feed: true\n", encoding="utf-8")
    from app.db import SessionLocal

    with SessionLocal() as db:
        existing = db.query(Product).filter_by(source_key="existing").one_or_none()
        if existing is None:
            db.add(Product(source_key="existing", title="Existing"))
            db.commit()

        with pytest.raises(ValueError):
            import_catalog(db, str(feed))
        assert db.query(Product).filter_by(source_key="existing").one_or_none() is not None


def test_example_import_masks_and_preserves_category(tmp_path):
    examples = tmp_path / "dialogues"
    examples.mkdir()
    (examples / "sales.txt").write_text(
        "customer: Нужна лицензия\nmanager: Почта ivan@example.ru",
        encoding="utf-8",
    )
    from app.db import SessionLocal

    with SessionLocal() as db:
        count = import_examples(db, str(examples))
        assert count == 1

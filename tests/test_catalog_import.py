import gzip
from decimal import Decimal

import pytest

from app.db import SessionLocal
from app.ingest.catalog import import_catalog
from app.ingest.knowledge import import_examples
from app.models import Product


def _write_feed(path, offers):
    xml = (
        "<yml_catalog><shop>"
        "<currencies><currency id='RUB' rate='1'/></currencies>"
        "<categories><category id='7'>Software</category></categories>"
        f"<offers>{offers}</offers></shop></yml_catalog>"
    )
    path.write_bytes(gzip.compress(xml.encode("utf-8")))


def _offer(offer_id, price, available="true", title="Microsoft 365"):
    return (
        f"<offer id='{offer_id}' available='{available}'>"
        f"<url>https://store.softline.ru/products/{offer_id}</url>"
        f"<price>{price}</price><currencyId>RUB</currencyId>"
        "<categoryId>7</categoryId><vendor>Microsoft</vendor>"
        "<vendorCode>SKU-1</vendorCode>"
        f"<name>{title}</name>"
        "<param name='Period'>1 year</param></offer>"
    )


def test_import_catalog_parses_gzipped_yandex_yml(tmp_path):
    feed = tmp_path / "feed.yml.gz"
    _write_feed(
        feed,
        _offer("A-1", "100.50")
        + _offer("A-2", "0", available="false", title="Без цены"),
    )

    with SessionLocal() as db:
        result = import_catalog(db, str(feed))
        assert result.created == 2
        assert result.updated == 0
        assert result.deactivated == 0
        assert len(result.checksum) == 64

        product = db.query(Product).filter_by(source_key="A-1").one()
        assert product.sku == "SKU-1"
        assert product.vendor == "Microsoft"
        assert product.category == "Software"
        assert product.price == Decimal("100.50")
        assert product.currency == "RUB"
        assert product.source_url == "https://store.softline.ru/products/A-1"
        assert product.attributes["available"] is True
        assert product.attributes["catalog_source"] == "softline_yml"
        assert product.attributes["catalog_active"] is True
        assert product.attributes["parameters"] == [{"name": "Period", "value": "1 year"}]

        unavailable = db.query(Product).filter_by(source_key="A-2").one()
        assert unavailable.attributes["available"] is False
        assert "quantity_on_hand" not in unavailable.attributes


def test_catalog_reimport_updates_offer_and_deactivates_missing_offer(tmp_path):
    first_feed = tmp_path / "first.yml.gz"
    _write_feed(first_feed, _offer("A-1", "100.50") + _offer("A-2", "200"))
    second_feed = tmp_path / "second.yml.gz"
    _write_feed(second_feed, _offer("A-1", "110.25", title="Updated Microsoft 365"))

    with SessionLocal() as db:
        import_catalog(db, str(first_feed))
        db.add(Product(
            source_key="manual-1",
            title="Manual product",
            attributes={"catalog_source": "manual"},
        ))
        db.commit()

        result = import_catalog(db, str(second_feed))
        assert result.created == 0
        assert result.updated == 1
        assert result.deactivated == 1

        updated = db.query(Product).filter_by(source_key="A-1").one()
        assert updated.title == "Updated Microsoft 365"
        assert updated.price == Decimal("110.25")
        assert updated.attributes["catalog_active"] is True
        missing = db.query(Product).filter_by(source_key="A-2").one()
        assert missing.attributes["catalog_active"] is False
        manual = db.query(Product).filter_by(source_key="manual-1").one()
        assert manual.attributes == {"catalog_source": "manual"}


def test_malformed_feed_preserves_last_good_catalog(tmp_path):
    valid_feed = tmp_path / "valid.yml.gz"
    _write_feed(valid_feed, _offer("A-1", "100.50"))
    malformed_feed = tmp_path / "malformed.yml.gz"
    malformed_feed.write_bytes(gzip.compress(b"<yml_catalog><shop><offers>"))

    with SessionLocal() as db:
        import_catalog(db, str(valid_feed))

        with pytest.raises(ValueError, match="Malformed catalog feed"):
            import_catalog(db, str(malformed_feed))

        product = db.query(Product).filter_by(source_key="A-1").one()
        assert product.price == Decimal("100.50")
        assert product.attributes["catalog_active"] is True


def test_truncated_gzip_preserves_last_good_catalog(tmp_path):
    valid_feed = tmp_path / "valid.yml.gz"
    _write_feed(valid_feed, _offer("A-1", "100.50"))
    truncated_feed = tmp_path / "truncated.yml.gz"
    truncated_feed.write_bytes(valid_feed.read_bytes()[:-8])

    with SessionLocal() as db:
        import_catalog(db, str(valid_feed))

        with pytest.raises(ValueError, match="Malformed catalog feed"):
            import_catalog(db, str(truncated_feed))

        product = db.query(Product).filter_by(source_key="A-1").one()
        assert product.price == Decimal("100.50")
        assert product.attributes["catalog_active"] is True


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


def test_catalog_reimport_preserves_cached_page_details(tmp_path):
    first_feed = tmp_path / "first.yml.gz"
    _write_feed(first_feed, _offer("A-1", "100.50"))
    second_feed = tmp_path / "second.yml.gz"
    _write_feed(second_feed, _offer("A-1", "110.25", title="Updated cartridge"))
    page_details = {
        "source_url": "https://store.softline.ru/cactus/cs-w2120a-503722/",
        "checked_at": "2026-11-27T12:00:00",
        "buyer_eligibility": {
            "allowed_buyer_types": ["individual_entrepreneur", "legal_entity"],
            "text": "Доступно только юридическим лицам и ИП",
            "source_url": "https://store.softline.ru/cactus/cs-w2120a-503722/",
        },
        "benefits": [],
        "related_products": [],
    }

    with SessionLocal() as db:
        import_catalog(db, str(first_feed))
        product = db.query(Product).filter_by(source_key="A-1").one()
        product.attributes = {**product.attributes, "page_details": page_details}
        db.commit()

        result = import_catalog(db, str(second_feed))

        updated = db.query(Product).filter_by(source_key="A-1").one()
        assert result.updated == 1
        assert updated.title == "Updated cartridge"
        assert updated.price == Decimal("110.25")
        assert updated.attributes["page_details"] == page_details

import gzip
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
import yaml
from sqlalchemy.orm import Session

from app.models import Product


@dataclass(frozen=True)
class ImportResult:
    imported: int
    updated: int = 0


def _read_source(source: str) -> bytes:
    if source.startswith(("http://", "https://")):
        response = httpx.get(source, timeout=30, follow_redirects=True)
        response.raise_for_status()
        return response.content
    path = Path(source)
    if not path.is_file():
        raise ValueError("Catalog source not found")
    return path.read_bytes()


def import_catalog(session: Session, source: str) -> ImportResult:
    raw = _read_source(source)
    if raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ValueError("Malformed catalog feed") from exc

    records = data.get("offers") if isinstance(data, dict) else None
    if records is None:
        records = data.get("products") if isinstance(data, dict) else None
    if not isinstance(records, list) or not records:
        raise ValueError("Catalog feed contains no products")

    staged: list[dict] = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Malformed catalog record")
        source_key = str(record.get("id") or record.get("offer_id") or "")
        title = str(record.get("title") or record.get("name") or "")
        if not source_key or not title:
            raise ValueError("Catalog record requires id and title")
        price = None
        if record.get("price") not in (None, ""):
            try:
                price = Decimal(str(record["price"]))
            except InvalidOperation as exc:
                raise ValueError("Malformed catalog price") from exc
        staged.append(
            {
                "source_key": source_key,
                "sku": record.get("sku") or record.get("article") or source_key,
                "title": title,
                "vendor": record.get("vendor") or record.get("brand"),
                "category": record.get("category"),
                "price": price,
                "currency": record.get("currency"),
                "source_url": record.get("url") or record.get("source_url"),
                "attributes": record.get("attributes") or {},
            }
        )

    updated = 0
    for fields in staged:
        product = session.query(Product).filter_by(source_key=fields["source_key"]).one_or_none()
        if product is None:
            product = Product(**fields)
            session.add(product)
        else:
            for name, value in fields.items():
                setattr(product, name, value)
            updated += 1
    session.commit()
    return ImportResult(imported=len(staged), updated=updated)

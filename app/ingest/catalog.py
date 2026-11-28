import gzip
import hashlib
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryFile
from typing import BinaryIO, Iterator

import httpx
from sqlalchemy.orm import Session

from app.models import Product


@dataclass(frozen=True)
class ImportResult:
    created: int
    updated: int
    deactivated: int
    checksum: str


@contextmanager
def _open_source(source: str) -> Iterator[tuple[BinaryIO, str]]:
    digest = hashlib.sha256()
    if source.startswith(("http://", "https://")):
        temporary = TemporaryFile()
        try:
            with httpx.stream("GET", source, timeout=30, follow_redirects=True) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    temporary.write(chunk)
                    digest.update(chunk)
            temporary.seek(0)
            yield temporary, digest.hexdigest()
        finally:
            temporary.close()
        return

    path = Path(source)
    if not path.is_file():
        raise ValueError("Catalog source not found")
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        stream.seek(0)
        yield stream, digest.hexdigest()


def _local_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _element_text(element: ET.Element) -> str:
    return "".join(element.itertext()).strip()


def _read_offer(element: ET.Element) -> dict:
    fields: dict[str, str] = {}
    parameters: list[dict[str, str]] = []
    source_fields: dict[str, list[str]] = {}
    mapped_fields = {"url", "price", "currencyId", "categoryId", "vendor", "vendorCode", "name"}

    for child in element:
        name = _local_name(child)
        value = _element_text(child)
        if name == "param":
            parameter_name = child.get("name")
            if parameter_name and value:
                parameters.append({"name": parameter_name, "value": value})
        elif name in mapped_fields:
            fields[name] = value
        elif value:
            source_fields.setdefault(name, []).append(value)

    available_value = element.get("available")
    if available_value is None:
        available = None
    elif available_value.lower() in {"true", "false"}:
        available = available_value.lower() == "true"
    else:
        raise ValueError("Malformed catalog availability")

    return {
        "id": element.get("id"),
        "fields": fields,
        "available": available,
        "parameters": parameters,
        "source_fields": source_fields,
    }


def _parse_feed(stream: BinaryIO) -> tuple[dict[str, str], dict[str, str], list[dict]]:
    currencies: dict[str, str] = {}
    categories: dict[str, str] = {}
    offers: list[dict] = []
    stack: list[ET.Element] = []
    root_name = None
    shop_found = False

    for event, element in ET.iterparse(stream, events=("start", "end")):
        name = _local_name(element)
        if event == "start":
            stack.append(element)
            if len(stack) == 1:
                root_name = name
            elif name == "shop":
                shop_found = True
            continue

        if name == "currency":
            currency_id = element.get("id")
            if currency_id:
                currencies[currency_id] = currency_id
        elif name == "category":
            category_id = element.get("id")
            category_name = _element_text(element)
            if category_id and category_name:
                categories[category_id] = category_name
        elif name == "offer":
            offers.append(_read_offer(element))

        if name in {"currency", "category", "offer"} and len(stack) > 1:
            stack[-2].remove(element)
        stack.pop()

    if root_name != "yml_catalog" or not shop_found or not offers:
        raise ValueError("Catalog feed contains no products")
    return currencies, categories, offers


def _stage_offer(
    record: dict,
    currencies: dict[str, str],
    categories: dict[str, str],
) -> dict:
    fields = record["fields"]
    source_key = str(record["id"] or "")
    title = fields.get("name", "")
    if not source_key or not title:
        raise ValueError("Catalog record requires id and title")

    price = None
    price_value = fields.get("price")
    if price_value:
        try:
            price = Decimal(price_value)
        except InvalidOperation as exc:
            raise ValueError("Malformed catalog price") from exc

    attributes = {
        "available": record["available"],
        "catalog_source": "softline_yml",
        "catalog_active": True,
        "parameters": record["parameters"],
    }
    if record["source_fields"]:
        attributes["source_fields"] = record["source_fields"]

    currency_id = fields.get("currencyId")
    category_id = fields.get("categoryId")
    return {
        "source_key": source_key,
        "sku": fields.get("vendorCode") or source_key,
        "title": title,
        "vendor": fields.get("vendor") or None,
        "category": categories.get(category_id, category_id),
        "price": price,
        "currency": currencies.get(currency_id, currency_id),
        "source_url": fields.get("url") or None,
        "attributes": attributes,
    }


def import_catalog(session: Session, source: str) -> ImportResult:
    with _open_source(source) as (source_stream, checksum):
        magic = source_stream.read(2)
        source_stream.seek(0)
        compressed = magic == b"\x1f\x8b"
        stream = gzip.GzipFile(fileobj=source_stream) if compressed else source_stream
        try:
            currencies, categories, records = _parse_feed(stream)
        except (ET.ParseError, OSError, EOFError, UnicodeError) as exc:
            raise ValueError("Malformed catalog feed") from exc
        finally:
            if compressed:
                stream.close()

    staged = [_stage_offer(record, currencies, categories) for record in records]
    source_keys = [fields["source_key"] for fields in staged]
    if len(source_keys) != len(set(source_keys)):
        raise ValueError("Catalog feed contains duplicate offer IDs")

    created = 0
    updated = 0
    deactivated = 0
    imported_at = datetime.utcnow()
    seen = set(source_keys)
    try:
        for fields in staged:
            product = session.query(Product).filter_by(source_key=fields["source_key"]).one_or_none()
            if product is None:
                session.add(Product(**fields, imported_at=imported_at))
                created += 1
            else:
                attributes = product.attributes if isinstance(product.attributes, dict) else {}
                if "page_details" in attributes:
                    fields["attributes"] = {
                        **fields["attributes"],
                        "page_details": attributes["page_details"],
                    }
                for name, value in fields.items():
                    setattr(product, name, value)
                product.imported_at = imported_at
                updated += 1

        for product in session.query(Product).all():
            attributes = product.attributes if isinstance(product.attributes, dict) else {}
            if (
                attributes.get("catalog_source") == "softline_yml"
                and attributes.get("catalog_active", True)
                and product.source_key not in seen
            ):
                product.attributes = {**attributes, "catalog_active": False}
                deactivated += 1

        session.commit()
    except Exception:
        session.rollback()
        raise

    return ImportResult(
        created=created,
        updated=updated,
        deactivated=deactivated,
        checksum=checksum,
    )

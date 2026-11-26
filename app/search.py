from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import KbChunk, Product


def search_products(
    session: Session,
    query: str,
    filters: dict | None = None,
    limit: int = 5,
) -> list[Product]:
    query = (query or "").strip()
    if not query:
        return []
    filters = filters or {}

    exact = (
        session.query(Product)
        .filter(or_(Product.sku == query, Product.source_key == query))
        .limit(limit)
        .all()
    )
    if exact:
        return exact

    stmt = session.query(Product)
    if filters.get("vendor"):
        stmt = stmt.filter(Product.vendor.contains(filters["vendor"]))
    if filters.get("category"):
        stmt = stmt.filter(Product.category.contains(filters["category"]))
    if filters.get("currency"):
        stmt = stmt.filter(Product.currency == filters["currency"])

    stmt = stmt.filter(
        or_(
            Product.title.contains(query),
            Product.vendor.contains(query),
            Product.category.contains(query),
            Product.sku.contains(query),
        )
    )
    return stmt.limit(limit).all()


def search_knowledge(
    session: Session,
    query: str,
    limit: int = 5,
) -> list[KbChunk]:
    query = (query or "").strip()
    if not query:
        return []
    return (
        session.query(KbChunk)
        .filter(or_(KbChunk.title.contains(query), KbChunk.text.contains(query)))
        .limit(limit)
        .all()
    )


def get_product(session: Session, product_id: int) -> dict:
    product = session.get(Product, product_id)
    if product is None:
        raise LookupError("Unknown product")
    return {
        "id": product.id,
        "sku": product.sku,
        "title": product.title,
        "vendor": product.vendor,
        "price": str(product.price) if product.price is not None else None,
        "currency": product.currency,
        "source_url": product.source_url,
        "attributes": product.attributes,
    }


def compare_products(session: Session, product_ids: list[int]) -> list[dict]:
    return [get_product(session, product_id) for product_id in product_ids]

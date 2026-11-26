import re
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.agent.evidence import KnowledgeEvidence, ProductEvidence
from app.models import KbChunk, Product


MAX_SEARCH_RESULTS = 5
_SQLITE_PRODUCT_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS product_search
USING fts5(title, vendor, category, sku, source_key)
"""
_SQLITE_KNOWLEDGE_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_search
USING fts5(title, text)
"""


def ensure_search_indexes(engine: Engine) -> None:
    if engine.dialect.name == "sqlite":
        _ensure_sqlite_indexes(engine)
    elif engine.dialect.name == "postgresql":
        _ensure_postgres_indexes(engine)
    else:
        raise ValueError(f"Unsupported search database: {engine.dialect.name}")


def _ensure_sqlite_indexes(engine: Engine) -> None:
    with engine.begin() as connection:
        products_exist = connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='product_search'"
        ).first()
        knowledge_exists = connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_search'"
        ).first()
        connection.exec_driver_sql(_SQLITE_PRODUCT_FTS)
        connection.exec_driver_sql(_SQLITE_KNOWLEDGE_FTS)
        connection.exec_driver_sql(
            """
            CREATE TRIGGER IF NOT EXISTS product_search_insert
            AFTER INSERT ON products BEGIN
                INSERT INTO product_search(rowid, title, vendor, category, sku, source_key)
                VALUES (
                    new.id, coalesce(new.title, ''), coalesce(new.vendor, ''),
                    coalesce(new.category, ''), coalesce(new.sku, ''),
                    coalesce(new.source_key, '')
                );
            END
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TRIGGER IF NOT EXISTS product_search_update
            AFTER UPDATE ON products BEGIN
                DELETE FROM product_search WHERE rowid = old.id;
                INSERT INTO product_search(rowid, title, vendor, category, sku, source_key)
                VALUES (
                    new.id, coalesce(new.title, ''), coalesce(new.vendor, ''),
                    coalesce(new.category, ''), coalesce(new.sku, ''),
                    coalesce(new.source_key, '')
                );
            END
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TRIGGER IF NOT EXISTS product_search_delete
            AFTER DELETE ON products BEGIN
                DELETE FROM product_search WHERE rowid = old.id;
            END
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TRIGGER IF NOT EXISTS knowledge_search_insert
            AFTER INSERT ON kb_chunks BEGIN
                INSERT INTO knowledge_search(rowid, title, text)
                VALUES (new.id, coalesce(new.title, ''), coalesce(new.text, ''));
            END
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TRIGGER IF NOT EXISTS knowledge_search_update
            AFTER UPDATE ON kb_chunks BEGIN
                DELETE FROM knowledge_search WHERE rowid = old.id;
                INSERT INTO knowledge_search(rowid, title, text)
                VALUES (new.id, coalesce(new.title, ''), coalesce(new.text, ''));
            END
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TRIGGER IF NOT EXISTS knowledge_search_delete
            AFTER DELETE ON kb_chunks BEGIN
                DELETE FROM knowledge_search WHERE rowid = old.id;
            END
            """
        )
        if not products_exist:
            connection.exec_driver_sql(
                """
                INSERT INTO product_search(rowid, title, vendor, category, sku, source_key)
                SELECT id, coalesce(title, ''), coalesce(vendor, ''),
                    coalesce(category, ''), coalesce(sku, ''), coalesce(source_key, '')
                FROM products
                """
            )
        if not knowledge_exists:
            connection.exec_driver_sql(
                """
                INSERT INTO knowledge_search(rowid, title, text)
                SELECT id, coalesce(title, ''), coalesce(text, '')
                FROM kb_chunks
                """
            )


def _ensure_postgres_indexes(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE INDEX IF NOT EXISTS product_search_gin_idx
            ON products USING GIN (
                to_tsvector(
                    'russian',
                    coalesce(title, '') || ' ' || coalesce(vendor, '') || ' ' ||
                    coalesce(category, '') || ' ' || coalesce(sku, '') || ' ' ||
                    coalesce(source_key, '')
                )
            )
            """
        )
        connection.exec_driver_sql(
            """
            CREATE INDEX IF NOT EXISTS knowledge_search_gin_idx
            ON kb_chunks USING GIN (
                to_tsvector('russian', coalesce(title, '') || ' ' || text)
            )
            WHERE metadata_json ->> 'kind' = 'knowledge'
            """
        )


def _search_limit(limit: int) -> int:
    return max(0, min(limit, MAX_SEARCH_RESULTS))


def _sqlite_query(query: str) -> str:
    terms = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
    return " AND ".join(f'"{term}"' for term in terms)


def _product_filters(filters: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    for key in ("vendor", "category"):
        value = filters.get(key)
        if value:
            clauses.append(f"p.{key} LIKE :{key}")
            params[key] = f"%{value}%"
    currency = filters.get("currency")
    if currency:
        clauses.append("p.currency = :currency")
        params["currency"] = currency
    return clauses, params


def _is_active(product: Product) -> bool:
    attributes = product.attributes if isinstance(product.attributes, dict) else {}
    return not (
        attributes.get("catalog_source") == "softline_yml"
        and attributes.get("catalog_active") is False
    )


def _product_evidence(product: Product) -> ProductEvidence:
    attributes = product.attributes if isinstance(product.attributes, dict) else {}
    availability = attributes.get("available")
    return ProductEvidence(
        id=product.id,
        sku=product.sku,
        title=product.title,
        vendor=product.vendor,
        category=product.category,
        price=product.price,
        currency=product.currency,
        available=availability if isinstance(availability, bool) else None,
        source_url=product.source_url,
        attributes=attributes,
        imported_at=product.imported_at,
    )


def search_products(
    session: Session,
    query: str,
    filters: dict | None = None,
    limit: int = 5,
) -> list[ProductEvidence]:
    query = (query or "").strip()
    limit = _search_limit(limit)
    if not query or not limit:
        return []

    filters = filters or {}
    exact_query = session.query(Product).filter(
        (Product.sku == query) | (Product.source_key == query)
    )
    if filters.get("vendor"):
        exact_query = exact_query.filter(Product.vendor.contains(str(filters["vendor"])))
    if filters.get("category"):
        exact_query = exact_query.filter(Product.category.contains(str(filters["category"])))
    if filters.get("currency"):
        exact_query = exact_query.filter(Product.currency == filters["currency"])

    exact_products = [
        product for product in exact_query.order_by(Product.id).all()
        if _is_active(product)
    ][:limit]
    exact_ids = [product.id for product in exact_products]
    remaining = limit - len(exact_products)
    products = list(exact_products)

    fts_query = (
        _sqlite_query(query)
        if session.get_bind().dialect.name == "sqlite"
        else query
    )
    if remaining and fts_query:
        dialect = session.get_bind().dialect.name
        if dialect == "sqlite":
            active_filter = """
                NOT (
                    coalesce(json_extract(p.attributes, '$.catalog_source'), '') = 'softline_yml'
                    AND coalesce(json_extract(p.attributes, '$.catalog_active'), 1) = 0
                )
            """
            rank = "bm25(product_search)"
            rank_direction = "ASC"
            match = "product_search MATCH :query"
        else:
            active_filter = """
                NOT (
                    coalesce(p.attributes ->> 'catalog_source', '') = 'softline_yml'
                    AND coalesce(p.attributes ->> 'catalog_active', 'true') = 'false'
                )
            """
            vector = """to_tsvector(
                'russian',
                coalesce(p.title, '') || ' ' || coalesce(p.vendor, '') || ' ' ||
                coalesce(p.category, '') || ' ' || coalesce(p.sku, '') || ' ' ||
                coalesce(p.source_key, '')
            )"""
            rank = f"ts_rank({vector}, plainto_tsquery('russian', :query))"
            rank_direction = "DESC"
            match = f"{vector} @@ plainto_tsquery('russian', :query)"

        clauses, params = _product_filters(filters)
        exclusions = ""
        if exact_ids:
            placeholders = []
            for index, product_id in enumerate(exact_ids):
                name = f"exact_id_{index}"
                placeholders.append(f":{name}")
                params[name] = product_id
            exclusions = f"AND p.id NOT IN ({', '.join(placeholders)})"
        conditions = [active_filter, match, *clauses]
        sql = f"""
            SELECT p.id
            FROM products AS p
            JOIN product_search ON product_search.rowid = p.id
            WHERE {' AND '.join(conditions)}
            {exclusions}
            ORDER BY {rank} {rank_direction}, p.id
            LIMIT :limit
        """ if dialect == "sqlite" else f"""
            SELECT p.id
            FROM products AS p
            WHERE {' AND '.join(conditions)}
            {exclusions}
            ORDER BY {rank} {rank_direction}, p.id
            LIMIT :limit
        """
        params.update({"query": fts_query, "limit": remaining})
        candidate_ids = [
            row.id for row in session.execute(text(sql), params).all()
        ]
        if candidate_ids:
            candidate_products = {
                product.id: product
                for product in session.query(Product)
                .filter(Product.id.in_(candidate_ids))
                .all()
            }
            products.extend(candidate_products[id_] for id_ in candidate_ids if id_ in candidate_products)

    return [_product_evidence(product) for product in products]


def search_knowledge(
    session: Session,
    query: str,
    limit: int = 5,
) -> list[KnowledgeEvidence]:
    query = (query or "").strip()
    limit = _search_limit(limit)
    if not query or not limit:
        return []

    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        fts_query = _sqlite_query(query)
        if not fts_query:
            return []
        sql = """
            SELECT chunk.id
            FROM kb_chunks AS chunk
            JOIN knowledge_search ON knowledge_search.rowid = chunk.id
            WHERE knowledge_search MATCH :query
                AND json_extract(chunk.metadata_json, '$.kind') = 'knowledge'
            ORDER BY bm25(knowledge_search), chunk.id
            LIMIT :limit
        """
        params = {"query": fts_query, "limit": limit}
    else:
        vector = "to_tsvector('russian', coalesce(title, '') || ' ' || text)"
        sql = f"""
            SELECT id
            FROM kb_chunks
            WHERE metadata_json ->> 'kind' = 'knowledge'
                AND {vector} @@ plainto_tsquery('russian', :query)
            ORDER BY ts_rank({vector}, plainto_tsquery('russian', :query)) DESC, id
            LIMIT :limit
        """
        params = {"query": query, "limit": limit}

    chunk_ids = [row.id for row in session.execute(text(sql), params).all()]
    if not chunk_ids:
        return []
    chunks = {
        chunk.id: chunk
        for chunk in session.query(KbChunk).filter(KbChunk.id.in_(chunk_ids)).all()
    }
    results = []
    for chunk_id in chunk_ids:
        chunk = chunks.get(chunk_id)
        if chunk is None:
            continue
        metadata = chunk.metadata_json if isinstance(chunk.metadata_json, dict) else {}
        results.append(
            KnowledgeEvidence(
                chunk_id=chunk.id,
                title=chunk.title,
                excerpt=chunk.text[:1000],
                source_url=chunk.source_url,
                product_domain=metadata.get("product_domain"),
                audience=metadata.get("audience"),
                imported_at=chunk.imported_at,
            )
        )
    return results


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

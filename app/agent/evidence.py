from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel


class ProductEvidence(BaseModel):
    id: int
    sku: str | None
    title: str
    vendor: str | None
    category: str | None
    price: Decimal | None
    currency: str | None
    available: bool | None
    source_url: str | None
    attributes: dict[str, Any]
    imported_at: datetime


class KnowledgeEvidence(BaseModel):
    chunk_id: int
    title: str | None
    excerpt: str
    source_url: str
    product_domain: str | None
    audience: str | None
    imported_at: datetime

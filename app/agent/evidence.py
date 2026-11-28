from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field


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


class BuyerEligibilityEvidence(BaseModel):
    allowed_buyer_types: list[
        Literal["individual", "individual_entrepreneur", "legal_entity"]
    ]
    text: str
    source_url: str


class ProductPageFact(BaseModel):
    text: str
    source_url: str


class ProductStockEvidence(BaseModel):
    status: Literal["in_stock", "out_of_stock", "preorder", "unknown"]
    text: str | None = None
    source_url: str
    checked_at: datetime


class RelatedProductEvidence(BaseModel):
    url: str
    title: str
    relationship: str
    source_url: str
    evidence_text: str


class ProductPageDetails(BaseModel):
    source_url: str
    checked_at: datetime
    buyer_eligibility: BuyerEligibilityEvidence | None = None
    benefits: list[ProductPageFact] = Field(default_factory=list)
    related_products: list[RelatedProductEvidence] = Field(default_factory=list)
    stock_evidence: ProductStockEvidence | None = None
    compatibility: list[ProductPageFact] = Field(default_factory=list)


class StoreSearchEvidence(BaseModel):
    title: str
    source_url: str
    text: str = Field(max_length=5000)
    checked_at: datetime


class StoreSearchResponse(BaseModel):
    status: Literal["complete", "incomplete"]
    results: list[StoreSearchEvidence] = Field(default_factory=list)


class ProductDetailsResult(BaseModel):
    status: Literal["fresh", "stale", "unavailable"]
    details: ProductPageDetails | None = None


class ProductCardEvidence(BaseModel):
    product_id: int
    title: str
    source_url: str
    sku: str | None = None
    price: Decimal | None = None
    currency: str | None = None
    available: bool | None = None
    reason: str
    evidence_source_url: str
    evidence_text: str
    stock_evidence: ProductStockEvidence | None = None
    compatibility: list[ProductPageFact] = Field(default_factory=list)


class KnowledgeEvidence(BaseModel):
    chunk_id: int
    title: str | None
    excerpt: str
    source_url: str
    product_domain: str | None
    audience: str | None
    imported_at: datetime

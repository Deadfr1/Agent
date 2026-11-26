from typing import Any

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ChatResponse(BaseModel):
    conversation_id: int
    text: str
    status: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    quote_draft_id: int | None = None

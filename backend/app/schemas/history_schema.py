"""BookHistory API responses (PRD §7.3)."""

import uuid
from datetime import datetime

from pydantic import BaseModel


class BookHistoryResponse(BaseModel):
    id: uuid.UUID
    original_filename: str
    translated_filename: str
    total_pages: int
    completed_pages: int
    status: str
    used_providers: list
    created_at: datetime

    model_config = {"from_attributes": True}


class HistoryListResponse(BaseModel):
    items: list[BookHistoryResponse]
    total: int

"""Pydantic request/response schemas for provider endpoints (PRD §3.1, §7.1)."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

VALID_STATUSES = ("active", "rate_limited", "error")


class ProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    api_key: str = Field(min_length=1, max_length=4000)
    base_url: str | None = Field(default=None, max_length=500)
    account_id: str | None = Field(default=None, max_length=200)
    priority: int | None = Field(default=None, ge=0)

    @field_validator("base_url")
    @classmethod
    def base_url_must_be_http(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        if not v.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return v.rstrip("/")


class ProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    api_key: str | None = Field(default=None, min_length=1, max_length=4000)
    base_url: str | None = Field(default=None, max_length=500)
    account_id: str | None = Field(default=None, max_length=200)
    priority: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
    status: str | None = None

    @field_validator("status")
    @classmethod
    def status_must_be_valid(cls, v: str | None) -> str | None:
        if v is not None and v not in VALID_STATUSES:
            raise ValueError(f"status must be one of {VALID_STATUSES}")
        return v

    @field_validator("base_url")
    @classmethod
    def base_url_must_be_http(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        if not v.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return v.rstrip("/")


class ProviderResponse(BaseModel):
    """Provider view — the raw key is NEVER included (PRD AC-1.4)."""

    id: UUID
    name: str
    api_key_masked: str
    base_url: str | None
    account_id: str | None
    priority: int
    is_active: bool
    status: str
    created_at: datetime
    models: list[str] = Field(default_factory=list)


class ProviderTestResponse(BaseModel):
    ok: bool
    latency_ms: int
    models: list[str] = Field(default_factory=list)
    error: str | None = None
    status: str = "active"


class ModelsResponse(BaseModel):
    models: list[str]


class ReorderItem(BaseModel):
    id: UUID
    priority: int = Field(ge=0)


class ReorderRequest(BaseModel):
    items: list[ReorderItem] = Field(min_length=1)

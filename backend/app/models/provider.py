"""Provider model — user-configured AI API keys and priority routing order."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

STATUS_ACTIVE = "active"
STATUS_RATE_LIMITED = "rate_limited"
STATUS_ERROR = "error"
VALID_STATUSES = (STATUS_ACTIVE, STATUS_RATE_LIMITED, STATUS_ERROR)


class Provider(Base):
    __tablename__ = "providers"
    __table_args__ = (
        CheckConstraint(
            f"status IN ('{STATUS_ACTIVE}', '{STATUS_RATE_LIMITED}', '{STATUS_ERROR}')",
            name="ck_providers_status",
        ),
        CheckConstraint("priority >= 0", name="ck_providers_priority_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # Stored locally in PostgreSQL only; never returned in full by the API.
    api_key: Mapped[str] = mapped_column(Text, nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    account_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Lower number = higher priority (1 is first).
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=STATUS_ACTIVE
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

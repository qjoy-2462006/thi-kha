"""BookHistory model — history and status of translated PDF books.

File layout convention (both paths derivable, stored under ./data/pdfs):
  original upload : data/pdfs/uploads/{id}_{original_filename}
  translated file : data/pdfs/translated/{id}_{original_filename without .pdf}_mm.pdf
`file_path` stores the translated path (source for preview/download/delete).
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
VALID_STATUSES = (STATUS_PROCESSING, STATUS_COMPLETED, STATUS_FAILED)


class BookHistory(Base):
    __tablename__ = "books_history"
    __table_args__ = (
        CheckConstraint(
            f"status IN ('{STATUS_PROCESSING}', '{STATUS_COMPLETED}', '{STATUS_FAILED}')",
            name="ck_books_history_status",
        ),
        CheckConstraint(
            "total_pages >= 0 AND completed_pages >= 0",
            name="ck_books_history_page_counts_non_negative",
        ),
        CheckConstraint(
            "completed_pages <= total_pages",
            name="ck_books_history_completed_le_total",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, nullable=False
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    translated_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    # Translated PDF path (relative to ./data/pdfs).
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    total_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=STATUS_PROCESSING
    )
    # Immutable snapshot [{"name": ..., "model": ..., "pages": ...}, ...]
    used_providers: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

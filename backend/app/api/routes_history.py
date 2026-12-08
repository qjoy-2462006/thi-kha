"""History endpoints: list/search, preview, download, delete (PRD §7.3, §3.4)."""

import asyncio
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_session
from app.models import BookHistory
from app.schemas.history_schema import BookHistoryResponse, HistoryListResponse

router = APIRouter(prefix="/api/history", tags=["history"])


def _data_dir() -> Path:
    return Path(settings.pdf_dir)


def _source_path(book: BookHistory) -> Path:
    return _data_dir() / "uploads" / f"{book.id}_{book.original_filename}"


def _translated_path(book: BookHistory) -> Path:
    return _data_dir() / book.file_path


async def _get_book(book_id: uuid.UUID, session: AsyncSession) -> BookHistory:
    book = await session.get(BookHistory, book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="Book not found.")
    return book


@router.get("", response_model=HistoryListResponse)
async def list_history(
    search: str = Query("", max_length=200),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    session: AsyncSession = Depends(get_session),
) -> HistoryListResponse:
    """Newest-first list with case-insensitive substring search (AC-4.1/4.2)."""
    query = select(BookHistory)
    term = search.strip()
    if term:
        escaped = (
            term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        query = query.where(
            BookHistory.original_filename.ilike(f"%{escaped}%", escape="\\")
        )
    total = int(
        await session.scalar(
            select(func.count()).select_from(query.subquery())
        )
    )
    result = await session.execute(
        query.order_by(
            BookHistory.created_at.desc(), BookHistory.id.desc()
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = [BookHistoryResponse.model_validate(b) for b in result.scalars().all()]
    return HistoryListResponse(items=items, total=total)


@router.get("/{book_id}", response_model=BookHistoryResponse)
async def get_history_item(
    book_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> BookHistoryResponse:
    book = await _get_book(book_id, session)
    return BookHistoryResponse.model_validate(book)


def _pdf_response(book: BookHistory, inline: bool) -> FileResponse:
    path = _translated_path(book)
    if not path.is_file():
        # AC-4.3: missing file → 404, never a broken stream.
        raise HTTPException(status_code=404, detail="Translated file not found.")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=book.translated_filename,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.get("/{book_id}/preview")
async def preview_history(
    book_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    book = await _get_book(book_id, session)
    return _pdf_response(book, inline=True)


@router.get("/{book_id}/download")
async def download_history(
    book_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    """Attachment named `[Original_File_Name]_mm.pdf` (AC-3.4)."""
    book = await _get_book(book_id, session)
    return _pdf_response(book, inline=False)


@router.delete("/{book_id}", status_code=204)
async def delete_history(
    book_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> Response:
    """Remove files first, DB row last (PRD §3.4: row is source of truth).

    If a translation job is running for this book, cancel it first to avoid
    orphaned output files (PRD §3.3: partial output discarded on cancel).
    """
    from app.services.translator_job import JOBS, CancelledJob

    book = await _get_book(book_id, session)

    # Check for active translation job
    handle = JOBS.get(book_id)
    if handle is not None and handle.running:
        # Cancel the job — it will clean up its partial output
        handle.cancel.set()
        # Wait briefly for cancellation to process
        if handle.task is not None:
            try:
                await asyncio.wait_for(handle.task, timeout=2.0)
            except (TimeoutError, CancelledJob):
                pass

    _source_path(book).unlink(missing_ok=True)
    translated = _translated_path(book)
    translated.unlink(missing_ok=True)
    # In-progress rebuild temp (see `_rebuild_output`) — never serve it, and
    # don't leak it on disk after the row is gone.
    translated.with_name(translated.name + ".tmp").unlink(missing_ok=True)
    await session.delete(book)
    await session.commit()
    return Response(status_code=204)

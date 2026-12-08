"""Translation endpoints: upload, start, SSE progress, cancel (PRD §7.2)."""

import re
import uuid
from pathlib import Path
from typing import Literal

import pymupdf
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import AsyncSessionLocal, get_session
from app.models import BookHistory, TranslationLog
from app.models.book import STATUS_COMPLETED, STATUS_FAILED, STATUS_PROCESSING
from app.services.translator_job import (
    JOBS,
    JobConflict,
    bus,
    sse_message,
    start_job,
)

router = APIRouter(prefix="/api/translate", tags=["translate"])


class StartRequest(BaseModel):
    page_range: str = "all"  # "all" | "1-25" (PRD §7.2)
    # Bundled Myanmar font family for the output PDF (PRD §5.2 font picker).
    font: Literal["noto", "padauk"] = "noto"


def parse_page_range(value: str, total: int) -> list[int]:
    """Parse 'all' | '1-25' | '7' into 1-based page numbers within the book."""
    v = (value or "all").strip().lower()
    if v == "all":
        return list(range(1, total + 1))
    match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", v)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
    elif v.isdigit():
        start = end = int(v)
    else:
        raise ValueError("page_range must be 'all' or a range like '1-25'.")
    if start < 1 or end > total or start > end:
        raise ValueError(f"page_range must be within 1-{total}.")
    return list(range(start, end + 1))


def _sanitize_filename(raw: str | None) -> str:
    name = (raw or "").replace("\\", "/").split("/")[-1].strip()
    if name in ("", ".", ".."):
        raise HTTPException(status_code=400, detail="A filename is required.")
    if not name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")
    return name[:200]


@router.post("/upload", status_code=201)
async def upload_pdf(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Validate, extract-count, and store the upload (PRD §3.2, §7.2).

    Streams directly to disk to avoid holding large PDFs in memory.
    """
    import tempfile
    import shutil

    name = _sanitize_filename(file.filename)
    limit = settings.max_upload_mb * 1024 * 1024

    # Write to temp file while checking size
    size = 0
    pdf_header = b""
    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
        tmp_path = Path(tmp.name)
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=400,
                    detail=f"File exceeds the {settings.max_upload_mb} MB limit.",
                )
            if len(pdf_header) < 5:
                pdf_header += chunk[:5 - len(pdf_header)]
            tmp.write(chunk)

    if not pdf_header.startswith(b"%PDF"):
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400, detail="Only text-based PDF files are supported."
        )

    # Validate PDF from disk (no full file in memory)
    try:
        with pymupdf.open(str(tmp_path)) as doc:
            total = doc.page_count
            if total == 0:
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail="The PDF has no pages.")
            has_text = any(page.get_text().strip() for page in doc)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — corrupt file → user-safe 400
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400, detail="The file is not a valid PDF."
        ) from exc
    if not has_text:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400,
            detail=(
                "No extractable text found. Scanned/image-only PDFs are not "
                "supported (OCR is out of scope)."
            ),
        )

    book_id = uuid.uuid4()
    stem = name[:-4] if name.lower().endswith(".pdf") else name
    translated_name = f"{stem}_mm.pdf"  # AC-3.4 download filename
    upload_dir = _data_dir() / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest_path = upload_dir / f"{book_id}_{name}"
    shutil.move(str(tmp_path), str(dest_path))

    book = BookHistory(
        id=book_id,
        original_filename=name,
        translated_filename=translated_name,
        file_path=f"translated/{book_id}_{stem}_mm.pdf",
        total_pages=total,
        completed_pages=0,
        status=STATUS_PROCESSING,
        used_providers=[],
    )
    session.add(book)
    await session.commit()
    return {"book_id": book_id, "total_pages": total}


def _data_dir() -> Path:
    return Path(settings.pdf_dir)


async def _get_book(book_id: uuid.UUID, session: AsyncSession) -> BookHistory:
    book = await session.get(BookHistory, book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="Book not found.")
    return book


@router.post("/{book_id}/start")
async def start_translation(
    book_id: uuid.UUID,
    body: StartRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Launch the background job; 409 if already running or completed."""
    book = await _get_book(book_id, session)
    if book.status == STATUS_COMPLETED:
        raise HTTPException(
            status_code=409, detail="This book has already been completed."
        )
    handle = JOBS.get(book_id)
    if handle is not None and handle.running:
        raise HTTPException(
            status_code=409, detail="A translation job is already running."
        )
    try:
        pages = parse_page_range(
            (body.page_range if body else "all"), book.total_pages
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        await start_job(book_id, pages, font=body.font if body else "noto")
    except JobConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"book_id": book_id, "status": STATUS_PROCESSING}


@router.post("/{book_id}/cancel")
async def cancel_translation(
    book_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Stop a running job at the next block boundary (PRD §3.3)."""
    book = await _get_book(book_id, session)
    handle = JOBS.get(book_id)
    if handle is not None and handle.running:
        handle.cancel.set()  # job finalizes (failed + discard) asynchronously
        return {"status": STATUS_FAILED}
    if book.status == STATUS_COMPLETED:
        raise HTTPException(
            status_code=409, detail="A completed book cannot be cancelled."
        )
    if book.status == STATUS_FAILED:
        return {"status": STATUS_FAILED}
    # 'processing' with no live task (abandoned upload / server restart).
    book.status = STATUS_FAILED
    (_data_dir() / book.file_path).unlink(missing_ok=True)
    session.add(
        TranslationLog(
            book_id=book_id, status="cancelled", error_message="cancelled by user"
        )
    )
    await session.commit()
    bus.publish(
        book_id,
        "status",
        {"status": "cancelled", "message": "Job cancelled by user."},
    )
    return {"status": STATUS_FAILED}


@router.get("/{book_id}/events")
async def book_events(book_id: uuid.UUID) -> StreamingResponse:
    """SSE stream of progress/failover/status events (PRD §7.2).

    Two safety properties:
    - Existence is checked here (404) with a short-lived session; the long
      stream itself holds no DB session/connection (pool safety).
    - Inside the generator, the queue subscription happens BEFORE the status
      snapshot is read, so no event published in between can be lost.
    """
    async with AsyncSessionLocal() as session:
        if await session.get(BookHistory, book_id) is None:
            raise HTTPException(status_code=404, detail="Book not found.")

    async def event_stream():
        queue = bus.subscribe(book_id)
        try:
            async with AsyncSessionLocal() as session:
                book = await session.get(BookHistory, book_id)
                snapshot_status = book.status if book else STATUS_FAILED
            yield sse_message("status", {"status": snapshot_status})
            while True:
                item = await queue.get()
                yield sse_message(item["event"], item["data"])
        finally:
            bus.unsubscribe(book_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

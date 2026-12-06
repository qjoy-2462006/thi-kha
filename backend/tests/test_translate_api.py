"""Translate API tests — upload validation, start idempotency, cancel, SSE."""

import asyncio
import uuid
from pathlib import Path

import pymupdf
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import BookHistory, TranslationLog
from app.models.book import STATUS_COMPLETED, STATUS_FAILED, STATUS_PROCESSING
from app.services.translator_job import JOBS, JobHandle


async def _upload(client, make_text_pdf, tmp_path, name="book.pdf", pages=None):
    path = make_text_pdf(tmp_path / "src.pdf", pages or ["Hello world. " * 30])
    data = Path(path).read_bytes()
    return await client.post(
        "/api/translate/upload", files={"file": (name, data, "application/pdf")}
    )


# ---------------------------------------------------------------- upload


async def test_upload_stores_file_and_creates_history_row(
    client, make_text_pdf, tmp_path
):
    resp = await _upload(client, make_text_pdf, tmp_path)
    assert resp.status_code == 201
    body = resp.json()
    assert body["total_pages"] == 1
    book_id = uuid.UUID(str(body["book_id"]))

    stored = list((Path(settings.pdf_dir) / "uploads").glob(f"{book_id}_*"))
    assert len(stored) == 1

    async with AsyncSessionLocal() as session:
        book = await session.get(BookHistory, book_id)
    assert book.status == STATUS_PROCESSING
    assert book.translated_filename == "book_mm.pdf"
    assert book.file_path == f"translated/{book_id}_book_mm.pdf"


async def test_upload_rejects_non_pdf_bytes(client):
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("fake.pdf", b"not a pdf at all", "application/pdf")},
    )
    assert resp.status_code == 400
    assert "PDF" in resp.json()["detail"]


async def test_upload_rejects_scanned_pdf_without_text(client, tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    tmp = pymupdf.open()
    tmp.new_page(width=100, height=100).draw_rect(
        pymupdf.Rect(0, 0, 100, 100), fill=(0.5, 0.5, 0.5)
    )
    page.insert_image(pymupdf.Rect(50, 50, 450, 450), pixmap=tmp[0].get_pixmap())
    tmp.close()
    data = doc.tobytes()
    doc.close()

    resp = await client.post(
        "/api/translate/upload", files={"file": ("scan.pdf", data, "application/pdf")}
    )
    assert resp.status_code == 400
    assert "No extractable text" in resp.json()["detail"]


async def test_upload_strips_path_traversal_from_filename(
    client, make_text_pdf, tmp_path
):
    resp = await _upload(
        client, make_text_pdf, tmp_path, name="../../evil.pdf", pages=["Hi there"]
    )
    assert resp.status_code == 201
    book_id = resp.json()["book_id"]
    uploads = Path(settings.pdf_dir) / "uploads"
    stored = list(uploads.glob(f"{book_id}_*"))
    assert [p.name for p in stored] == [f"{book_id}_evil.pdf"]
    # nothing escaped the uploads directory
    assert not (Path(settings.pdf_dir) / "evil.pdf").exists()
    assert not (Path(settings.pdf_dir).parent / "evil.pdf").exists()


async def test_upload_rejects_non_pdf_extension(client):
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("notes.txt", b"%PDF-1.4 fake", "text/plain")},
    )
    assert resp.status_code == 400


async def test_upload_rejects_files_over_size_limit(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """The size check runs DURING the chunked read (never buffers past it)."""
    from app.config import settings as app_settings

    monkeypatch.setattr(app_settings, "max_upload_mb", 0)
    resp = await _upload(client, make_text_pdf, tmp_path)
    assert resp.status_code == 400
    assert "exceeds" in resp.json()["detail"]


# ---------------------------------------------------------------- start


async def test_start_unknown_book_is_404(client):
    resp = await client.post(
        f"/api/translate/{uuid.uuid4()}/start", json={"page_range": "all"}
    )
    assert resp.status_code == 404


async def test_start_rejects_invalid_page_range(
    client, make_text_pdf, tmp_path
):
    book_id = (await _upload(client, make_text_pdf, tmp_path)).json()["book_id"]
    resp = await client.post(
        f"/api/translate/{book_id}/start", json={"page_range": "50-60"}
    )
    assert resp.status_code == 400
    resp2 = await client.post(
        f"/api/translate/{book_id}/start", json={"page_range": "banana"}
    )
    assert resp2.status_code == 400


async def test_start_rejects_unknown_font(client, make_text_pdf, tmp_path):
    """Font is whitelisted at the API boundary (PRD §5.2 font picker)."""
    book_id = (await _upload(client, make_text_pdf, tmp_path)).json()["book_id"]
    resp = await client.post(
        f"/api/translate/{book_id}/start",
        json={"page_range": "all", "font": "comic-sans"},
    )
    assert resp.status_code == 422


async def test_start_conflicts_while_job_running(
    client, make_text_pdf, tmp_path
):
    book_id = uuid.UUID(
        str((await _upload(client, make_text_pdf, tmp_path)).json()["book_id"])
    )
    handle = JobHandle(book_id=book_id, pages=[1])
    handle.task = asyncio.create_task(asyncio.sleep(60))
    JOBS[book_id] = handle
    try:
        resp = await client.post(
            f"/api/translate/{book_id}/start", json={"page_range": "all"}
        )
        assert resp.status_code == 409
        assert "already running" in resp.json()["detail"]
    finally:
        handle.task.cancel()
        JOBS.pop(book_id, None)


async def test_start_conflicts_on_completed_book(
    client, make_text_pdf, tmp_path
):
    book_id = uuid.UUID(
        str((await _upload(client, make_text_pdf, tmp_path)).json()["book_id"])
    )
    async with AsyncSessionLocal() as session:
        book = await session.get(BookHistory, book_id)
        book.status = STATUS_COMPLETED
        await session.commit()

    resp = await client.post(
        f"/api/translate/{book_id}/start", json={"page_range": "all"}
    )
    assert resp.status_code == 409
    assert "completed" in resp.json()["detail"].lower()


# ---------------------------------------------------------------- cancel


async def test_cancel_unknown_book_is_404(client):
    resp = await client.post(f"/api/translate/{uuid.uuid4()}/cancel")
    assert resp.status_code == 404


async def test_cancel_completed_book_is_409(client, make_text_pdf, tmp_path):
    book_id = uuid.UUID(
        str((await _upload(client, make_text_pdf, tmp_path)).json()["book_id"])
    )
    async with AsyncSessionLocal() as session:
        book = await session.get(BookHistory, book_id)
        book.status = STATUS_COMPLETED
        await session.commit()

    resp = await client.post(f"/api/translate/{book_id}/cancel")
    assert resp.status_code == 409


async def test_cancel_abandoned_processing_job_marks_failed_and_cleans(
    client, make_text_pdf, tmp_path
):
    book_id = uuid.UUID(
        str((await _upload(client, make_text_pdf, tmp_path)).json()["book_id"])
    )
    # Simulate a leftover partial output from a previous run.
    async with AsyncSessionLocal() as session:
        book = await session.get(BookHistory, book_id)
        partial = Path(settings.pdf_dir) / book.file_path
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(b"partial")

    resp = await client.post(f"/api/translate/{book_id}/cancel")
    assert resp.status_code == 200
    assert resp.json() == {"status": STATUS_FAILED}

    async with AsyncSessionLocal() as session:
        book = await session.get(BookHistory, book_id)
        logs = (
            (
                await session.execute(
                    select(TranslationLog).where(TranslationLog.book_id == book_id)
                )
            )
            .scalars()
            .all()
        )
    assert book.status == STATUS_FAILED
    assert any(log.status == "cancelled" for log in logs)
    assert not partial.exists()  # partial output discarded


async def test_cancel_running_job_sets_flag(client, make_text_pdf, tmp_path):
    book_id = uuid.UUID(
        str((await _upload(client, make_text_pdf, tmp_path)).json()["book_id"])
    )
    handle = JobHandle(book_id=book_id, pages=[1])
    handle.task = asyncio.create_task(asyncio.sleep(60))
    JOBS[book_id] = handle
    try:
        resp = await client.post(f"/api/translate/{book_id}/cancel")
        assert resp.status_code == 200
        assert handle.cancel.is_set()  # job stops at the next block boundary
    finally:
        handle.task.cancel()
        JOBS.pop(book_id, None)


# ---------------------------------------------------------------- SSE


async def test_events_unknown_book_is_404(client):
    resp = await client.get(f"/api/translate/{uuid.uuid4()}/events")
    assert resp.status_code == 404


async def test_events_streams_current_status_snapshot(
    client, make_text_pdf, tmp_path
):
    """The route yields a status snapshot frame, then live events.

    httpx ASGITransport buffers bodies (infinite streams never return), so
    the real route generator is driven directly via sse_helpers.
    """
    from sse_helpers import close_sse, next_frame, open_sse

    book_id = (await _upload(client, make_text_pdf, tmp_path)).json()["book_id"]
    response, _ = await open_sse(uuid.UUID(str(book_id)))
    try:
        assert response.media_type == "text/event-stream"
        assert response.headers["cache-control"] == "no-cache"
        event, data = await next_frame(response)
        assert event == "status"
        assert data["status"] == STATUS_PROCESSING
    finally:
        await close_sse(response, None)

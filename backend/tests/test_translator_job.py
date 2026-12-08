"""End-to-end background job tests (PRD §11 P4 verification).

Covers: simulated 429 → failover logged → job completes → used_providers
snapshot correct (AC-1.2); live SSE progress (AC-3.1/3.2); cancel at block
boundary with partial output discarded (PRD §3.3).
"""

import asyncio
import time
import uuid
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import BookHistory, Provider, TranslationLog
from app.models.book import STATUS_COMPLETED, STATUS_FAILED
from app.services.model_fetcher import FetchResult
from app.services.router_engine import COOLDOWNS, ChatError
from app.services.translator_job import JOBS


@pytest.fixture(autouse=True)
def _clear_cooldowns():
    COOLDOWNS.clear()
    yield
    COOLDOWNS.clear()


async def _add_provider(name: str, priority: int) -> Provider:
    async with AsyncSessionLocal() as session:
        p = Provider(name=name, api_key=f"key-{name}", priority=priority)
        session.add(p)
        await session.commit()
        await session.refresh(p)
        return p


def _patch_router(monkeypatch, chat_handler):
    async def fake_fetch(**kwargs):
        return FetchResult(models=["model-x"], latency_ms=1)

    monkeypatch.setattr("app.services.router_engine.fetch_models", fake_fetch)
    monkeypatch.setattr("app.services.router_engine.chat_completion", chat_handler)


async def _wait_for(predicate, timeout: float = 15.0, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s")


async def _get_book(book_id) -> BookHistory | None:
    async with AsyncSessionLocal() as session:
        return await session.get(BookHistory, book_id)


async def test_job_completes_with_429_failover_and_live_sse(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """AC-1.2: first provider 429s → job continues on the next provider,
    failover is logged + streamed, job completes with a correct snapshot."""
    groq = await _add_provider("Groq", priority=1)
    openrouter = await _add_provider("OpenRouter", priority=2)

    async def fake_chat(c, *, system, user, timeout):
        if c.name == "Groq":
            raise ChatError("Rate limited (HTTP 429).", status_code=429)
        # Pure Myanmar output — no English source echoed back.
        return f"မြန်မာ- ဘာသာပြန်ချက် {len(user)}"

    _patch_router(monkeypatch, fake_chat)

    src = make_text_pdf(
        tmp_path / "src.pdf",
        [
            "Chapter 1: The History of Myanmar. " * 6,
            "Second page of the story continues here. " * 6,
        ],
    )
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("mybook.pdf", Path(src).read_bytes(), "application/pdf")},
    )
    assert resp.status_code == 201
    book_id = uuid.UUID(str(resp.json()["book_id"]))
    assert resp.json()["total_pages"] == 2

    # Subscribe to SSE BEFORE starting so live events are captured.
    # (ASGITransport buffers bodies — drive the real route generator directly.)
    from sse_helpers import close_sse, next_frame, open_sse, read_until_terminal

    sse_response, _ = await open_sse(book_id)
    first_event, first_data = await next_frame(sse_response)
    assert first_event == "status"  # snapshot frame arrives immediately

    start = await client.post(
        f"/api/translate/{book_id}/start", json={"page_range": "all"}
    )
    assert start.status_code == 200

    tail = await asyncio.wait_for(read_until_terminal(sse_response), timeout=30)
    await close_sse(sse_response, None)
    events = [(first_event, first_data), *tail]

    # ---- SSE assertions (AC-3.1/3.2, failover event per PRD §7.2)
    names = [e[0] for e in events]
    assert names[0] == "status"  # snapshot frame
    assert "progress" in names
    assert "failover" in names
    assert names[-1] == "status" and events[-1][1]["status"] == "completed"

    failovers = [d for e, d in events if e == "failover"]
    assert failovers[0] == {
        "from_provider": "Groq",
        "to_provider": "OpenRouter",
        "reason": "429",
        "page": 1,
    }

    progresses = [d for e, d in events if e == "progress"]
    assert progresses[-1]["completed_pages"] == 2
    assert progresses[-1]["percent"] == 100  # completed/total matches history
    assert all(p["total_pages"] == 2 for p in progresses)

    # ---- DB assertions
    book = await _get_book(book_id)
    assert book.status == STATUS_COMPLETED
    assert book.completed_pages == 2
    assert book.used_providers == [
        {"name": "OpenRouter", "model": "model-x", "pages": "1-2"}
    ]

    async with AsyncSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(TranslationLog).where(TranslationLog.book_id == book_id)
                )
            )
            .scalars()
            .all()
        )
        groq_status = (await session.get(Provider, groq.id)).status
        openrouter_status = (await session.get(Provider, openrouter.id)).status

    failover_rows = [r for r in rows if r.status == "failover"]
    assert failover_rows, "failover must be audited in translation_logs (AC-1.2)"
    assert failover_rows[0].provider_id == groq.id
    assert "429" in failover_rows[0].error_message
    assert any(r.status == "ok" for r in rows)
    assert groq_status == "rate_limited"
    assert openrouter_status == "active"

    # ---- Output PDF: Myanmar rendered, English replaced (AC-2.1/2.2)
    dst = Path(settings.pdf_dir) / book.file_path
    assert dst.is_file()
    with pymupdf.open(dst) as out:
        assert out.page_count == 2
        text = out[0].get_text()
        assert "မြန်မာ-" in text
        assert "Chapter 1" not in text

    assert book_id not in JOBS  # job handle released


async def test_cancel_mid_job_discards_partial_output(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """Cancel at the next block boundary: row → failed, partial file gone."""
    await _add_provider("OpenRouter", priority=1)
    release = asyncio.Event()
    calls = {"n": 0}

    async def fake_chat(c, *, system, user, timeout):
        calls["n"] += 1
        if calls["n"] == 2:  # second page's block → block until cancelled
            await release.wait()
        return f"မြန်မာ {user[:10]}"

    _patch_router(monkeypatch, fake_chat)

    src = make_text_pdf(
        tmp_path / "src.pdf",
        ["Page one text content. " * 10, "Page two text content. " * 10],
    )
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("cancelbook.pdf", Path(src).read_bytes(), "application/pdf")},
    )
    book_id = uuid.UUID(str(resp.json()["book_id"]))

    start = await client.post(
        f"/api/translate/{book_id}/start", json={"page_range": "all"}
    )
    assert start.status_code == 200

    # Wait until page 1 finished (its partial output exists).
    dst = Path(settings.pdf_dir) / f"translated/{book_id}_cancelbook_mm.pdf"

    async def page1_done():
        book = await _get_book(book_id)
        return book is not None and book.completed_pages >= 1

    await _wait_for(page1_done)
    assert dst.is_file()

    cancel = await client.post(f"/api/translate/{book_id}/cancel")
    assert cancel.status_code == 200
    assert cancel.json() == {"status": STATUS_FAILED}

    release.set()  # let the in-flight block finish; cancel is checked next

    async def failed():
        book = await _get_book(book_id)
        return book is not None and book.status == STATUS_FAILED

    await _wait_for(failed)
    assert not dst.exists()  # partial output discarded (PRD §3.3)

    async with AsyncSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(TranslationLog).where(TranslationLog.book_id == book_id)
                )
            )
            .scalars()
            .all()
        )
    assert any(r.status == "cancelled" for r in rows)
    assert book_id not in JOBS

    # Source upload survives cancellation.
    assert list(
        (Path(settings.pdf_dir) / "uploads").glob(f"{book_id}_*")
    )


async def test_job_fails_cleanly_without_providers(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """No active providers → job marks the row failed with a clear error."""
    from app.services.model_fetcher import ModelFetchError

    async def failing_fetch(**kwargs):
        raise ModelFetchError("Invalid API key (HTTP 401).")

    async def no_chat(c, *, system, user, timeout):  # pragma: no cover
        raise AssertionError("chat must not be called")

    monkeypatch.setattr("app.services.router_engine.fetch_models", failing_fetch)
    monkeypatch.setattr("app.services.router_engine.chat_completion", no_chat)

    src = make_text_pdf(tmp_path / "src.pdf", ["Some English text here."])
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("noprov.pdf", Path(src).read_bytes(), "application/pdf")},
    )
    book_id = uuid.UUID(str(resp.json()["book_id"]))

    await client.post(f"/api/translate/{book_id}/start", json={"page_range": "all"})

    async def failed():
        book = await _get_book(book_id)
        return book is not None and book.status == STATUS_FAILED

    await _wait_for(failed)
    assert book_id not in JOBS


async def test_preview_serves_partial_output_while_job_runs(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """AC-3.3: the translated PDF is viewable mid-job (after page 1)."""
    await _add_provider("OpenRouter", priority=1)
    release = asyncio.Event()
    calls = {"n": 0}

    async def fake_chat(c, *, system, user, timeout):
        calls["n"] += 1
        if calls["n"] == 2:  # page 2's block (1 block/page in this fixture)
            await release.wait()
        return f"မြန်မာ {user[:10]}"

    _patch_router(monkeypatch, fake_chat)

    src = make_text_pdf(
        tmp_path / "src.pdf",
        ["Page one text content. " * 10, "Page two text content. " * 10],
    )
    resp = await client.post(
        "/api/translate/upload",
        files={
            "file": ("previewbook.pdf", Path(src).read_bytes(), "application/pdf")
        },
    )
    book_id = uuid.UUID(str(resp.json()["book_id"]))
    await client.post(f"/api/translate/{book_id}/start", json={"page_range": "all"})

    async def page1_done():
        book = await _get_book(book_id)
        return book is not None and book.completed_pages >= 1

    await _wait_for(page1_done)  # job now blocks on page 2's first block

    preview = await client.get(f"/api/history/{book_id}/preview")
    assert preview.status_code == 200  # mid-job preview, status still processing
    assert preview.headers["content-type"] == "application/pdf"
    assert preview.content[:5] == b"%PDF-"

    release.set()

    async def completed():
        book = await _get_book(book_id)
        return book is not None and book.status == STATUS_COMPLETED

    await _wait_for(completed)
    assert (await client.get(f"/api/history/{book_id}/preview")).status_code == 200


async def test_preview_never_404s_when_first_page_has_no_text(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """Regression: cover page with no Latin text produced no translation, so
    build_pdf never ran — yet `page_done` still bumped the frontend's preview
    version and `preview?v=1` 404'd ("Translated file not found.").

    The job now seeds the output file at start, so the first `page_done`
    always has a file behind it (AC-3.3 mid-job preview).
    """
    await _add_provider("OpenRouter", priority=1)
    release = asyncio.Event()
    calls = {"n": 0}

    async def fake_chat(c, *, system, user, timeout):
        calls["n"] += 1
        if calls["n"] == 1:  # first *translatable* block = page 2 (cover has none)
            await release.wait()
        return f"မြန်မာ {user[:10]}"

    _patch_router(monkeypatch, fake_chat)

    src = make_text_pdf(
        tmp_path / "src.pdf",
        ["1234 5678 9012 3456 " * 5, "Page two English content. " * 8],
    )
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("coverbook.pdf", Path(src).read_bytes(), "application/pdf")},
    )
    book_id = uuid.UUID(str(resp.json()["book_id"]))
    await client.post(f"/api/translate/{book_id}/start", json={"page_range": "all"})

    async def page1_done():
        book = await _get_book(book_id)
        return book is not None and book.completed_pages >= 1

    await _wait_for(page1_done)  # cover page done; job blocked on page 2

    preview = await client.get(f"/api/history/{book_id}/preview?v=1")
    assert preview.status_code == 200  # was 404 before the seed fix
    assert preview.content[:5] == b"%PDF-"

    release.set()

    async def completed():
        book = await _get_book(book_id)
        return book is not None and book.status == STATUS_COMPLETED

    await _wait_for(completed)
    assert (await client.get(f"/api/history/{book_id}/preview")).status_code == 200

    # No build/seed temp files left behind in the translated directory.
    translated_dir = Path(settings.pdf_dir) / "translated"
    assert not list(translated_dir.glob("*.tmp"))


async def test_failed_job_discards_output_file(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """Provider exhaustion → failed row AND no orphaned output on disk
    (matches the UI's "partial output was discarded" promise)."""
    await _add_provider("Groq", priority=1)

    async def always_429(c, *, system, user, timeout):
        raise ChatError("Rate limited (HTTP 429).", status_code=429)

    _patch_router(monkeypatch, always_429)

    src = make_text_pdf(tmp_path / "src.pdf", ["English text for the book."])
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("failbook.pdf", Path(src).read_bytes(), "application/pdf")},
    )
    book_id = uuid.UUID(str(resp.json()["book_id"]))
    await client.post(f"/api/translate/{book_id}/start", json={"page_range": "all"})

    async def failed():
        book = await _get_book(book_id)
        return book is not None and book.status == STATUS_FAILED

    await _wait_for(failed)

    book = await _get_book(book_id)
    assert not (Path(settings.pdf_dir) / book.file_path).exists()


async def test_startup_recovery_fails_orphaned_processing_rows():
    """PRD §5.7: after a restart no worker owns `processing` rows → failed."""
    from app.main import recover_orphaned_jobs

    async with AsyncSessionLocal() as session:
        orphan = BookHistory(
            original_filename="orphan.pdf",
            translated_filename="orphan_mm.pdf",
            file_path="translated/orphan_mm.pdf",
            total_pages=10,
            completed_pages=3,
            status="processing",
        )
        done = BookHistory(
            original_filename="done.pdf",
            translated_filename="done_mm.pdf",
            file_path="translated/done_mm.pdf",
            total_pages=2,
            completed_pages=2,
            status=STATUS_COMPLETED,
        )
        session.add_all([orphan, done])
        await session.commit()
        orphan_id, done_id = orphan.id, done.id

    # Orphaned partial output on disk must be discarded with the row.
    leftover = Path(settings.pdf_dir) / "translated/orphan_mm.pdf"
    leftover.parent.mkdir(parents=True, exist_ok=True)
    leftover.write_bytes(b"partial")
    stale_tmp = leftover.with_name(leftover.name + ".tmp")
    stale_tmp.write_bytes(b"half-built")
    done_file = Path(settings.pdf_dir) / "translated/done_mm.pdf"
    done_file.write_bytes(b"complete")

    assert await recover_orphaned_jobs() == 1

    assert (await _get_book(orphan_id)).status == STATUS_FAILED
    assert (await _get_book(done_id)).status == STATUS_COMPLETED
    assert not leftover.exists()  # partial output discarded (PRD §3.3)
    assert not stale_tmp.exists()  # crash temp cleaned up too
    assert done_file.exists()  # completed book untouched

    # PRD §5.7: the reason is audited in translation_logs.
    async with AsyncSessionLocal() as session:
        reasons = (
            (
                await session.execute(
                    select(TranslationLog).where(TranslationLog.book_id == orphan_id)
                )
            )
            .scalars()
            .all()
        )
    assert [(r.status, r.error_message) for r in reasons] == [
        (STATUS_FAILED, "restart")
    ]


async def test_startup_recovery_never_blocks_startup(monkeypatch):
    """DB outage at boot → recovery retries a bounded number of times then
    gives up quietly; the API still starts (health reports db:down) instead
    of crash-looping."""
    from app import main as app_main

    calls = {"n": 0}

    async def boom():
        calls["n"] += 1
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(app_main, "recover_orphaned_jobs", boom)
    await app_main._recover_orphaned_jobs_bounded(attempts=2)  # must not raise
    assert calls["n"] == 2  # bounded: no retry loop past `attempts`

    # A success stops immediately — no extra attempts.
    calls["n"] = 0

    async def ok():
        calls["n"] += 1
        return 0

    monkeypatch.setattr(app_main, "recover_orphaned_jobs", ok)
    await app_main._recover_orphaned_jobs_bounded(attempts=5)
    assert calls["n"] == 1


async def test_lifespan_runs_startup_recovery(monkeypatch):
    """PRD §5.7: recovery must actually execute when the app boots, not just
    exist as a helper (ASGITransport never runs lifespan, hence this test)."""
    from app.main import app, recover_orphaned_jobs

    async with AsyncSessionLocal() as session:
        orphan = BookHistory(
            original_filename="boot.pdf",
            translated_filename="boot_mm.pdf",
            file_path="translated/boot_mm.pdf",
            total_pages=5,
            completed_pages=2,
            status="processing",
        )
        session.add(orphan)
        await session.commit()
        orphan_id = orphan.id

    calls = {"n": 0}

    async def spy():
        calls["n"] += 1
        return await recover_orphaned_jobs()

    monkeypatch.setattr("app.main.recover_orphaned_jobs", spy)

    async with app.router.lifespan_context(app):
        pass  # boot + shutdown

    assert calls["n"] == 1
    assert (await _get_book(orphan_id)).status == STATUS_FAILED


async def test_book_of_untranslatable_pages_still_completes(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """A digits-only book translates nothing — the seed (which replaced the
    old `if not translations` fallback) must still yield a completed book
    with a servable output PDF and zero model calls."""
    await _add_provider("OpenRouter", priority=1)

    async def no_chat(c, *, system, user, timeout):  # pragma: no cover
        raise AssertionError("no translatable text → chat must not be called")

    _patch_router(monkeypatch, no_chat)

    src = make_text_pdf(
        tmp_path / "src.pdf", ["1234 5678 9012 3456 " * 5, "9876 5432 1098 7654 " * 5]
    )
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("numbers.pdf", Path(src).read_bytes(), "application/pdf")},
    )
    book_id = uuid.UUID(str(resp.json()["book_id"]))
    await client.post(f"/api/translate/{book_id}/start", json={"page_range": "all"})

    async def completed():
        book = await _get_book(book_id)
        return book is not None and book.status == STATUS_COMPLETED

    await _wait_for(completed)

    book = await _get_book(book_id)
    assert book.completed_pages == 2
    assert book.used_providers == []

    preview = await client.get(f"/api/history/{book_id}/preview")
    assert preview.status_code == 200
    assert preview.content[:5] == b"%PDF-"
    with pymupdf.open(Path(settings.pdf_dir) / book.file_path) as out:
        assert out.page_count == 2


def test_rebuild_output_failure_preserves_previous_file(tmp_path, monkeypatch):
    """Atomicity rollback: if the renderer blows up mid-rebuild, the previous
    output stays byte-identical and no temp file is left behind."""
    from app.services import translator_job as tj

    src = tmp_path / "src.pdf"
    dst = tmp_path / "out.pdf"
    src.write_bytes(b"%PDF-1.7 source")
    dst.write_bytes(b"%PDF-1.7 previous build")

    def boom(*args, **kwargs):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(tj, "build_pdf", boom)

    with pytest.raises(RuntimeError, match="renderer exploded"):
        tj._rebuild_output(src, dst, {1: {0: "မြန်မာ"}}, "noto")

    assert dst.read_bytes() == b"%PDF-1.7 previous build"  # unchanged
    assert not list(tmp_path.glob("*.tmp"))  # temp cleaned up


async def test_job_fails_when_all_providers_429_mid_translation(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """AllProvidersFailed during translation → row failed + auditable error."""
    await _add_provider("Groq", priority=1)
    await _add_provider("OpenRouter", priority=2)

    async def always_429(c, *, system, user, timeout):
        raise ChatError("Rate limited (HTTP 429).", status_code=429)

    _patch_router(monkeypatch, always_429)

    src = make_text_pdf(tmp_path / "src.pdf", ["English text for the book."])
    resp = await client.post(
        "/api/translate/upload",
        files={"file": ("deadbook.pdf", Path(src).read_bytes(), "application/pdf")},
    )
    book_id = uuid.UUID(str(resp.json()["book_id"]))
    await client.post(f"/api/translate/{book_id}/start", json={"page_range": "all"})

    async def failed():
        book = await _get_book(book_id)
        return book is not None and book.status == STATUS_FAILED

    await _wait_for(failed)

    async with AsyncSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(TranslationLog).where(TranslationLog.book_id == book_id)
                )
            )
            .scalars()
            .all()
        )
    failed_rows = [r for r in rows if r.status == "failed"]
    assert failed_rows, "mid-translation provider exhaustion must be audited"
    assert "429" in failed_rows[0].error_message
    assert book_id not in JOBS


def test_format_ranges_compresses_gaps():
    from app.services.translator_job import format_ranges

    assert format_ranges([1, 2, 3, 7]) == "1-3,7"
    assert format_ranges([5]) == "5"
    assert format_ranges([]) == ""
    assert format_ranges([3, 1, 2]) == "1-3"  # unordered input


async def test_font_padauk_flows_into_output_pdf(
    client, make_text_pdf, tmp_path, monkeypatch
):
    """start(font=padauk) → job → build_pdf embeds Padauk in the output."""
    await _add_provider("Groq", priority=1)

    async def fake_chat(c, *, system, user, timeout):
        return "မြန်မာစာသား ဘာသာပြန်ချက်။"

    _patch_router(monkeypatch, fake_chat)

    src = make_text_pdf(
        tmp_path / "src.pdf", ["Font selection test page. " * 6]
    )
    resp = await client.post(
        "/api/translate/upload",
        files={
            "file": ("fontbook.pdf", Path(src).read_bytes(), "application/pdf")
        },
    )
    assert resp.status_code == 201
    book_id = uuid.UUID(str(resp.json()["book_id"]))

    start = await client.post(
        f"/api/translate/{book_id}/start",
        json={"page_range": "all", "font": "padauk"},
    )
    assert start.status_code == 200

    async def completed():
        book = await _get_book(book_id)
        return book is not None and book.status == STATUS_COMPLETED

    await _wait_for(completed)

    book = await _get_book(book_id)
    out = Path(settings.pdf_dir) / book.file_path
    doc = pymupdf.open(out)
    fonts = [
        "|".join(str(part) for part in f)
        for page in doc
        for f in page.get_fonts()
    ]
    doc.close()
    assert any("Padauk" in f for f in fonts)
    assert not any("NotoSansMyanmar" in f for f in fonts)

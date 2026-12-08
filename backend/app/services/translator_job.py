"""Background translation worker + SSE event bus (PRD A3, §3.3, §7.2).

The job runs as an asyncio task inside FastAPI (no Celery/Redis). Job state
lives in `books_history` (persisted) while progress events are fanned out to
SSE subscribers through an in-memory per-book event bus.

Pipeline per page:
  extract blocks → translate each block via RouterEngine (failover in-block)
  → rebuild the output PDF with all completed pages → update books_history
  → publish progress/page_done events (AC-3.1: <1 s after a page completes).

Cancellation is honoured at block/page boundaries; on cancel the partial
output file is discarded and the row is marked `failed` (PRD §3.3).
"""

import asyncio
import json
import re
import shutil
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import BookHistory, TranslationLog
from app.models.book import STATUS_COMPLETED, STATUS_FAILED, STATUS_PROCESSING
from app.services.pdf_builder import BuildReport, build_pdf
from app.services.pdf_extractor import extract_document
from app.services.router_engine import (
    AllProvidersFailed,
    FailoverEvent,
    RouterEngine,
    RouterError,
)


class JobConflict(Exception):
    """A job is already running for this book (→ HTTP 409)."""


class JobError(Exception):
    """Recoverable job failure; message is user-safe."""


class CancelledJob(Exception):
    """Cancellation observed at a block/page boundary."""


def sse_message(event: str, data: dict) -> str:
    """Serialize one SSE frame (PRD §7.2 event types)."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class EventBus:
    """Per-book fan-out of SSE frames to connected clients."""

    def __init__(self) -> None:
        self._subs: dict[uuid.UUID, set[asyncio.Queue]] = defaultdict(set)

    def subscribe(self, book_id: uuid.UUID) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=10000)
        self._subs[book_id].add(q)
        return q

    def unsubscribe(self, book_id: uuid.UUID, q: asyncio.Queue) -> None:
        subs = self._subs.get(book_id)
        if subs is None:
            return
        subs.discard(q)
        if not subs:
            self._subs.pop(book_id, None)

    def publish(self, book_id: uuid.UUID, event: str, data: dict) -> None:
        frame = {"event": event, "data": data}
        for q in list(self._subs.get(book_id, ())):
            try:
                q.put_nowait(frame)
            except asyncio.QueueFull:
                pass  # slow client: drop rather than block the job


bus = EventBus()
JOBS: dict[uuid.UUID, JobHandle] = {}


@dataclass
class JobHandle:
    book_id: uuid.UUID
    pages: list[int]
    font: str = "noto"  # output font family (noto | padauk)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


async def start_job(
    book_id: uuid.UUID, pages: list[int], font: str = "noto"
) -> JobHandle:
    """Register and spawn the job synchronously-safe (no await before the
    JOBS insert, so concurrent double-starts cannot race)."""
    existing = JOBS.get(book_id)
    if existing is not None and existing.running:
        raise JobConflict("A translation job is already running for this book.")
    handle = JobHandle(book_id=book_id, pages=pages, font=font)
    JOBS[book_id] = handle
    handle.task = asyncio.create_task(run_job(handle))
    return handle


async def run_job(handle: JobHandle) -> None:
    try:
        await _run(handle)
    finally:
        JOBS.pop(handle.book_id, None)


def _data_dir() -> Path:
    return Path(settings.pdf_dir)


def _is_translatable(text: str) -> bool:
    """Latin letters present → English content worth sending to a model."""
    return bool(re.search(r"[A-Za-z]", text))


def format_ranges(pages) -> str:
    """[1,2,3,7] → '1-3,7' for the used_providers snapshot (PRD §4.1)."""
    values = sorted(set(pages))
    if not values:
        return ""
    out: list[str] = []
    start = prev = values[0]
    for p in values[1:]:
        if p == prev + 1:
            prev = p
            continue
        out.append(f"{start}-{prev}" if start != prev else str(start))
        start = prev = p
    out.append(f"{start}-{prev}" if start != prev else str(start))
    return ",".join(out)


def _rebuild_output(
    src: Path,
    dst: Path,
    translations: dict[int, dict[int, str]],
    font: str,
) -> BuildReport:
    """Atomically write the current translation state to `dst`.

    Builds into a sibling temp file and swaps it in with `Path.replace`, so a
    concurrent preview/download request never observes a missing or
    half-written PDF (AC-3.3 mid-job preview, AC-4.3 no broken stream).
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.unlink(missing_ok=True)  # stale temp from a crashed run
    try:
        report = build_pdf(str(src), str(tmp), translations, family=font)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dst)
    return report


async def _record_failover(book_id: uuid.UUID, f: FailoverEvent) -> None:
    """Audit row + real-time SSE (PRD §3.1, AC-1.2)."""
    async with AsyncSessionLocal() as session:
        session.add(
            TranslationLog(
                book_id=book_id,
                page_number=f.page,
                provider_id=f.from_candidate.id,
                model_used=f.from_candidate.model,
                status="failover",
                error_message=f"{f.reason} → failed over to {f.to_name}",
            )
        )
        await session.commit()
    bus.publish(
        book_id,
        "failover",
        {
            "from_provider": f.from_candidate.name,
            "to_provider": f.to_name,
            "reason": f.reason,
            "page": f.page,
        },
    )


async def _finalize_cancelled(book_id: uuid.UUID, dst: Path | None) -> None:
    async with AsyncSessionLocal() as session:
        book = await session.get(BookHistory, book_id)
        if book is not None:
            book.status = STATUS_FAILED
            session.add(
                TranslationLog(
                    book_id=book_id,
                    status="cancelled",
                    error_message="cancelled by user",
                )
            )
            await session.commit()
    if dst is not None:
        dst.unlink(missing_ok=True)  # partial output discarded (PRD §3.3)
    bus.publish(
        book_id,
        "status",
        {"status": "cancelled", "message": "Job cancelled by user."},
    )
    bus.publish(
        book_id,
        "log",
        {"level": "warn", "message": "Job cancelled; partial output discarded."},
    )


async def _finalize_failed(book_id: uuid.UUID, dst: Path | None, message: str) -> None:
    async with AsyncSessionLocal() as session:
        book = await session.get(BookHistory, book_id)
        if book is not None:
            book.status = STATUS_FAILED
            session.add(
                TranslationLog(
                    book_id=book_id, status="failed", error_message=message[:1000]
                )
            )
            await session.commit()
    if dst is not None:
        # Failed → discard output: the UI promises "partial output was
        # discarded" and history serves previews only for non-failed books,
        # so a kept file would be invisible dead weight on disk.
        dst.unlink(missing_ok=True)
    bus.publish(book_id, "error", {"message": message})
    bus.publish(book_id, "status", {"status": "failed", "message": message})


async def _run(handle: JobHandle) -> None:
    book_id = handle.book_id
    src: Path | None = None
    dst: Path | None = None
    try:
        async with AsyncSessionLocal() as session:
            book = await session.get(BookHistory, book_id)
            if book is None:
                raise JobError("Book no longer exists.")
            total = book.total_pages
            src = _data_dir() / "uploads" / f"{book_id}_{book.original_filename}"
            dst = _data_dir() / book.file_path
            # (Re)start: reset progress (failed → processing resume re-translates
            # from page 1 — translations are not persisted, PRD A3 limitation).
            book.status = STATUS_PROCESSING
            book.completed_pages = 0
            book.used_providers = []
            await session.commit()

        if not src.exists():
            raise JobError("Source file is missing — re-upload the PDF.")
        # Seed the output with a copy of the source: preview/download must
        # never 404 while the job runs, even before the first page produces
        # translations (AC-3.3; fixes `preview?v=1` 404 when the opening
        # pages contain no translatable text and build_pdf never ran).
        # Copied to a temp file first — a copy in flight is not atomic, and
        # the iframe may request the preview the moment the job starts.
        dst.parent.mkdir(parents=True, exist_ok=True)
        seed_tmp = dst.with_name(dst.name + ".tmp")
        seed_tmp.unlink(missing_ok=True)  # stale temp from a crashed run
        try:
            shutil.copyfile(src, seed_tmp)
        except BaseException:
            seed_tmp.unlink(missing_ok=True)
            raise
        seed_tmp.replace(dst)
        pages = extract_document(str(src))

        engine = await RouterEngine.build()
        bus.publish(book_id, "status", {"status": STATUS_PROCESSING})
        bus.publish(
            book_id,
            "log",
            {
                "level": "info",
                "message": (
                    f"Translating {len(handle.pages)} page(s) with "
                    f"{len(engine.candidates)} provider(s)."
                ),
            },
        )
        for note in engine.skipped:
            bus.publish(
                book_id, "log", {"level": "warn", "message": f"Skipped {note}"}
            )

        translations: dict[int, dict[int, str]] = {}
        # (name, model) → pages served — feeds the used_providers snapshot.
        usage: dict[tuple[str, str], set[int]] = {}
        finished = 0

        for page_no in handle.pages:
            if handle.cancel.is_set():
                raise CancelledJob
            extraction = pages[page_no - 1]
            started = time.perf_counter()
            page_trans: dict[int, str] = {}
            serving: tuple[uuid.UUID, str, str] | None = None

            for block in extraction.blocks:
                if handle.cancel.is_set():
                    raise CancelledJob
                if not _is_translatable(block.text):
                    continue  # page numbers/symbols keep their original text
                try:
                    result = await engine.translate(block.text, page=page_no)
                except AllProvidersFailed as exc:
                    raise JobError(str(exc)) from exc
                for f in result.failovers:
                    await _record_failover(book_id, f)
                page_trans[block.index] = result.text
                serving = (
                    result.provider.id,
                    result.provider.name,
                    result.provider.model,
                )

            if handle.cancel.is_set():
                raise CancelledJob  # before committing the page (block boundary)

            finished += 1
            if page_trans:
                translations[page_no] = page_trans
                # Incremental rebuild → preview works mid-job (AC-3.3).
                report = _rebuild_output(src, dst, translations, handle.font)
                for warning in report.warnings:
                    bus.publish(
                        book_id,
                        "log",
                        {"level": "warn", "message": warning, "page": page_no},
                    )
            if serving is not None:
                _, s_name, s_model = serving
                usage.setdefault((s_name, s_model), set()).add(page_no)

            async with AsyncSessionLocal() as session:
                book = await session.get(BookHistory, book_id)
                if book is None:
                    raise JobError("Book was deleted during processing.")
                book.completed_pages = finished
                if serving is not None:
                    session.add(
                        TranslationLog(
                            book_id=book_id,
                            page_number=page_no,
                            provider_id=serving[0],
                            model_used=serving[2],
                            status="ok",
                        )
                    )
                await session.commit()

            elapsed_ms = int((time.perf_counter() - started) * 1000)
            active = {"active_provider": None, "model": None}
            if serving is not None:
                active = {
                    "active_provider": serving[1],
                    "model": serving[2],
                }
            bus.publish(book_id, "page_done", {"page": page_no, "elapsed_ms": elapsed_ms})
            bus.publish(
                book_id,
                "progress",
                {
                    "page": page_no,
                    "total_pages": total,
                    "completed_pages": finished,
                    "percent": round(finished * 100 / total) if total else 0,
                    **active,
                },
            )

        snapshot = [
            {"name": name, "model": model, "pages": format_ranges(pages_used)}
            for (name, model), pages_used in sorted(
                usage.items(), key=lambda kv: min(kv[1])
            )
        ]
        async with AsyncSessionLocal() as session:
            book = await session.get(BookHistory, book_id)
            if book is not None:
                book.status = STATUS_COMPLETED
                book.completed_pages = finished
                book.used_providers = snapshot
                await session.commit()
        bus.publish(
            book_id,
            "log",
            {"level": "info", "message": f"Translation completed ({finished} pages)."},
        )
        bus.publish(book_id, "status", {"status": STATUS_COMPLETED})

    except CancelledJob:
        await _finalize_cancelled(book_id, dst)
    except JobError as exc:
        await _finalize_failed(book_id, dst, str(exc))
    except RouterError as exc:
        await _finalize_failed(book_id, dst, str(exc))
    except Exception as exc:  # noqa: BLE001 — never let the task die silently
        await _finalize_failed(
            book_id, dst, f"Unexpected error: {exc.__class__.__name__}: {exc}"
        )

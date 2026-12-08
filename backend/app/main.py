"""Thi Kha backend — FastAPI entry point."""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, text

from app.api.routes_history import router as history_router
from app.api.routes_providers import router as providers_router
from app.api.routes_translate import router as translate_router
from app.config import settings
from app.database import AsyncSessionLocal, engine
from app.models import TranslationLog
from app.models.book import STATUS_FAILED, STATUS_PROCESSING, BookHistory

log = logging.getLogger("thikha.startup")


async def recover_orphaned_jobs() -> int:
    """Mark jobs orphaned by a crash/restart as failed (PRD §5.7).

    No worker owns a `processing` row after a restart, so the UI would spin
    on it forever. The reason is audited in `translation_logs` as required by
    PRD §5.7, and the partial/seeded output is discarded too, matching
    `_finalize_failed` and the UI's "partial output was discarded" promise.
    Returns the number of rows recovered. Raises if the DB is unreachable.
    """
    from sqlalchemy import update as sa_update  # noqa: PLC0415

    data_dir = Path(settings.pdf_dir)
    async with AsyncSessionLocal() as session:
        rows = (
            (
                await session.execute(
                    select(BookHistory.id, BookHistory.file_path).where(
                        BookHistory.status == STATUS_PROCESSING
                    )
                )
            )
            .all()
        )
        if not rows:
            return 0
        await session.execute(
            sa_update(BookHistory)
            .where(BookHistory.id.in_([r.id for r in rows]))
            .values(status=STATUS_FAILED)
        )
        # Audit trail: why the row became failed (PRD §5.7, reason `restart`).
        session.add_all(
            TranslationLog(
                book_id=row.id, status=STATUS_FAILED, error_message="restart"
            )
            for row in rows
        )
        await session.commit()
    for row in rows:
        path = data_dir / row.file_path
        path.unlink(missing_ok=True)
        # Stale rebuild temp from a crash mid-build.
        path.with_name(path.name + ".tmp").unlink(missing_ok=True)
    return len(rows)


async def _recover_orphaned_jobs_bounded(attempts: int = 5) -> None:
    """Best-effort startup recovery: bounded retries, never blocks serving.

    `/api/health` reports `db: down` if the database stays unreachable, so a
    failed recovery must not crash-loop the API (reliability: bounded retries,
    errors are logged with context rather than swallowed).
    """
    for attempt in range(1, attempts + 1):
        try:
            recovered = await recover_orphaned_jobs()
        except Exception:  # noqa: BLE001 — startup must survive a DB outage
            if attempt == attempts:
                log.exception(
                    "startup recovery failed after %d attempt(s); "
                    "orphaned jobs stay 'processing' until the next restart",
                    attempts,
                )
                return
            log.warning(
                "startup recovery attempt %d/%d failed (database not ready)",
                attempt,
                attempts,
            )
            await asyncio.sleep(1.0)
            continue
        if recovered:
            log.info("startup recovery: %d orphaned job(s) marked failed", recovered)
        return


@asynccontextmanager
async def lifespan(app: FastAPI):
    await _recover_orphaned_jobs_bounded()
    yield
    await engine.dispose()


app = FastAPI(title="Thi Kha API", version="0.1.0", lifespan=lifespan)

app.include_router(providers_router)
app.include_router(translate_router)
app.include_router(history_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health() -> dict:
    """Health probe feeding the navbar badge (PRD §7.4)."""
    db_status = "down"
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        db_status = "up"
    except Exception:  # noqa: BLE001 — health endpoint must never raise
        db_status = "down"

    active_providers = 0
    if db_status == "up":
        try:
            from sqlalchemy import func, select

            from app.models import Provider

            async with engine.connect() as conn:
                result = await conn.execute(
                    select(func.count())
                    .select_from(Provider)
                    .where(Provider.is_active.is_(True), Provider.status == "active")
                )
                active_providers = int(result.scalar_one())
        except Exception:  # noqa: BLE001
            active_providers = 0

    network_ok = False
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.head("https://api.github.com")
            network_ok = resp.status_code < 500
    except Exception:  # noqa: BLE001
        network_ok = False

    return {
        "db": db_status,
        "active_providers": active_providers,
        "network_ok": network_ok,
    }

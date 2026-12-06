"""Thi Kha backend — FastAPI entry point."""

from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.config import settings
from app.database import engine
from app.api.routes_providers import router as providers_router
from app.api.routes_translate import router as translate_router
from app.api.routes_history import router as history_router


@asynccontextmanager
async def lifespan(app: FastAPI):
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

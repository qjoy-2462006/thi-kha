"""Test fixtures: isolated thikha_test database + ASGI client + fetch mocking.

DATABASE_URL must be redirected BEFORE any app module is imported, so this
file sets it at the very top.
"""

import os

POSTGRES_USER = os.getenv("POSTGRES_USER", "thikha")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "change-me-local")
ADMIN_URL = (
    f"postgresql+asyncpg://{POSTGRES_USER}:{POSTGRES_PASSWORD}@db:5432/postgres"
)
TEST_DATABASE_URL = (
    f"postgresql+asyncpg://{POSTGRES_USER}:{POSTGRES_PASSWORD}@db:5432/thikha_test"
)

# Redirect the app to the disposable test database (must precede app imports).
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app import models  # noqa: E402,F401
from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services.model_fetcher import FetchResult  # noqa: E402


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _schema():
    """Create the test database + schema once; drop afterwards."""
    admin = create_async_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        exists = await conn.scalar(
            text("SELECT 1 FROM pg_database WHERE datname = :db"),
            {"db": "thikha_test"},
        )
        if not exists:
            await conn.execute(text('CREATE DATABASE "thikha_test"'))
    await admin.dispose()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def _clean_tables(_schema):
    """Every test starts with empty tables."""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE translation_logs, books_history, providers "
                "RESTART IDENTITY CASCADE"
            )
        )
    yield


@pytest_asyncio.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture(autouse=True)
def _mock_fetch_success(monkeypatch):
    """Default: model discovery succeeds; failure tests re-patch it."""

    async def fake_fetch(**kwargs):
        return FetchResult(models=["model-a", "model-b"], latency_ms=5)

    monkeypatch.setattr("app.api.routes_providers.fetch_models", fake_fetch)


@pytest.fixture(autouse=True)
def _pdf_dir(tmp_path, monkeypatch):
    """Isolate PDF storage (uploads/translated) per test."""
    from app.config import settings as app_settings

    monkeypatch.setattr(app_settings, "pdf_dir", str(tmp_path / "pdfs"))
    yield


@pytest.fixture
def make_text_pdf():
    """Build a simple N-page text PDF: one text block per page."""

    def _make(path, pages: list[str], fontsize: float = 10) -> str:
        import pymupdf

        doc = pymupdf.open()
        for content in pages:
            page = doc.new_page(width=595, height=842)
            page.insert_textbox(
                pymupdf.Rect(50, 50, 545, 400), content, fontsize=fontsize
            )
        doc.save(str(path))
        doc.close()
        return str(path)

    return _make

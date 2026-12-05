"""Provider API tests — PRD P2 verification plan (AC-1.1 to AC-1.4)."""

import uuid

import pytest
from sqlalchemy import select, text

from app.database import AsyncSessionLocal
from app.models import BookHistory, Provider, TranslationLog
from app.services.model_fetcher import ModelFetchError

RAW_KEY = "sk-test-1234567890abcdef"


async def _create(client, name="Groq", priority=None, **overrides):
    body = {"name": name, "api_key": RAW_KEY, **overrides}
    if priority is not None:
        body["priority"] = priority
    resp = await client.post("/api/providers", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_create_returns_masked_key_and_discovered_models(client):
    data = await _create(client)
    assert data["status"] == "active"
    assert data["models"] == ["model-a", "model-b"]
    assert data["api_key_masked"] == "sk-t…cdef"
    assert RAW_KEY not in repr(data)


async def test_create_with_invalid_key_is_rejected_and_no_row_stored(
    client, monkeypatch
):
    async def fake_fetch(**kwargs):
        raise ModelFetchError("Invalid API key (HTTP 401).", status_code=401)

    monkeypatch.setattr("app.api.routes_providers.fetch_models", fake_fetch)

    resp = await client.post(
        "/api/providers", json={"name": "Bad", "api_key": "wrong-key"}
    )
    assert resp.status_code == 400
    assert "Invalid API key" in resp.json()["detail"]

    # AC-1.1: no partial provider row remains.
    listing = await client.get("/api/providers")
    assert listing.json() == []


async def test_list_is_ordered_by_priority_and_never_exposes_raw_keys(client):
    await _create(client, name="Second", priority=2)
    await _create(client, name="First", priority=1)

    resp = await client.get("/api/providers")
    items = resp.json()
    assert [p["name"] for p in items] == ["First", "Second"]
    assert all("api_key" not in p for p in items)
    assert all(RAW_KEY not in repr(p) for p in items)


async def test_patch_toggles_active_and_resets_status(client):
    data = await _create(client)

    resp = await client.patch(
        f"/api/providers/{data['id']}", json={"is_active": False}
    )
    assert resp.status_code == 200
    assert resp.json()["is_active"] is False

    # User manual reset of a rate_limited provider (PRD §3.1).
    resp = await client.patch(
        f"/api/providers/{data['id']}", json={"status": "rate_limited"}
    )
    assert resp.json()["status"] == "rate_limited"
    resp = await client.patch(
        f"/api/providers/{data['id']}", json={"status": "active"}
    )
    assert resp.json()["status"] == "active"


async def test_delete_removes_provider_but_keeps_logs_with_null_fk(client):
    data = await _create(client)
    provider_id = uuid.UUID(data["id"])

    # A log row referencing the provider (as the translator job will write).
    async with AsyncSessionLocal() as session:
        book = BookHistory(
            original_filename="a.pdf",
            translated_filename="a_mm.pdf",
            file_path="data/pdfs/translated/a_mm.pdf",
            total_pages=1,
            completed_pages=1,
            status="completed",
            used_providers=[],
        )
        session.add(book)
        await session.flush()
        session.add(
            TranslationLog(
                book_id=book.id,
                provider_id=provider_id,
                page_number=1,
                model_used="model-a",
                status="ok",
            )
        )
        await session.commit()
        book_id = book.id

    resp = await client.delete(f"/api/providers/{data['id']}")
    assert resp.status_code == 204
    assert (await client.get("/api/providers")).json() == []

    # PRD §4.1: logs survive provider deletion with provider_id = NULL.
    async with AsyncSessionLocal() as session:
        log = (
            await session.execute(
                select(TranslationLog).where(TranslationLog.book_id == book_id)
            )
        ).scalar_one()
        assert log.provider_id is None
        assert log.model_used == "model-a"

        await session.execute(
            text("DELETE FROM books_history WHERE id = :id"), {"id": book_id}
        )
        await session.commit()


async def test_connection_test_failure_marks_provider_error(client, monkeypatch):
    data = await _create(client)

    async def fake_fetch(**kwargs):
        raise ModelFetchError("Invalid API key (HTTP 401).", status_code=401)

    monkeypatch.setattr("app.api.routes_providers.fetch_models", fake_fetch)

    resp = await client.post(f"/api/providers/{data['id']}/test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert "Invalid API key" in body["error"]
    assert body["status"] == "error"

    listing = await client.get("/api/providers")
    assert listing.json()[0]["status"] == "error"


async def test_connection_test_429_marks_provider_rate_limited(client, monkeypatch):
    data = await _create(client)

    async def fake_fetch(**kwargs):
        raise ModelFetchError("Rate limited (HTTP 429).", status_code=429)

    monkeypatch.setattr("app.api.routes_providers.fetch_models", fake_fetch)

    resp = await client.post(f"/api/providers/{data['id']}/test")
    assert resp.json()["status"] == "rate_limited"


async def test_reorder_swaps_priorities_and_404s_on_missing_id(client):
    first = await _create(client, name="A", priority=1)
    second = await _create(client, name="B", priority=2)

    resp = await client.put(
        "/api/providers/reorder",
        json={
            "items": [
                {"id": second["id"], "priority": 1},
                {"id": first["id"], "priority": 2},
            ]
        },
    )
    assert resp.status_code == 200
    items = resp.json()
    assert [p["name"] for p in items] == ["B", "A"]

    missing = await client.put(
        "/api/providers/reorder",
        json={"items": [{"id": str(uuid.uuid4()), "priority": 1}]},
    )
    assert missing.status_code == 404

    # Atomicity: a partial-batch failure must not mutate any priority.
    after = await client.get("/api/providers")
    assert {p["name"]: p["priority"] for p in after.json()} == {"A": 2, "B": 1}


async def test_get_models_endpoint_refreshes_discovery(client):
    data = await _create(client)

    resp = await client.get(f"/api/providers/{data['id']}/models")
    assert resp.status_code == 200
    assert resp.json()["models"] == ["model-a", "model-b"]

    unknown = await client.get(f"/api/providers/{uuid.uuid4()}/models")
    assert unknown.status_code == 404


async def test_connection_test_success_reports_models_and_recovers_status(
    client, monkeypatch
):
    data = await _create(client)

    # Provider was previously failing...
    async def failing(**kwargs):
        raise ModelFetchError("Invalid API key (HTTP 401).", status_code=401)

    monkeypatch.setattr("app.api.routes_providers.fetch_models", failing)
    await client.post(f"/api/providers/{data['id']}/test")

    # ...then the key works again: status must recover to active.
    async def working(**kwargs):
        from app.services.model_fetcher import FetchResult

        return FetchResult(models=["m1"], latency_ms=7)

    monkeypatch.setattr("app.api.routes_providers.fetch_models", working)
    resp = await client.post(f"/api/providers/{data['id']}/test")
    body = resp.json()
    assert body["ok"] is True
    assert body["models"] == ["m1"]
    assert body["latency_ms"] >= 0
    assert body["status"] == "active"

    listing = await client.get("/api/providers")
    assert listing.json()[0]["status"] == "active"


async def test_create_assigns_incremental_priority_when_omitted(client):
    first = await _create(client, name="One")
    second = await _create(client, name="Two")
    assert first["priority"] == 1
    assert second["priority"] == 2


async def test_unknown_provider_ids_return_404(client):
    ghost = str(uuid.uuid4())
    assert (await client.patch(f"/api/providers/{ghost}", json={"name": "x"})).status_code == 404
    assert (await client.delete(f"/api/providers/{ghost}")).status_code == 404
    assert (await client.post(f"/api/providers/{ghost}/test")).status_code == 404


async def test_create_forwards_raw_credentials_to_fetcher(client, monkeypatch):
    captured = {}

    async def recording(**kwargs):
        captured.update(kwargs)
        from app.services.model_fetcher import FetchResult

        return FetchResult(models=["m"], latency_ms=1)

    monkeypatch.setattr("app.api.routes_providers.fetch_models", recording)

    await client.post(
        "/api/providers",
        json={
            "name": "My Proxy",
            "api_key": RAW_KEY,
            "base_url": "https://proxy.example.com/v1",
            "account_id": "acc-1",
        },
    )
    # The fetcher must receive the RAW key and URL fields, not masked values.
    assert captured["api_key"] == RAW_KEY
    assert captured["name"] == "My Proxy"
    assert captured["base_url"] == "https://proxy.example.com/v1"
    assert captured["account_id"] == "acc-1"

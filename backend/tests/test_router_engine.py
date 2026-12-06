"""Router engine tests — failover, cool-down, round-robin (AC-1.2, PRD §3.1)."""

import time
import uuid

import pytest
from sqlalchemy import select

from app.database import AsyncSessionLocal
from app.models import Provider
from app.services import router_engine
from app.services.model_fetcher import FetchResult, ModelFetchError
from app.services.router_engine import (
    COOLDOWNS,
    AllProvidersFailed,
    ChatError,
    RouterEngine,
    RouterError,
    choose_model,
    load_candidates,
)


@pytest.fixture(autouse=True)
def _clear_cooldowns():
    COOLDOWNS.clear()
    yield
    COOLDOWNS.clear()


async def _add_provider(name: str, priority: int, **kwargs) -> Provider:
    async with AsyncSessionLocal() as session:
        p = Provider(
            name=name,
            api_key=f"key-{name}",
            priority=priority,
            **kwargs,
        )
        session.add(p)
        await session.commit()
        await session.refresh(p)
        return p


def _patch_discovery(monkeypatch, models=None, error=None):
    async def fake_fetch(**kwargs):
        if error is not None:
            raise ModelFetchError(error)
        return FetchResult(models=models or ["model-x"], latency_ms=1)

    monkeypatch.setattr("app.services.router_engine.fetch_models", fake_fetch)


def _patch_chat(monkeypatch, handler):
    monkeypatch.setattr("app.services.router_engine.chat_completion", handler)


async def test_failover_on_429_skips_and_cools_down_the_provider(monkeypatch):
    groq = await _add_provider("Groq", priority=1)
    _openrouter = await _add_provider("OpenRouter", priority=2)
    _patch_discovery(monkeypatch)

    calls: list[str] = []

    async def fake_chat(c, *, system, user, timeout):
        calls.append(c.name)
        if c.name == "Groq":
            raise ChatError("Rate limited (HTTP 429).", status_code=429)
        return "မှန်တယ်"

    _patch_chat(monkeypatch, fake_chat)
    engine = await RouterEngine.build()

    result = await engine.translate("Hello world", page=1)
    assert result.text == "မှန်တယ်"
    assert result.provider.name == "OpenRouter"
    assert len(result.failovers) == 1
    failover = result.failovers[0]
    assert failover.from_candidate.name == "Groq"
    assert failover.to_name == "OpenRouter"
    assert failover.reason == "429"  # SSE reason enum (PRD §7.2)

    # Groq is cooled down and mirrored in the DB status (PRD §3.1).
    assert groq.id in COOLDOWNS
    async with AsyncSessionLocal() as session:
        row = await session.get(Provider, groq.id)
        assert row.status == "rate_limited"

    # Next block: cooled Groq is never called again.
    calls.clear()
    result2 = await engine.translate("Hello again", page=2)
    assert calls == ["OpenRouter"]
    assert result2.failovers == []


async def test_all_providers_failing_raises_with_detail(monkeypatch):
    await _add_provider("Groq", priority=1)
    await _add_provider("OpenRouter", priority=2)
    _patch_discovery(monkeypatch)

    async def always_429(c, *, system, user, timeout):
        raise ChatError("Rate limited (HTTP 429).", status_code=429)

    _patch_chat(monkeypatch, always_429)
    engine = await RouterEngine.build()

    with pytest.raises(AllProvidersFailed) as exc:
        await engine.translate("Hello", page=3)
    assert "429" in str(exc.value)

    async with AsyncSessionLocal() as session:
        statuses = dict(
            (await session.execute(select(Provider.name, Provider.status))).all()
        )
    assert set(statuses.values()) == {"rate_limited"}


async def test_round_robin_alternates_starting_provider(monkeypatch):
    await _add_provider("Groq", priority=1)
    await _add_provider("OpenRouter", priority=2)
    _patch_discovery(monkeypatch)

    async def echo(c, *, system, user, timeout):
        return f"ok-{c.name}"

    _patch_chat(monkeypatch, echo)
    engine = await RouterEngine.build()

    first = await engine.translate("a", page=1)
    second = await engine.translate("b", page=2)
    third = await engine.translate("c", page=3)
    assert first.provider.name == "Groq"  # priority order initially
    assert second.provider.name == "OpenRouter"  # round-robin
    assert third.provider.name == "Groq"  # wraps around


async def test_load_candidates_orders_by_priority_and_skips_inactive(monkeypatch):
    await _add_provider("low", priority=9)
    await _add_provider("high", priority=1)
    await _add_provider("off", priority=2, is_active=False)

    cooled = await _add_provider("cooled", priority=3)
    COOLDOWNS[cooled.id] = time.monotonic() + 60

    candidates = await load_candidates()
    assert [c.name for c in candidates] == ["high", "low"]


async def test_expired_cooldown_resets_db_status_to_active():
    p = await _add_provider("Groq", priority=1, status="rate_limited")
    COOLDOWNS[p.id] = time.monotonic() - 1  # already expired

    candidates = await load_candidates()
    assert [c.name for c in candidates] == ["Groq"]
    async with AsyncSessionLocal() as session:
        row = await session.get(Provider, p.id)
        assert row.status == "active"
    assert p.id not in COOLDOWNS


async def test_build_fails_clearly_when_no_models_discoverable(monkeypatch):
    await _add_provider("Groq", priority=1)
    _patch_discovery(monkeypatch, error="Invalid API key (HTTP 401).")

    with pytest.raises(RouterError) as exc:
        await RouterEngine.build()
    assert "Invalid API key" in str(exc.value)


def test_choose_model_prefers_free_then_instruct():
    assert choose_model(["gpt-x", "free-mini"]) == "free-mini"
    assert choose_model(["llama-70b", "llama-8b-instruct"]) == "llama-8b-instruct"
    assert choose_model([]) is None
    assert choose_model(["solo-model"]) == "solo-model"


def test_chat_error_reason_enum():
    assert ChatError("x", status_code=429).reason == "429"
    assert ChatError("x", is_quota=True).reason == "quota"
    assert ChatError("x", status_code=500).reason == "error"


async def test_cooled_provider_rejected_until_wait(monkeypatch):
    """When every candidate is cooling, engine waits for the earliest expiry."""
    a = await _add_provider("Groq", priority=1)
    _patch_discovery(monkeypatch)
    COOLDOWNS[a.id] = time.monotonic() + 0.15  # short, test-friendly
    engine = RouterEngine([])  # candidates supplied manually below
    engine.candidates = [
        router_engine.ProviderCandidate(
            id=a.id, name=a.name, api_key="k", base_url=None,
            account_id=None, priority=1, model="m",
        )
    ]

    async def echo(c, *, system, user, timeout):
        return "ok"

    _patch_chat(monkeypatch, echo)
    result = await engine.translate("hi", page=1)  # waits ~0.2 s, then succeeds
    assert result.text == "ok"
    assert a.id not in COOLDOWNS  # cleared on success


def test_chat_target_base_url_overrides_recognized_name():
    """Regression: custom endpoint wins for chat too (mirrors discovery fix)."""
    c = router_engine.ProviderCandidate(
        id=uuid.uuid4(),
        name="Groq",
        api_key="k",
        base_url="http://gateway.local:9999",
        account_id=None,
        priority=1,
    )
    kind, url = router_engine._chat_target(c)
    assert kind == "openai"
    assert url == "http://gateway.local:9999/chat/completions"

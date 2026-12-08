"""Multi-provider auto-routing & failover engine (PRD §3.1, AC-1.2).

Responsibilities:
- Load active providers in priority order; round-robin cursor balances load
  across successful calls (PRD §3.1 "priority ordering and round-robin").
- Auto-model discovery per key at job start (AC-1.3: fetched, never hardcoded).
- Call the provider chat API with bounded retries + exponential backoff; on
  HTTP 429 / quota / persistent error → fail over to the next candidate
  *within the same block* (AC-1.2).
- Mark failing providers `rate_limited` / `error` in the DB and cool them down
  in-memory so they are skipped until the cool-down expires (PRD §3.1).

API keys never appear in exceptions, logs, or events — only in DB requests.
"""

import asyncio
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

import httpx
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import Provider
from app.models.provider import STATUS_ACTIVE, STATUS_ERROR, STATUS_RATE_LIMITED
from app.services.model_fetcher import ModelFetchError, fetch_models

SYSTEM_PROMPT = (
    "You are a professional English-to-Myanmar translator. Translate the "
    "user's text into Myanmar Unicode (Burmese). Preserve meaning, names, "
    "and numbers. Output ONLY the translation — no explanations, no quotes, "
    "no romanization."
)

# Bounded retry/backoff before failover (PRD §9: ≤3 retries, exponential).
RETRY_BACKOFF_BASE = 0.5
# Cool-downs after which a provider becomes eligible again (PRD §3.1).
COOLDOWN_RATE_LIMIT = 120.0
COOLDOWN_ERROR = 60.0

# provider_id → monotonic time when the cool-down expires (in-process only;
# DB `status` mirrors it for the UI and is lazily reset on expiry).
COOLDOWNS: dict[uuid.UUID, float] = {}


class RouterError(Exception):
    """Configuration-level routing failure; message is user-safe."""


class AllProvidersFailed(RouterError):
    """Every eligible provider failed for this block."""


class ChatError(Exception):
    """A single provider API call failed; message is user-safe."""

    def __init__(
        self, message: str, status_code: int | None = None, is_quota: bool = False
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.is_quota = is_quota

    @property
    def reason(self) -> str:
        """SSE failover reason enum: '429' | 'quota' | 'error' (PRD §7.2)."""
        if self.status_code == 429:
            return "429"
        if self.is_quota:
            return "quota"
        return "error"


@dataclass
class ProviderCandidate:
    id: uuid.UUID
    name: str
    api_key: str
    base_url: str | None
    account_id: str | None
    priority: int
    model: str = ""


@dataclass
class FailoverEvent:
    from_candidate: ProviderCandidate
    to_name: str
    reason: str
    page: int


@dataclass
class BlockTranslation:
    text: str
    provider: ProviderCandidate
    failovers: list[FailoverEvent] = field(default_factory=list)


def choose_model(models: Iterable[str], provider_name: str = "") -> str | None:
    """Pick a chat model automatically: free tier > instruct/chat > provider-specific > first."""
    pool = sorted({m for m in models if m})
    if not pool:
        return None
    free = [m for m in pool if "free" in m.lower()]
    pool = free or pool

    haystack = provider_name.lower().replace(" ", "").replace("-", "").replace("_", "")
    if "google" in haystack or "generativelanguage" in haystack:
        # Prefer Gemini models for Google AI Studio
        gemini = [m for m in pool if "gemini" in m.lower()]
        if gemini:
            return sorted(gemini)[0]
    if "openrouter" in haystack:
        # Prefer free models on OpenRouter
        free_or = [m for m in pool if "free" in m.lower() or ":free" in m.lower()]
        if free_or:
            return sorted(free_or)[0]
    if "deepseek" in haystack:
        # Prefer chat models for DeepSeek (deepseek-chat, deepseek-coder)
        deepseek_chat = [m for m in pool if "chat" in m.lower() or "coder" in m.lower()]
        if deepseek_chat:
            return sorted(deepseek_chat)[0]
    if "huggingface" in haystack or "hf" == haystack:
        # Prefer instruct/chat models for Hugging Face
        instruct = [m for m in pool if any(k in m.lower() for k in ("instruct", "chat", "llama", "mistral", "zephyr", "falcon"))]
        if instruct:
            return sorted(instruct)[0]
    if "cloudflare" in haystack or "workers" in haystack:
        # Prefer instruct/chat models for Cloudflare Workers AI
        instruct = [m for m in pool if any(k in m.lower() for k in ("instruct", "chat", "llama", "mistral"))]
        if instruct:
            return sorted(instruct)[0]

    preferred = [
        m
        for m in pool
        if any(k in m.lower() for k in ("chat", "instruct", "llm"))
    ]
    return sorted(preferred or pool)[0]


def _cooling(provider_id: uuid.UUID) -> bool:
    return COOLDOWNS.get(provider_id, 0.0) > time.monotonic()


async def load_candidates() -> list[ProviderCandidate]:
    """Active providers in priority order, excluding cooled-down ones.

    A DB `rate_limited`/`error` status whose in-process cool-down has expired
    (or was set by a previous server run) is lazily reset to `active`.
    """
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Provider)
            .where(Provider.is_active.is_(True))
            .order_by(Provider.priority.asc(), Provider.created_at.asc())
        )
        providers = list(result.scalars().all())
        for p in providers:
            if p.status != STATUS_ACTIVE and not _cooling(p.id):
                COOLDOWNS.pop(p.id, None)
                p.status = STATUS_ACTIVE
        await session.commit()

    return [
        ProviderCandidate(
            id=p.id,
            name=p.name,
            api_key=p.api_key,
            base_url=p.base_url,
            account_id=p.account_id,
            priority=p.priority,
        )
        for p in providers
        if not _cooling(p.id)
    ]


async def _mark_provider_status(provider_id: uuid.UUID, status: str) -> None:
    async with AsyncSessionLocal() as session:
        p = await session.get(Provider, provider_id)
        if p is not None and p.status != status:
            p.status = status
            await session.commit()


def _chat_target(c: ProviderCandidate) -> tuple[str, str]:
    """Return (kind, url) for the provider's chat-completions endpoint."""
    # Same precedence rule as model discovery: an explicit base URL is the
    # user's deliberate endpoint and overrides name-based inference.
    if c.base_url:
        return "openai", f"{c.base_url.rstrip('/')}/chat/completions"
    haystack = c.name.lower().replace(" ", "").replace("-", "").replace("_", "")
    if "google" in haystack or "generativelanguage" in haystack:
        return (
            "google",
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{c.model}:generateContent",
        )
    if "groq" in haystack:
        return "groq", "https://api.groq.com/openai/v1/chat/completions"
    if "openrouter" in haystack:
        return "openrouter", "https://openrouter.ai/api/v1/chat/completions"
    if "deepseek" in haystack:
        return "deepseek", "https://api.deepseek.com/v1/chat/completions"
    if "huggingface" in haystack or "hf" == haystack:
        return "huggingface", "https://api-inference.huggingface.co/models/"
    if "cloudflare" in haystack or "workers" in haystack:
        if not c.account_id:
            raise ChatError(
                "Cloudflare Workers AI requires an Account ID in provider settings."
            )
        return (
            "cloudflare",
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{c.account_id}/ai/v1/chat/completions",
        )
    raise ChatError(
        "Cannot determine the provider endpoint. Set a Base URL "
        "(OpenAI-compatible) or use a recognized provider name."
    )


async def chat_completion(
    c: ProviderCandidate,
    *,
    system: str,
    user: str,
    timeout: float,
) -> str:
    """One provider API call; raises ChatError with a user-safe message."""
    kind, url = _chat_target(c)

    if kind == "google":
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": c.api_key,  # header, not query — never in logs
        }
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.2},
        }
    elif kind == "huggingface":
        # Hugging Face Inference API: POST /models/{model} with inputs/parameters
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {c.api_key}",
        }
        # Combine system + user for HF inference API
        combined_prompt = f"{system}\n\nUser: {user}\n\nAssistant:"
        body = {
            "inputs": combined_prompt,
            "parameters": {
                "temperature": 0.2,
                "max_new_tokens": 4000,
                "return_full_text": False,
            },
        }
        # Append model to URL for HF inference API
        url = f"{url.rstrip('/')}{c.model}"
    else:
        # OpenAI-compatible: Groq, OpenRouter, DeepSeek, custom
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {c.api_key}",
        }
        body = {
            "model": c.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "max_tokens": 4000,
        }

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=headers, json=body)
    except httpx.TimeoutException:
        raise ChatError("Provider request timed out.") from None
    except httpx.HTTPError as exc:
        raise ChatError(f"Network error: {exc.__class__.__name__}.") from None

    detail = ""
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message", ""))
            elif isinstance(err, str):
                detail = err
    except Exception:  # noqa: BLE001 — best-effort detail extraction
        detail = resp.text[:200] if resp.text else ""

    if resp.status_code == 429:
        raise ChatError("Rate limited (HTTP 429).", status_code=429)
    if resp.status_code >= 400:
        suffix = f" — {detail}" if detail else ""
        raise ChatError(
            f"Provider returned HTTP {resp.status_code}.{suffix}",
            status_code=resp.status_code,
            is_quota="quota" in detail.lower(),
        )

    if kind == "google":
        try:
            parts = payload["candidates"][0]["content"]["parts"]
            text = "".join(str(p.get("text", "")) for p in parts)
        except (KeyError, IndexError, TypeError) as exc:
            raise ChatError("Provider returned an unexpected response shape.") from exc
    elif kind == "huggingface":
        # HF Inference API returns: [{"generated_text": "..."}] or {"generated_text": "..."}
        try:
            if isinstance(payload, list) and payload:
                text = payload[0].get("generated_text", "")
            elif isinstance(payload, dict):
                text = payload.get("generated_text", "")
            else:
                raise ChatError("Provider returned an unexpected response shape.")
        except (KeyError, IndexError, TypeError) as exc:
            raise ChatError("Provider returned an unexpected response shape.") from exc
    else:
        # OpenAI-compatible: Groq, OpenRouter, DeepSeek, custom
        try:
            text = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ChatError("Provider returned an unexpected response shape.") from exc

    if not isinstance(text, str) or not text.strip():
        raise ChatError("Provider returned an empty translation.")
    return text.strip()


class RouterEngine:
    """Job-scoped engine: discovered candidates + round-robin failover walk."""

    def __init__(
        self, candidates: list[ProviderCandidate], skipped: list[str] | None = None
    ) -> None:
        self.candidates = candidates
        self.skipped = skipped or []
        self.cursor = 0

    @classmethod
    async def build(cls) -> RouterEngine:
        """Discover models for every active provider (parallel, bounded)."""
        candidates = await load_candidates()
        if not candidates:
            raise RouterError(
                "No active providers configured. Add a provider in Settings."
            )

        async def discover(
            c: ProviderCandidate,
        ) -> tuple[ProviderCandidate, str | None, str | None]:
            try:
                result = await fetch_models(
                    name=c.name,
                    api_key=c.api_key,
                    base_url=c.base_url,
                    account_id=c.account_id,
                )
            except ModelFetchError as exc:
                return c, None, exc.message
            return c, choose_model(result.models, c.name), "no models available"

        results = await asyncio.gather(*(discover(c) for c in candidates))
        usable: list[ProviderCandidate] = []
        skipped: list[str] = []
        for candidate, model, error in results:
            if model:
                candidate.model = model
                usable.append(candidate)
            else:
                skipped.append(f"{candidate.name}: {error}")

        if not usable:
            raise RouterError(
                "No provider returned usable models — " + "; ".join(skipped[:3])
            )
        return cls(usable, skipped)

    def _rotated_indices(self) -> list[int]:
        n = len(self.candidates)
        return [(self.cursor + i) % n for i in range(n)]

    async def _wait_for_earliest_cooldown(self) -> None:
        """All candidates cooling: wait for the earliest expiry (bounded by
        COOLDOWN_RATE_LIMIT) so a single-provider 429 resumes seamlessly."""
        now = time.monotonic()
        remaining = [
            exp - now for exp in COOLDOWNS.values() if exp > now
        ]
        if remaining:
            await asyncio.sleep(min(min(remaining), COOLDOWN_RATE_LIMIT) + 0.05)

    async def _attempt(
        self, c: ProviderCandidate, text: str
    ) -> tuple[str | None, ChatError | None]:
        """Call one provider with bounded retries/backoff (PRD §9)."""
        max_retries = max(1, settings.provider_max_retries)
        last: ChatError | None = None
        for attempt in range(max_retries):
            try:
                out = await chat_completion(
                    c,
                    system=SYSTEM_PROMPT,
                    user=text,
                    timeout=settings.provider_timeout_seconds,
                )
                return out, None
            except ChatError as exc:
                last = exc
                if exc.reason in ("429", "quota") or attempt == max_retries - 1:
                    break
                await asyncio.sleep(RETRY_BACKOFF_BASE * (2**attempt))
        return None, last

    async def _record_failure(
        self, c: ProviderCandidate, err: ChatError
    ) -> None:
        if err.reason in ("429", "quota"):
            COOLDOWNS[c.id] = time.monotonic() + COOLDOWN_RATE_LIMIT
            await _mark_provider_status(c.id, STATUS_RATE_LIMITED)
        else:
            COOLDOWNS[c.id] = time.monotonic() + COOLDOWN_ERROR
            await _mark_provider_status(c.id, STATUS_ERROR)

    async def translate(self, text: str, *, page: int) -> BlockTranslation:
        """Translate one block, failing over across candidates (AC-1.2)."""
        n = len(self.candidates)
        eligible = [
            i for i in self._rotated_indices() if not _cooling(self.candidates[i].id)
        ]
        if not eligible:
            await self._wait_for_earliest_cooldown()
            eligible = [
                i
                for i in self._rotated_indices()
                if not _cooling(self.candidates[i].id)
            ]
        if not eligible:
            raise AllProvidersFailed(
                "All providers are cooling down after rate limits. "
                "Add another provider or wait for the cool-down to expire."
            )

        failures: list[tuple[ProviderCandidate, str]] = []
        for idx in eligible:
            candidate = self.candidates[idx]
            out, err = await self._attempt(candidate, text)
            if out is not None:
                self.cursor = (idx + 1) % n
                if candidate.id in COOLDOWNS:
                    COOLDOWNS.pop(candidate.id, None)
                    await _mark_provider_status(candidate.id, STATUS_ACTIVE)
                failovers = [
                    FailoverEvent(
                        from_candidate=failed,
                        to_name=candidate.name,
                        reason=reason,
                        page=page,
                    )
                    for failed, reason in failures
                ]
                return BlockTranslation(
                    text=out, provider=candidate, failovers=failovers
                )
            assert err is not None  # _attempt returns (None, err) on failure
            failures.append((candidate, err.reason))
            await self._record_failure(candidate, err)

        detail = ", ".join(f"{c.name} ({r})" for c, r in failures)
        raise AllProvidersFailed(f"All providers failed for page {page}: {detail}.")

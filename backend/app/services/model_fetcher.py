"""Auto-discovery of available models per provider key (PRD §3.1, AC-1.3).

Supported endpoints:
- Google AI Studio   GET https://generativelanguage.googleapis.com/v1beta/models?key=...
- Groq               GET https://api.groq.com/openai/v1/models (Bearer)
- OpenRouter         GET https://openrouter.ai/api/v1/models   (Bearer)
- Cloudflare Workers GET https://api.cloudflare.com/client/v4/accounts/{id}/ai/models/search (Bearer)
- DeepSeek           GET https://api.deepseek.com/v1/models    (Bearer, OpenAI-compatible)
- Hugging Face       GET https://huggingface.co/api/models     (Bearer, HF Hub API)
- Custom base_url    GET {base_url}/models                     (OpenAI-compatible, Bearer)
"""

import time
from dataclasses import dataclass, field
from typing import Any

import httpx

GOOGLE_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
CLOUDFLARE_MODELS_URL = (
    "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/models/search"
)
DEEPSEEK_MODELS_URL = "https://api.deepseek.com/v1/models"
HUGGINGFACE_MODELS_URL = "https://huggingface.co/api/models"

DEFAULT_TIMEOUT = 15.0


class ModelFetchError(Exception):
    """Raised when model discovery fails; message is safe to show to the user."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code

    @property
    def is_rate_limited(self) -> bool:
        return self.status_code == 429

    @property
    def is_auth_error(self) -> bool:
        return self.status_code in (401, 403)


@dataclass
class FetchResult:
    models: list[str] = field(default_factory=list)
    latency_ms: int = 0


def _detect_target(
    name: str, base_url: str | None, account_id: str | None
) -> tuple[str, str | None]:
    """Return (kind, url) where kind is google|groq|openrouter|cloudflare|deepseek|huggingface|openai."""
    # An explicit base URL always wins: it is the user's deliberate endpoint
    # (proxy / OpenAI-compatible gateway) and must override name inference,
    # even when the provider is named after a recognized service.
    if base_url:
        return "openai", f"{base_url.rstrip('/')}/models"
    haystack = name.lower().replace(" ", "").replace("-", "").replace("_", "")

    if "google" in haystack or "generativelanguage" in haystack:
        return "google", GOOGLE_MODELS_URL
    if "groq" in haystack:
        return "groq", GROQ_MODELS_URL
    if "openrouter" in haystack:
        return "openrouter", OPENROUTER_MODELS_URL
    if "deepseek" in haystack:
        return "deepseek", DEEPSEEK_MODELS_URL
    if "huggingface" in haystack or "hf" == haystack:
        return "huggingface", HUGGINGFACE_MODELS_URL
    if "cloudflare" in haystack or "workers" in haystack:
        if not account_id:
            raise ModelFetchError(
                "Cloudflare Workers AI requires an Account ID in provider settings."
            )
        return "cloudflare", CLOUDFLARE_MODELS_URL.format(account_id=account_id)
    raise ModelFetchError(
        "Cannot determine the provider endpoint. Set a Base URL "
        "(OpenAI-compatible) or use a recognized provider name "
        "(Google AI Studio, Groq, OpenRouter, DeepSeek, Hugging Face, Cloudflare Workers AI)."
    )


def _parse_models(kind: str, payload: Any) -> list[str]:
    if kind == "google":
        raw = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(raw, list):
            return []
        # Names look like "models/gemini-2.0-flash"; strip the prefix.
        return sorted(
            {
                str(m.get("name", "")).removeprefix("models/")
                for m in raw
                if isinstance(m, dict) and m.get("name")
            }
        )
    if kind == "cloudflare":
        raw = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(raw, list):
            return []
        return sorted(
            {
                str(m.get("id", ""))
                for m in raw
                if isinstance(m, dict) and m.get("id")
            }
        )
    if kind == "deepseek":
        # DeepSeek uses OpenAI-compatible format: {"data": [{"id": ...}, ...]}
        raw = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw, list):
            return []
        return sorted(
            {str(m.get("id", "")) for m in raw if isinstance(m, dict) and m.get("id")}
        )
    if kind == "huggingface":
        # Hugging Face Hub API returns a list of model objects
        if not isinstance(payload, list):
            return []
        return sorted(
            {
                str(m.get("modelId", ""))
                for m in payload
                if isinstance(m, dict) and m.get("modelId")
            }
        )
    # OpenAI-compatible: {"data": [{"id": ...}, ...]} (Groq, OpenRouter, custom)
    raw = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    return sorted(
        {str(m.get("id", "")) for m in raw if isinstance(m, dict) and m.get("id")}
    )


async def fetch_models(
    *,
    name: str,
    api_key: str,
    base_url: str | None = None,
    account_id: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> FetchResult:
    """Fetch available model ids for a provider key; raises ModelFetchError."""
    kind, url = _detect_target(name, base_url, account_id)

    headers: dict[str, str] = {"Accept": "application/json"}
    params: dict[str, str] = {}
    if kind == "google":
        params["key"] = api_key
    else:
        headers["Authorization"] = f"Bearer {api_key}"

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers=headers, params=params)
    except httpx.TimeoutException:
        raise ModelFetchError("Provider request timed out.") from None
    except httpx.HTTPError as exc:
        raise ModelFetchError(f"Network error: {exc.__class__.__name__}.") from None
    latency_ms = int((time.perf_counter() - started) * 1000)

    if resp.status_code == 429:
        raise ModelFetchError("Rate limited (HTTP 429).", status_code=429)
    if resp.status_code in (401, 403):
        raise ModelFetchError("Invalid API key (HTTP "
                              f"{resp.status_code}).", status_code=resp.status_code)
    if resp.status_code >= 400:
        detail = ""
        try:
            body = resp.json()
            detail = str(body.get("error", {}).get("message", "")) if isinstance(body, dict) else ""
        except Exception:  # noqa: BLE001 — best-effort detail extraction
            detail = resp.text[:200]
        suffix = f" — {detail}" if detail else ""
        raise ModelFetchError(
            f"Provider returned HTTP {resp.status_code}.{suffix}",
            status_code=resp.status_code,
        )

    try:
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        # Provider returned non-JSON (e.g., HTML error page). Include status and
        # a preview of the response body so the user can diagnose the issue.
        preview = resp.text[:500] if resp.text else "<empty>"
        raise ModelFetchError(
            f"Provider returned non-JSON response (HTTP {resp.status_code}): {preview}"
        ) from exc

    return FetchResult(models=_parse_models(kind, payload), latency_ms=latency_ms)

"""Unit tests for model discovery (PRD AC-1.3) with mocked HTTP transport."""

import httpx
import pytest

from app.services.model_fetcher import (
    ModelFetchError,
    fetch_models,
)


def _patch_client(monkeypatch, handler):
    """Route all outbound HTTP from fetch_models to a MockTransport handler."""
    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_client(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


async def test_google_uses_key_query_param_and_parses_model_names(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        seen["key"] = request.url.params.get("key")
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "models/gemini-2.0-flash"},
                    {"name": "models/gemini-1.5-pro"},
                ]
            },
        )

    _patch_client(monkeypatch, handler)
    result = await fetch_models(name="Google AI Studio", api_key="g-key")

    assert seen["host"] == "generativelanguage.googleapis.com"
    assert seen["key"] == "g-key"
    assert result.models == ["gemini-1.5-pro", "gemini-2.0-flash"]


async def test_groq_uses_bearer_header_and_parses_data_ids(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["host"] = request.url.host
        return httpx.Response(
            200, json={"data": [{"id": "llama-3.3-70b"}, {"id": "qwen2-72b"}]}
        )

    _patch_client(monkeypatch, handler)
    result = await fetch_models(name="Groq", api_key="g-key")

    assert seen["auth"] == "Bearer g-key"
    assert seen["host"] == "api.groq.com"
    assert result.models == ["llama-3.3-70b", "qwen2-72b"]


async def test_cloudflare_requires_account_id():
    with pytest.raises(ModelFetchError, match="Account ID"):
        await fetch_models(name="Cloudflare Workers AI", api_key="c-key")


async def test_cloudflare_uses_account_id_and_parses_result(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"result": [{"id": "sq-1"}, {"id": "sq-2"}]})

    _patch_client(monkeypatch, handler)
    result = await fetch_models(
        name="Cloudflare Workers AI", api_key="c-key", account_id="acc99"
    )

    assert "/accounts/acc99/" in seen["url"]
    assert result.models == ["sq-1", "sq-2"]


async def test_custom_base_url_builds_openai_compatible_models_endpoint(
    monkeypatch,
):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"data": [{"id": "local-model"}]})

    _patch_client(monkeypatch, handler)
    result = await fetch_models(
        name="My Proxy", api_key="p-key", base_url="https://proxy.example.com/v1/"
    )

    assert seen["url"] == "https://proxy.example.com/v1/models"
    assert seen["auth"] == "Bearer p-key"
    assert result.models == ["local-model"]


async def test_base_url_overrides_recognized_provider_name(monkeypatch):
    """Regression: an explicit endpoint wins even for names like 'Groq'."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"data": [{"id": "proxy-model"}]})

    _patch_client(monkeypatch, handler)
    result = await fetch_models(
        name="Groq", api_key="g-key", base_url="http://gateway.local:9999"
    )

    assert seen["url"] == "http://gateway.local:9999/models"
    assert result.models == ["proxy-model"]


async def test_unrecognized_provider_without_base_url_is_rejected():
    with pytest.raises(ModelFetchError, match="Cannot determine"):
        await fetch_models(name="Mystery Service", api_key="k")


async def test_401_maps_to_auth_error(monkeypatch):
    _patch_client(monkeypatch, lambda request: httpx.Response(401, json={}))

    with pytest.raises(ModelFetchError) as exc:
        await fetch_models(name="Groq", api_key="bad")

    assert exc.value.is_auth_error
    assert "Invalid API key" in exc.value.message


async def test_429_maps_to_rate_limited(monkeypatch):
    _patch_client(monkeypatch, lambda request: httpx.Response(429, json={}))

    with pytest.raises(ModelFetchError) as exc:
        await fetch_models(name="Groq", api_key="k")

    assert exc.value.is_rate_limited


async def test_timeout_maps_to_friendly_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("boom")

    _patch_client(monkeypatch, handler)

    with pytest.raises(ModelFetchError, match="timed out"):
        await fetch_models(name="Groq", api_key="k")


async def test_non_json_body_maps_to_error(monkeypatch):
    _patch_client(
        monkeypatch,
        lambda request: httpx.Response(
            200, content=b"<html>oops</html>", headers={"content-type": "application/json"}
        ),
    )

    with pytest.raises(ModelFetchError, match="non-JSON response"):
        await fetch_models(name="Groq", api_key="k")


async def test_provider_name_variations_detected(monkeypatch):
    """Provider names with spaces/hyphens/underscores are recognized."""
    import httpx

    async def _test_name(name: str, expected_kind: str):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            if expected_kind == "openrouter":
                return httpx.Response(200, json={"data": [{"id": "test-model"}]})
            elif expected_kind == "groq":
                return httpx.Response(200, json={"data": [{"id": "test-model"}]})
            elif expected_kind == "google":
                return httpx.Response(200, json={"models": [{"name": "models/test-model"}]})
            return httpx.Response(404)

        _patch_client(monkeypatch, handler)
        result = await fetch_models(name=name, api_key="test-key")
        assert result.models == ["test-model"], f"Failed for name: {name}"

    # OpenRouter variations
    await _test_name("OpenRouter", "openrouter")
    await _test_name("Open Router", "openrouter")
    await _test_name("Open-Router", "openrouter")
    await _test_name("Open_Router", "openrouter")
    await _test_name("open router", "openrouter")

    # Groq variations
    await _test_name("Groq Cloud", "groq")
    await _test_name("Groq-Cloud", "groq")

    # Google variations - need separate test since URL differs
    # (tested in test_google_uses_key_query_param_and_parses_model_names)


async def test_deepseek_uses_bearer_and_parses_openai_format(monkeypatch):
    """DeepSeek uses OpenAI-compatible API with Bearer auth."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["host"] = request.url.host
        return httpx.Response(200, json={"data": [{"id": "deepseek-chat"}, {"id": "deepseek-coder"}]})

    _patch_client(monkeypatch, handler)
    result = await fetch_models(name="DeepSeek", api_key="ds-key")

    assert seen["auth"] == "Bearer ds-key"
    assert seen["host"] == "api.deepseek.com"
    assert result.models == ["deepseek-chat", "deepseek-coder"]


async def test_huggingface_uses_bearer_and_parses_hf_format(monkeypatch):
    """Hugging Face uses Hub API with Bearer auth."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["host"] = request.url.host
        return httpx.Response(200, json=[{"modelId": "meta-llama/Llama-2-7b-chat-hf"}, {"modelId": "mistralai/Mistral-7B-Instruct-v0.1"}])

    _patch_client(monkeypatch, handler)
    result = await fetch_models(name="Hugging Face", api_key="hf-key")

    assert seen["auth"] == "Bearer hf-key"
    assert seen["host"] == "huggingface.co"
    assert result.models == ["meta-llama/Llama-2-7b-chat-hf", "mistralai/Mistral-7B-Instruct-v0.1"]


async def test_deepseek_name_variations(monkeypatch):
    """DeepSeek provider name variations are recognized."""
    import httpx

    for name in ["DeepSeek", "Deep Seek", "Deep-Seek"]:
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["host"] = request.url.host
            return httpx.Response(200, json={"data": [{"id": "test-model"}]})

        _patch_client(monkeypatch, handler)
        result = await fetch_models(name=name, api_key="test-key")
        assert result.models == ["test-model"], f"Failed for name: {name}"
        assert seen["host"] == "api.deepseek.com", f"Wrong host for {name}: {seen.get('host')}"


async def test_huggingface_name_variations(monkeypatch):
    """Hugging Face provider name variations are recognized."""
    import httpx

    for name in ["Hugging Face", "HuggingFace", "HF"]:
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["host"] = request.url.host
            return httpx.Response(200, json=[{"modelId": "test-model"}])

        _patch_client(monkeypatch, handler)
        result = await fetch_models(name=name, api_key="test-key")
        assert result.models == ["test-model"], f"Failed for name: {name}"
        assert seen["host"] == "huggingface.co", f"Wrong host for {name}: {seen.get('host')}"

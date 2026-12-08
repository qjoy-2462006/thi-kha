"""Provider CRUD, connection test, model discovery, and reorder (PRD §7.1)."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.models import Provider
from app.models.provider import STATUS_ACTIVE, STATUS_ERROR, STATUS_RATE_LIMITED
from app.schemas.provider_schema import (
    ModelsResponse,
    ProviderCreate,
    ProviderResponse,
    ProviderTestResponse,
    ProviderUpdate,
    ReorderRequest,
)
from app.services.model_fetcher import (
    FetchResult,
    ModelFetchError,
    fetch_models,
)

router = APIRouter(prefix="/api/providers", tags=["providers"])


def mask_key(key: str) -> str:
    """PRD AC-1.4 — never expose the raw key."""
    if len(key) <= 8:
        return "••••"
    return f"{key[:4]}…{key[-4:]}"


def to_response(p: Provider, models: list[str] | None = None) -> ProviderResponse:
    return ProviderResponse(
        id=p.id,
        name=p.name,
        api_key_masked=mask_key(p.api_key),
        base_url=p.base_url,
        account_id=p.account_id,
        priority=p.priority,
        is_active=p.is_active,
        status=p.status,
        created_at=p.created_at,
        models=models or [],
    )


async def _fetch_or_400(p: Provider) -> FetchResult:
    try:
        return await fetch_models(
            name=p.name, api_key=p.api_key, base_url=p.base_url, account_id=p.account_id
        )
    except ModelFetchError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc


@router.get("", response_model=list[ProviderResponse])
async def list_providers(session: AsyncSession = Depends(get_session)) -> list[ProviderResponse]:
    result = await session.execute(
        select(Provider).order_by(Provider.priority.asc(), Provider.created_at.asc())
    )
    return [to_response(p) for p in result.scalars().all()]


@router.post("", response_model=ProviderResponse, status_code=201)
async def create_provider(
    body: ProviderCreate, session: AsyncSession = Depends(get_session)
) -> ProviderResponse:
    # Validate the key BEFORE inserting so no invalid row is ever stored
    # (PRD AC-1.1).
    try:
        result = await fetch_models(
            name=body.name,
            api_key=body.api_key,
            base_url=body.base_url,
            account_id=body.account_id,
        )
    except ModelFetchError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc

    if body.priority is not None:
        priority = body.priority
    else:
        max_priority = await session.execute(select(func.max(Provider.priority)))
        current_max = max_priority.scalar()
        priority = (current_max + 1) if current_max is not None else 1

    provider = Provider(
        name=body.name,
        api_key=body.api_key,
        base_url=body.base_url,
        account_id=body.account_id,
        priority=priority,
        is_active=True,
        status=STATUS_ACTIVE,
    )
    session.add(provider)
    await session.commit()
    await session.refresh(provider)
    return to_response(provider, models=result.models)


@router.patch("/{provider_id}", response_model=ProviderResponse)
async def update_provider(
    provider_id: UUID, body: ProviderUpdate, session: AsyncSession = Depends(get_session)
) -> ProviderResponse:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found.")

    updates = body.model_dump(exclude_unset=True)
    # A key change invalidates the previous discovery/status.
    if "api_key" in updates and updates["api_key"] != provider.api_key:
        updates.setdefault("status", STATUS_ACTIVE)
    for field, value in updates.items():
        setattr(provider, field, value)

    await session.commit()
    await session.refresh(provider)
    return to_response(provider)


@router.delete("/{provider_id}", status_code=204)
async def delete_provider(
    provider_id: UUID, session: AsyncSession = Depends(get_session)
) -> None:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found.")
    # translation_logs.provider_id → ON DELETE SET NULL (PRD §4.1).
    await session.delete(provider)
    await session.commit()


@router.post("/{provider_id}/test", response_model=ProviderTestResponse)
async def test_provider(
    provider_id: UUID, session: AsyncSession = Depends(get_session)
) -> ProviderTestResponse:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found.")

    try:
        result = await fetch_models(
            name=provider.name,
            api_key=provider.api_key,
            base_url=provider.base_url,
            account_id=provider.account_id,
        )
    except ModelFetchError as exc:
        if exc.is_rate_limited:
            provider.status = STATUS_RATE_LIMITED
        else:
            provider.status = STATUS_ERROR
        await session.commit()
        return ProviderTestResponse(
            ok=False,
            latency_ms=0,
            models=[],
            error=exc.message,
            status=provider.status,
        )

    provider.status = STATUS_ACTIVE
    # Clear any in-memory cooldown so router can use this provider immediately
    from app.services.router_engine import COOLDOWNS
    COOLDOWNS.pop(provider_id, None)
    await session.commit()
    return ProviderTestResponse(
        ok=True,
        latency_ms=result.latency_ms,
        models=result.models,
        status=provider.status,
    )


@router.get("/{provider_id}/models", response_model=ModelsResponse)
async def get_provider_models(
    provider_id: UUID, session: AsyncSession = Depends(get_session)
) -> ModelsResponse:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found.")

    result = await _fetch_or_400(provider)
    provider.status = STATUS_ACTIVE
    await session.commit()
    return ModelsResponse(models=result.models)


@router.put("/reorder", response_model=list[ProviderResponse])
async def reorder_providers(
    body: ReorderRequest, session: AsyncSession = Depends(get_session)
) -> list[ProviderResponse]:
    ids = [item.id for item in body.items]
    result = await session.execute(select(Provider).where(Provider.id.in_(ids)))
    found = {p.id: p for p in result.scalars().all()}

    missing = [str(i) for i in ids if i not in found]
    if missing:
        raise HTTPException(
            status_code=404, detail=f"Providers not found: {', '.join(missing)}"
        )

    # Single transaction for the whole reorder (data integrity).
    for item in body.items:
        found[item.id].priority = item.priority
    await session.commit()

    ordered = await session.execute(
        select(Provider).order_by(Provider.priority.asc(), Provider.created_at.asc())
    )
    return [to_response(p) for p in ordered.scalars().all()]

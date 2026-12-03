from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db, init_db
from app.fetcher import FetchError, HybridFetcher
from app.models import ExtractedRecord, MutationLog, ScrapeTarget
from app.pipeline import ExtractionError, ScraperPipeline, TargetInitializationError
from app.schemas import (
    ExtractedRecordResponse,
    MutationLogResponse,
    ScrapeRunResponse,
    TargetCreateRequest,
    TargetResponse,
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize SQLite schema and shared async HTTP fetcher on startup."""
    await init_db()
    fetcher = HybridFetcher()
    await fetcher._ensure_client()
    app.state.fetcher = fetcher
    try:
        yield
    finally:
        await fetcher.aclose()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
)


def get_fetcher(request: Request) -> HybridFetcher:
    """Dependency returning the shared HybridFetcher instance."""
    fetcher: HybridFetcher | None = getattr(request.app.state, "fetcher", None)
    if fetcher is None:
        fetcher = HybridFetcher()
        request.app.state.fetcher = fetcher
    return fetcher


def get_pipeline(fetcher: HybridFetcher = Depends(get_fetcher)) -> ScraperPipeline:
    """Dependency constructing the ScraperPipeline."""
    return ScraperPipeline(fetcher=fetcher)


async def _get_target_or_404(target_id: int, db: AsyncSession) -> ScrapeTarget:
    result = await db.execute(select(ScrapeTarget).where(ScrapeTarget.id == target_id))
    target = result.scalar_one_or_none()
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"ScrapeTarget {target_id} not found.",
        )
    return target


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Simple healthcheck endpoint."""
    return {"status": "ok"}


@app.post(
    "/targets",
    response_model=TargetResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_target(
    payload: TargetCreateRequest,
    db: AsyncSession = Depends(get_db),
    pipeline: ScraperPipeline = Depends(get_pipeline),
) -> TargetResponse:
    """Register a target URL and field schema, immediately fetching the page to initialize fingerprints."""
    try:
        target = await pipeline.initialize_target(db, payload)
        return TargetResponse.model_validate(target)
    except TargetInitializationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except FetchError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@app.post("/scrape/{target_id}", response_model=ScrapeRunResponse)
async def run_scrape(
    target_id: int,
    db: AsyncSession = Depends(get_db),
    pipeline: ScraperPipeline = Depends(get_pipeline),
) -> ScrapeRunResponse:
    """Run the async extraction and adaptive structure re-alignment pipeline for a target."""
    target = await _get_target_or_404(target_id, db)
    try:
        return await pipeline.scrape_target(db, target)
    except ExtractionError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except FetchError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@app.get("/records/{target_id}", response_model=list[ExtractedRecordResponse])
async def get_records(
    target_id: int,
    db: AsyncSession = Depends(get_db),
) -> list[ExtractedRecordResponse]:
    """Return normalized extracted records for a registered target."""
    await _get_target_or_404(target_id, db)
    result = await db.execute(
        select(ExtractedRecord)
        .where(ExtractedRecord.target_id == target_id)
        .order_by(ExtractedRecord.scraped_at.desc(), ExtractedRecord.id.asc())
    )
    records = result.scalars().all()
    return [ExtractedRecordResponse.model_validate(rec) for rec in records]


@app.get("/mutations/{target_id}", response_model=list[MutationLogResponse])
async def get_mutations(
    target_id: int,
    db: AsyncSession = Depends(get_db),
) -> list[MutationLogResponse]:
    """Return the history of detected layout mutations and healed selectors for a target."""
    await _get_target_or_404(target_id, db)
    result = await db.execute(
        select(MutationLog)
        .where(MutationLog.target_id == target_id)
        .order_by(MutationLog.detected_at.desc(), MutationLog.id.asc())
    )
    mutations = result.scalars().all()
    return [MutationLogResponse.model_validate(mut) for mut in mutations]

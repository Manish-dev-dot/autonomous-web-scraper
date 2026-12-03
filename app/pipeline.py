from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

from bs4 import BeautifulSoup, Tag
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.fetcher import HybridFetcher
from app.fingerprinter import ElementFingerprint, extract_raw_value, fingerprint_element
from app.models import ExtractedRecord, MutationLog, ScrapeTarget
from app.realigner import StructureRealigner
from app.schemas import (
    ExtractedRecordResponse,
    MutationLogResponse,
    ScrapeRunResponse,
    TargetCreateRequest,
    normalize_and_validate_value,
)


class TargetInitializationError(ValueError):
    """Raised when initial selector resolution or validation fails during target registration."""


class ExtractionError(RuntimeError):
    """Raised when extraction and structural re-alignment both fail for a required target element."""


class ScraperPipeline:
    """Coordinates fetching, fingerprinting, extraction, auto-realignment, and DB persistence."""

    def __init__(
        self,
        fetcher: HybridFetcher | None = None,
        realigner: StructureRealigner | None = None,
    ) -> None:
        self.fetcher = fetcher or HybridFetcher()
        self.realigner = realigner or StructureRealigner()

    async def initialize_target(
        self,
        session: AsyncSession,
        payload: TargetCreateRequest,
    ) -> ScrapeTarget:
        """Fetch target URL, validate initial selectors, capture DOM fingerprints, and persist target."""
        fetch_result = await self.fetcher.fetch(str(payload.url), use_js=payload.use_js)
        soup = BeautifulSoup(fetch_result.html, "lxml")

        item_fingerprint: dict[str, Any] | None = None
        extraction_root: Tag = soup

        if payload.item_selector:
            containers = soup.select(payload.item_selector)
            if not containers:
                raise TargetInitializationError(
                    f"item_selector '{payload.item_selector}' matched 0 elements on {payload.url}"
                )
            extraction_root = containers[0]
            item_fingerprint = fingerprint_element(extraction_root).model_dump()

        stored_configs: dict[str, Any] = {}
        for field_name, field_cfg in payload.fields.items():
            matched_el = extraction_root.select_one(field_cfg.selector)
            if matched_el is None:
                raise TargetInitializationError(
                    f"Initial selector '{field_cfg.selector}' for field '{field_name}' matched nothing."
                )

            raw_val = extract_raw_value(matched_el, attribute=field_cfg.attribute)
            is_valid, _ = normalize_and_validate_value(raw_val, field_cfg.field_type)
            if not is_valid:
                raise TargetInitializationError(
                    f"Initial value '{raw_val}' for field '{field_name}' failed "
                    f"validation as '{field_cfg.field_type}'."
                )

            fp = fingerprint_element(matched_el, attribute=field_cfg.attribute)
            stored_configs[field_name] = {
                "selector": field_cfg.selector,
                "field_type": field_cfg.field_type,
                "attribute": field_cfg.attribute,
                "required": field_cfg.required,
                "fingerprint": fp.model_dump(),
            }

        target = ScrapeTarget(
            url=str(payload.url),
            use_js=payload.use_js,
            item_selector=payload.item_selector,
            item_fingerprint=item_fingerprint,
            field_configs=stored_configs,
        )
        session.add(target)
        await session.commit()
        await session.refresh(target)
        return target

    async def scrape_target(
        self,
        session: AsyncSession,
        target: ScrapeTarget,
    ) -> ScrapeRunResponse:
        """Execute extraction for a registered target, auto-healing broken selectors when needed."""
        fetch_result = await self.fetcher.fetch(target.url, use_js=target.use_js)
        soup = BeautifulSoup(fetch_result.html, "lxml")

        mutations_created: list[MutationLog] = []
        records_created: list[ExtractedRecord] = []
        target_dirty = False

        containers: list[Tag]
        if target.item_selector:
            containers = soup.select(target.item_selector)
            if not containers and target.item_fingerprint:
                item_fp = ElementFingerprint(**target.item_fingerprint)
                healed_item = self.realigner.find_best_match(
                    scope=soup,
                    target_fp=item_fp,
                    field_type=None,
                    attribute=None,
                    allow_multiple=True,
                )
                if healed_item is None:
                    raise ExtractionError(
                        f"item_selector '{target.item_selector}' matched 0 elements and could not be realigned."
                    )

                mutation = MutationLog(
                    target_id=target.id,
                    field_name="__item_container__",
                    old_selector=target.item_selector,
                    new_selector=healed_item.new_selector,
                    confidence_score=healed_item.confidence_score,
                    reason="selector_not_found",
                )
                session.add(mutation)
                mutations_created.append(mutation)

                target.item_selector = healed_item.new_selector
                target.item_fingerprint = healed_item.fingerprint.model_dump()
                target_dirty = True
                containers = soup.select(healed_item.new_selector)

            if not containers:
                raise ExtractionError(
                    f"item_selector '{target.item_selector}' returned 0 containers."
                )
        else:
            containers = [soup]

        updated_configs = copy.deepcopy(target.field_configs)
        healed_fields: set[str] = set()

        for container in containers:
            row_data: dict[str, Any] = {}
            for field_name, cfg in updated_configs.items():
                selector = cfg["selector"]
                field_type = cfg["field_type"]
                attribute = cfg.get("attribute")
                required = cfg.get("required", True)

                matched_el = container.select_one(selector)
                reason: str | None = None
                if matched_el is None:
                    reason = "selector_not_found"
                else:
                    raw_val = extract_raw_value(matched_el, attribute=attribute)
                    is_valid, normalized_val = normalize_and_validate_value(raw_val, field_type)
                    if is_valid:
                        row_data[field_name] = normalized_val
                    else:
                        reason = "validation_failed"

                if reason is not None:
                    fp = ElementFingerprint(**cfg["fingerprint"])
                    healed = self.realigner.find_best_match(
                        scope=container,
                        target_fp=fp,
                        field_type=field_type,
                        attribute=attribute,
                        allow_multiple=False,
                    )
                    if healed is not None:
                        row_data[field_name] = healed.extracted_value
                        if field_name not in healed_fields:
                            mutation = MutationLog(
                                target_id=target.id,
                                field_name=field_name,
                                old_selector=selector,
                                new_selector=healed.new_selector,
                                confidence_score=healed.confidence_score,
                                reason=reason,
                            )
                            session.add(mutation)
                            mutations_created.append(mutation)
                            healed_fields.add(field_name)

                        updated_configs[field_name]["selector"] = healed.new_selector
                        updated_configs[field_name]["fingerprint"] = healed.fingerprint.model_dump()
                        target_dirty = True
                    else:
                        if required:
                            raise ExtractionError(
                                f"Field '{field_name}' failed ({reason}) and no candidate exceeded "
                                f"confidence threshold {self.realigner.confidence_threshold:.2f}."
                            )
                        row_data[field_name] = None

            record = ExtractedRecord(target_id=target.id, data=row_data)
            session.add(record)
            records_created.append(record)

        if target_dirty:
            target.field_configs = updated_configs
            flag_modified(target, "field_configs")
            target.updated_at = datetime.now(timezone.utc)

        await session.commit()
        for rec in records_created:
            await session.refresh(rec)
        for mut in mutations_created:
            await session.refresh(mut)

        return ScrapeRunResponse(
            target_id=target.id,
            records_extracted=len(records_created),
            mutations_healed=len(mutations_created),
            records=[ExtractedRecordResponse.model_validate(r) for r in records_created],
            mutations=[MutationLogResponse.model_validate(m) for m in mutations_created],
        )

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ScrapeTarget(Base):
    """Registered scrape target with field extraction rules, selectors, and DOM fingerprints."""

    __tablename__ = "scrape_targets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String(2048), nullable=False, index=True)
    use_js: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    item_selector: Mapped[str | None] = mapped_column(String(512), nullable=True)
    item_fingerprint: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    field_configs: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now, nullable=False
    )

    records: Mapped[list[ExtractedRecord]] = relationship(
        back_populates="target",
        cascade="all, delete-orphan",
        order_by="ExtractedRecord.scraped_at.desc()",
    )
    mutations: Mapped[list[MutationLog]] = relationship(
        back_populates="target",
        cascade="all, delete-orphan",
        order_by="MutationLog.detected_at.desc()",
    )


class ExtractedRecord(Base):
    """Normalized extracted data row associated with a scrape target."""

    __tablename__ = "extracted_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_id: Mapped[int] = mapped_column(
        ForeignKey("scrape_targets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    scraped_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False, index=True
    )

    target: Mapped[ScrapeTarget] = relationship(back_populates="records")


class MutationLog(Base):
    """Audit trail entry recorded whenever a broken selector is healed by the re-aligner."""

    __tablename__ = "mutation_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_id: Mapped[int] = mapped_column(
        ForeignKey("scrape_targets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    field_name: Mapped[str] = mapped_column(String(255), nullable=False)
    old_selector: Mapped[str] = mapped_column(String(512), nullable=False)
    new_selector: Mapped[str] = mapped_column(String(512), nullable=False)
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(String(128), nullable=False, default="selector_not_found")
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False, index=True
    )

    target: Mapped[ScrapeTarget] = relationship(back_populates="mutations")

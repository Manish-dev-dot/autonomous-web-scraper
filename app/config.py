from __future__ import annotations

import os
from pydantic import BaseModel, Field


class Settings(BaseModel):
    """Application configuration loaded from environment variables with sensible local defaults."""

    app_name: str = "Autonomous Web Scraper & Structure Re-Aligner"
    database_url: str = Field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./scraper.db")
    )
    max_concurrency: int = Field(
        default_factory=lambda: int(os.getenv("MAX_CONCURRENCY", "5"))
    )
    request_timeout: float = Field(
        default_factory=lambda: float(os.getenv("REQUEST_TIMEOUT", "15.0"))
    )
    max_retries: int = Field(
        default_factory=lambda: int(os.getenv("MAX_RETRIES", "3"))
    )
    retry_backoff_base: float = Field(
        default_factory=lambda: float(os.getenv("RETRY_BACKOFF_BASE", "0.5"))
    )
    realign_confidence_threshold: float = Field(
        default_factory=lambda: float(os.getenv("REALIGN_CONFIDENCE_THRESHOLD", "0.75"))
    )
    playwright_timeout_ms: int = Field(
        default_factory=lambda: int(os.getenv("PLAYWRIGHT_TIMEOUT_MS", "20000"))
    )
    min_html_length_for_js_fallback: int = Field(
        default_factory=lambda: int(os.getenv("MIN_HTML_LENGTH_FOR_JS_FALLBACK", "200"))
    )
    user_agent: str = Field(
        default_factory=lambda: os.getenv(
            "SCRAPER_USER_AGENT",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
        )
    )


settings = Settings()

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

import httpx
from bs4 import BeautifulSoup

from app.config import settings

logger = logging.getLogger(__name__)

_SPA_SHELL_MARKERS = (
    re.compile(r'<div[^>]+id=["\'](?:root|app|__next)["\'][^>]*>\s*</div>', re.IGNORECASE),
    re.compile(r"enable\s+javascript", re.IGNORECASE),
    re.compile(r"you\s+need\s+to\s+enable\s+javascript", re.IGNORECASE),
)


class FetchError(RuntimeError):
    """Raised when a URL cannot be fetched by either httpx or Playwright."""


@dataclass(slots=True)
class FetchResult:
    """Result payload returned by HybridFetcher."""

    url: str
    html: str
    status_code: int
    used_playwright: bool = False


class HybridFetcher:
    """Async HTTP fetcher with semaphore concurrency control, retry backoff, and Playwright fallback."""

    def __init__(
        self,
        max_concurrency: int | None = None,
        request_timeout: float | None = None,
        max_retries: int | None = None,
        retry_backoff_base: float | None = None,
        playwright_timeout_ms: int | None = None,
        min_html_length_for_js_fallback: int | None = None,
    ) -> None:
        self.max_concurrency = max_concurrency or settings.max_concurrency
        self.request_timeout = request_timeout or settings.request_timeout
        self.max_retries = max_retries or settings.max_retries
        self.retry_backoff_base = retry_backoff_base or settings.retry_backoff_base
        self.playwright_timeout_ms = playwright_timeout_ms or settings.playwright_timeout_ms
        self.min_html_length_for_js_fallback = (
            min_html_length_for_js_fallback or settings.min_html_length_for_js_fallback
        )
        self._semaphore = asyncio.Semaphore(self.max_concurrency)
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> HybridFetcher:
        await self._ensure_client()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.aclose()

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.request_timeout),
                follow_redirects=True,
                headers={
                    "User-Agent": settings.user_agent,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
        return self._client

    async def aclose(self) -> None:
        """Close the underlying httpx AsyncClient if open."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def fetch(self, url: str, use_js: bool = False) -> FetchResult:
        """Fetch HTML for the given URL, falling back to Playwright if dynamic rendering is needed."""
        async with self._semaphore:
            if use_js:
                html, status_code = await self._fetch_playwright(url)
                return FetchResult(url=url, html=html, status_code=status_code, used_playwright=True)

            html, status_code = await self._fetch_httpx(url)
            if self._needs_js_rendering(html):
                logger.info("Detected dynamic JS shell for %s; falling back to Playwright.", url)
                try:
                    rendered_html, pw_status = await self._fetch_playwright(url)
                    if rendered_html and len(self._extract_visible_text(rendered_html)) >= len(
                        self._extract_visible_text(html)
                    ):
                        return FetchResult(
                            url=url,
                            html=rendered_html,
                            status_code=pw_status,
                            used_playwright=True,
                        )
                except Exception as exc:
                    logger.warning("Playwright fallback failed for %s (%s); keeping httpx HTML.", url, exc)

            return FetchResult(url=url, html=html, status_code=status_code, used_playwright=False)

    async def _fetch_httpx(self, url: str) -> tuple[str, int]:
        client = await self._ensure_client()
        last_error: Exception | None = None

        for attempt in range(self.max_retries):
            try:
                response = await client.get(url)
                if response.status_code in {429, 500, 502, 503, 504} and attempt < self.max_retries - 1:
                    delay = self.retry_backoff_base * (2**attempt)
                    logger.warning(
                        "Transient status %s for %s; retrying in %.2fs",
                        response.status_code,
                        url,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                response.raise_for_status()
                return response.text, response.status_code
            except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                last_error = exc
                if attempt < self.max_retries - 1:
                    delay = self.retry_backoff_base * (2**attempt)
                    logger.warning("Fetch attempt %d failed for %s: %s", attempt + 1, url, exc)
                    await asyncio.sleep(delay)
                else:
                    break

        raise FetchError(f"Failed to fetch {url} via httpx after {self.max_retries} attempts: {last_error}")

    @staticmethod
    def _extract_visible_text(html: str) -> str:
        soup = BeautifulSoup(html, "lxml")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        return " ".join(soup.get_text(" ", strip=True).split())

    def _needs_js_rendering(self, html: str) -> bool:
        """Heuristic check to determine whether the fetched HTML is an unhydrated JS shell."""
        if not html or not html.strip():
            return True

        visible_text = self._extract_visible_text(html)

        if len(visible_text) < 40:
            return True

        if len(visible_text) < self.min_html_length_for_js_fallback:
            return any(pattern.search(html) for pattern in _SPA_SHELL_MARKERS)

        return False

    async def _fetch_playwright(self, url: str) -> tuple[str, int]:
        """Render a page using headless Chromium via Playwright."""
        try:
            from playwright.async_api import TimeoutError as PlaywrightTimeoutError
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise FetchError("Playwright is not installed in this environment.") from exc

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                context = await browser.new_context(user_agent=settings.user_agent)
                page = await context.new_page()
                status_code = 200
                try:
                    response = await page.goto(
                        url,
                        wait_until="networkidle",
                        timeout=self.playwright_timeout_ms,
                    )
                    if response is not None:
                        status_code = response.status
                except PlaywrightTimeoutError:
                    response = await page.goto(
                        url,
                        wait_until="domcontentloaded",
                        timeout=self.playwright_timeout_ms,
                    )
                    if response is not None:
                        status_code = response.status
                html = await page.content()
                return html, status_code
            finally:
                await browser.close()

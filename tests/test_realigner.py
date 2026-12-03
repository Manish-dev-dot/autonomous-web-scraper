from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import get_db, init_db
from app.fetcher import FetchResult, HybridFetcher
from app.main import app, get_fetcher

V1_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Acme Tech Catalog</title></head>
<body>
  <header class="site-header"><h1>Featured Hardware</h1></header>
  <main class="catalog-main">
    <div class="product-grid" role="list">
      <article class="product-card" data-component="product-tile" role="listitem">
        <h2 class="product-title" data-field="title" itemprop="name">Wireless Noise-Canceling Headphones</h2>
        <div class="product-meta">
          <span class="price-tag" data-testid="product-price" itemprop="price">$199.99</span>
          <span class="stock-count" data-testid="stock-qty">42</span>
        </div>
        <a class="product-link" data-testid="product-url" href="https://shop.example.com/products/headphones-101">View Product</a>
      </article>
      <article class="product-card" data-component="product-tile" role="listitem">
        <h2 class="product-title" data-field="title" itemprop="name">Mechanical Tactile Keyboard</h2>
        <div class="product-meta">
          <span class="price-tag" data-testid="product-price" itemprop="price">$129.50</span>
          <span class="stock-count" data-testid="stock-qty">18</span>
        </div>
        <a class="product-link" data-testid="product-url" href="https://shop.example.com/products/keyboard-202">View Product</a>
      </article>
    </div>
  </main>
</body>
</html>
"""

V2_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Acme Tech Catalog</title></head>
<body>
  <header class="top-navbar"><h1>Featured Hardware</h1></header>
  <main class="catalog-main">
    <div class="catalog-layout-v2" role="list">
      <div class="grid-cell-wrapper">
        <div class="tile-outer-frame">
          <section class="catalog-card-v2" data-component="product-tile" role="listitem">
            <div class="title-wrapper">
              <h2 class="catalog-item-heading" data-field="title" itemprop="name">Wireless Noise-Canceling Headphones</h2>
            </div>
            <div class="pricing-and-inventory-row">
              <div class="pricing-box">
                <span class="pricing-amount-v2" data-testid="product-price" itemprop="price">$199.99</span>
              </div>
              <div class="inventory-box">
                <span class="inventory-badge-v2" data-testid="stock-qty">42</span>
              </div>
            </div>
            <div class="cta-container">
              <a class="cta-details-link" data-testid="product-url" href="https://shop.example.com/products/headphones-101">View Product</a>
            </div>
          </section>
        </div>
      </div>
      <div class="grid-cell-wrapper">
        <div class="tile-outer-frame">
          <section class="catalog-card-v2" data-component="product-tile" role="listitem">
            <div class="title-wrapper">
              <h2 class="catalog-item-heading" data-field="title" itemprop="name">Mechanical Tactile Keyboard</h2>
            </div>
            <div class="pricing-and-inventory-row">
              <div class="pricing-box">
                <span class="pricing-amount-v2" data-testid="product-price" itemprop="price">$129.50</span>
              </div>
              <div class="inventory-box">
                <span class="inventory-badge-v2" data-testid="stock-qty">18</span>
              </div>
            </div>
            <div class="cta-container">
              <a class="cta-details-link" data-testid="product-url" href="https://shop.example.com/products/keyboard-202">View Product</a>
            </div>
          </section>
        </div>
      </div>
    </div>
  </main>
</body>
</html>
"""


class FakeFetcher(HybridFetcher):
    """In-memory fetcher serving swappable HTML snapshots without network calls."""

    def __init__(self, initial_html: str) -> None:
        super().__init__()
        self.current_html = initial_html

    async def fetch(self, url: str, use_js: bool = False) -> FetchResult:
        return FetchResult(url=url, html=self.current_html, status_code=200, used_playwright=use_js)


@pytest_asyncio.fixture
async def test_env(tmp_path: Path) -> AsyncGenerator[tuple[httpx.AsyncClient, FakeFetcher], None]:
    db_file = tmp_path / "test_scraper.db"
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", future=True)
    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    await init_db(test_engine)

    fake_fetcher = FakeFetcher(V1_HTML)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    def override_get_fetcher() -> HybridFetcher:
        return fake_fetcher

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_fetcher] = override_get_fetcher

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client, fake_fetcher

    app.dependency_overrides.clear()
    await test_engine.dispose()


@pytest.mark.asyncio
async def test_autonomous_structure_realignment_v1_to_v2(
    test_env: tuple[httpx.AsyncClient, FakeFetcher],
) -> None:
    """Verify broken selectors on refactored V2_HTML auto-heal >0.75 confidence and yield identical data."""
    client, fake_fetcher = test_env

    # 1. Register target on V1_HTML to capture baseline selectors and DOM fingerprints
    create_payload = {
        "url": "https://shop.example.com/catalog",
        "use_js": False,
        "item_selector": ".product-card",
        "fields": {
            "title": {"selector": ".product-title", "field_type": "string"},
            "price": {"selector": ".price-tag", "field_type": "price"},
            "stock": {"selector": ".stock-count", "field_type": "integer"},
            "product_url": {"selector": ".product-link", "field_type": "url", "attribute": "href"},
        },
    }
    res_create = await client.post("/targets", json=create_payload)
    assert res_create.status_code == 201, res_create.text
    target_id = res_create.json()["id"]

    # 2. Baseline scrape on V1_HTML (zero mutations)
    res_v1 = await client.post(f"/scrape/{target_id}")
    assert res_v1.status_code == 200, res_v1.text
    v1_body = res_v1.json()
    assert v1_body["mutations_healed"] == 0
    assert v1_body["records_extracted"] == 2
    v1_rows = [rec["data"] for rec in v1_body["records"]]

    # 3. Switch page to refactored V2_HTML (changed class names + added wrapper divs)
    fake_fetcher.current_html = V2_HTML
    res_v2 = await client.post(f"/scrape/{target_id}")
    assert res_v2.status_code == 200, res_v2.text
    v2_body = res_v2.json()

    # Container + all 4 fields had broken CSS class selectors and should all be healed
    assert v2_body["mutations_healed"] == 5
    assert v2_body["records_extracted"] == 2
    v2_rows = [rec["data"] for rec in v2_body["records"]]

    # Normalized data extracted from V2_HTML must exactly match V1_HTML
    assert v2_rows == v1_rows
    assert v2_rows == [
        {
            "title": "Wireless Noise-Canceling Headphones",
            "price": 199.99,
            "stock": 42,
            "product_url": "https://shop.example.com/products/headphones-101",
        },
        {
            "title": "Mechanical Tactile Keyboard",
            "price": 129.5,
            "stock": 18,
            "product_url": "https://shop.example.com/products/keyboard-202",
        },
    ]

    # 4. Verify mutation logs persisted with >0.75 confidence
    res_mutations = await client.get(f"/mutations/{target_id}")
    assert res_mutations.status_code == 200
    mutations = res_mutations.json()
    assert len(mutations) == 5
    healed_fields = {m["field_name"] for m in mutations}
    assert healed_fields == {"__item_container__", "title", "price", "stock", "product_url"}
    for mut in mutations:
        assert mut["confidence_score"] > 0.75
        assert mut["old_selector"] != mut["new_selector"]

    # 5. Subsequent scrape on V2_HTML should reuse healed selectors with 0 new mutations
    res_v2_repeat = await client.post(f"/scrape/{target_id}")
    assert res_v2_repeat.status_code == 200
    assert res_v2_repeat.json()["mutations_healed"] == 0
    assert [r["data"] for r in res_v2_repeat.json()["records"]] == v1_rows

    # 6. Verify records endpoint returns all 6 accumulated normalized rows
    res_records = await client.get(f"/records/{target_id}")
    assert res_records.status_code == 200
    assert len(res_records.json()) == 6


@pytest.mark.asyncio
async def test_pydantic_validation_failure_triggers_realignment(
    test_env: tuple[httpx.AsyncClient, FakeFetcher],
) -> None:
    """Verify realignment triggers when a selector still matches a node but fails Pydantic type validation."""
    client, fake_fetcher = test_env

    html_before = """
    <html><body>
      <div class="item-box">
        <span class="metric" data-testid="item-stock">25</span>
      </div>
    </body></html>
    """
    html_after = """
    <html><body>
      <div class="item-box">
        <span class="metric">In Stock</span>
        <div class="qty-wrap">
          <span class="qty-value" data-testid="item-stock">25</span>
        </div>
      </div>
    </body></html>
    """
    fake_fetcher.current_html = html_before

    res_create = await client.post(
        "/targets",
        json={
            "url": "https://shop.example.com/single-item",
            "fields": {"stock": {"selector": ".metric", "field_type": "integer"}},
        },
    )
    assert res_create.status_code == 201
    target_id = res_create.json()["id"]

    fake_fetcher.current_html = html_after
    res_scrape = await client.post(f"/scrape/{target_id}")
    assert res_scrape.status_code == 200
    body = res_scrape.json()
    assert body["mutations_healed"] == 1
    assert body["records"][0]["data"] == {"stock": 25}
    assert body["mutations"][0]["reason"] == "validation_failed"
    assert body["mutations"][0]["confidence_score"] > 0.75


@pytest.mark.asyncio
async def test_hybrid_fetcher_retry_and_js_fallback() -> None:
    """Verify HybridFetcher retries transient 503s and falls back to Playwright for SPA shells."""
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(
            200,
            text='<html><body><div id="root"></div><noscript>Enable JavaScript</noscript></body></html>',
        )

    fetcher = HybridFetcher(max_retries=2, retry_backoff_base=0.01)
    fetcher._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def fake_playwright(url: str) -> tuple[str, int]:
        return "<html><body><main><h1>Hydrated Product</h1></main></body></html>", 200

    fetcher._fetch_playwright = fake_playwright  # type: ignore[method-assign]

    try:
        result = await fetcher.fetch("https://spa.example.com/catalog", use_js=False)
        assert attempts == 2
        assert result.used_playwright is True
        assert "Hydrated Product" in result.html
    finally:
        await fetcher.aclose()


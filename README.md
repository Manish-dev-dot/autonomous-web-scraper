# Autonomous Web Scraper & Structure Re-Aligner (v0.1)

A zero-cost, self-healing web scraping service built with **Python 3.11+**, **FastAPI**, **httpx**, **Playwright**, **BeautifulSoup4 / lxml**, **rapidfuzz**, **Pydantic v2**, and **SQLite (SQLAlchemy async + aiosqlite)**.

When a website changes its frontend markup (renamed CSS classes, added wrapper `<div>`s, or shifted elements), the scraper detects broken selectors or Pydantic validation failures, scans the DOM using structural + attribute + content fingerprints, heals the CSS selector when confidence exceeds the configured threshold (`0.75` by default), logs the mutation, and persists normalized records.

---

## Features

- **Hybrid Async Fetcher (`app/fetcher.py`)**: Fast async fetching via `httpx.AsyncClient` with `asyncio.Semaphore` concurrency control, exponential retry backoff, and automatic headless **Playwright** fallback when an unhydrated SPA/JS shell is detected (or when `use_js: true` is set).
- **DOM Fingerprinting (`app/fingerprinter.py`)**: Captures tag name, class tokens, non-volatile attributes (`data-*`, `role`, `aria-*`, `itemprop`, etc.), 3-level ancestor tag path, sibling tag context, and content pattern/length signatures (`price`, `integer`, `float`, `date`, `url`, `email`, `text`).
- **Adaptive Structure Re-Aligner (`app/realigner.py`)**: Scores candidate elements using `rapidfuzz` attribute similarity, ordered ancestor Longest Common Subsequence + sibling context, and content signature matching, then synthesizes a resilient CSS selector.
- **Pydantic v2 Validation & Normalization (`app/schemas.py`)**: Validates and normalizes `string`, `price`, `integer`, `float`, `date`, `url`, and `boolean` values before saving.
- **Relational Persistence (`app/models.py`, `app/database.py`)**: Stores `ScrapeTarget`, `ExtractedRecord`, and `MutationLog` tables in SQLite (`sqlite+aiosqlite:///./scraper.db`).

---

## Project Structure

```text
app/
├── __init__.py
├── main.py           # FastAPI application and HTTP endpoints
├── config.py         # Environment-based configuration settings
├── database.py       # Async SQLAlchemy engine, session factory, DB init
├── models.py         # ScrapeTarget, ExtractedRecord, and MutationLog ORM models
├── schemas.py        # Pydantic v2 request/response models & field normalizers
├── fetcher.py        # Hybrid httpx + Playwright async fetcher
├── fingerprinter.py  # DOM element structural & content signature extractor
├── realigner.py      # Similarity scorer, candidate scanner, CSS selector synthesizer
└── pipeline.py       # Target initialization, extraction, & auto-healing orchestration
tests/
└── test_realigner.py # Automated V1 -> V2 proof-of-healing & fetcher tests
requirements.txt
```

---

## Quick Start

### 1. Clone & Install

```bash
git clone https://github.com/Manish-dev-dot/autonomous-web-scraper.git
cd autonomous-web-scraper

python -m venv .venv
```

Activate the virtual environment:

- **Windows (PowerShell)**:
  ```powershell
  .\.venv\Scripts\Activate.ps1
  ```
- **macOS / Linux**:
  ```bash
  source .venv/bin/activate
  ```

Install dependencies:

```bash
pip install -r requirements.txt
```

*(Optional, required only if scraping JavaScript-rendered pages with Playwright)*:

```bash
playwright install chromium
```

### 2. Run the API Server

```bash
uvicorn app.main:app --reload
```

Interactive Swagger docs will be available at **http://127.0.0.1:8000/docs**.

---

## How to Use the Scraper

### Step 1: Add a Scrape Target (`POST /targets`)

Registering a target fetches the page immediately, validates your initial selectors and field types, and saves a DOM fingerprint for every field (and for `item_selector`, if provided).

#### Example A: Multi-Item Listing Page (Product Catalog)

Use `item_selector` when a page contains multiple repeating cards/rows. Each field selector is evaluated relative to each matched container.

```bash
curl -X POST http://127.0.0.1:8000/targets \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://example.com/catalog",
    "use_js": false,
    "item_selector": ".product-card",
    "fields": {
      "title": {
        "selector": ".product-title",
        "field_type": "string"
      },
      "price": {
        "selector": ".price-tag",
        "field_type": "price"
      },
      "stock": {
        "selector": ".stock-count",
        "field_type": "integer"
      },
      "product_url": {
        "selector": ".product-link",
        "field_type": "url",
        "attribute": "href"
      }
    }
  }'
```

#### Example B: Single-Entity Page (e.g., Article or Product Detail)

Omit `item_selector` to extract one record from the full page:

```bash
curl -X POST http://127.0.0.1:8000/targets \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://example.com/products/widget-1",
    "use_js": false,
    "fields": {
      "title": { "selector": "h1.title", "field_type": "string" },
      "price": { "selector": "[data-testid=\"price\"]", "field_type": "price" },
      "in_stock": { "selector": ".availability", "field_type": "boolean", "required": false }
    }
  }'
```

**PowerShell example:**

```powershell
$body = @{
  url = "https://example.com/products/widget-1"
  use_js = $false
  fields = @{
    title = @{ selector = "h1.title"; field_type = "string" }
    price = @{ selector = ".price"; field_type = "price" }
  }
} | ConvertTo-Json -Depth 4

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/targets" -ContentType "application/json" -Body $body
```

#### Field Configuration Reference

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `selector` | `string` | *(required)* | Initial CSS selector to locate the element. |
| `field_type` | `string` | `"string"` | Expected type & normalizer: `"string"`, `"price"`, `"integer"`, `"float"`, `"date"`, `"url"`, or `"boolean"`. |
| `attribute` | `string \| null` | `null` | HTML attribute to extract (e.g., `"href"`, `"src"`, `"content"`). Extracts inner text when `null`. |
| `required` | `boolean` | `true` | If `true`, failure to extract and heal raises HTTP `422`. If `false`, stores `null`. |
| `use_js` | `boolean` | `false` | Forces headless Playwright rendering instead of `httpx` first. |

---

### Step 2: Run a Scrape & Auto-Realignment (`POST /scrape/{target_id}`)

Trigger extraction for target `1`:

```bash
curl -X POST http://127.0.0.1:8000/scrape/1
```

If any selector returns no element or extracts data failing its Pydantic `field_type` check:
1. `StructureRealigner` scans DOM candidates and scores them against the stored fingerprint.
2. If the best match scores `>= 0.75` (configurable), it extracts the value, synthesizes a new CSS selector, updates `ScrapeTarget` in SQLite, and records a `MutationLog` entry.
3. Subsequent scrapes reuse the healed selector with zero extra mutations.

---

### Step 3: Retrieve Extracted Records (`GET /records/{target_id}`)

```bash
curl http://127.0.0.1:8000/records/1
```

Returns normalized JSON rows with timestamps (`scraped_at`).

---

### Step 4: Inspect Healed Layout Mutations (`GET /mutations/{target_id}`)

```bash
curl http://127.0.0.1:8000/mutations/1
```

Returns the audit history of `field_name`, `old_selector`, `new_selector`, `confidence_score`, `reason` (`selector_not_found` or `validation_failed`), and `detected_at`.

---

### Health Check (`GET /health`)

```bash
curl http://127.0.0.1:8000/health
```

---

## Configuration (Environment Variables)

All settings in `app/config.py` can be overridden with environment variables:

| Variable | Default | Description |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite+aiosqlite:///./scraper.db` | Async SQLAlchemy connection string |
| `MAX_CONCURRENCY` | `5` | `asyncio.Semaphore` limit for concurrent fetches |
| `REQUEST_TIMEOUT` | `15.0` | HTTP request timeout in seconds |
| `MAX_RETRIES` | `3` | Retry attempts for transient `httpx` errors / `429`/`5xx` |
| `RETRY_BACKOFF_BASE` | `0.5` | Base seconds for exponential retry backoff |
| `REALIGN_CONFIDENCE_THRESHOLD` | `0.75` | Minimum similarity score (`0.0`–`1.0`) required to heal a selector |
| `PLAYWRIGHT_TIMEOUT_MS` | `20000` | Playwright page navigation timeout in milliseconds |
| `MIN_HTML_LENGTH_FOR_JS_FALLBACK` | `200` | Visible text threshold used with SPA shell markers to auto-trigger Playwright |
| `SCRAPER_USER_AGENT` | Chrome UA | User-Agent header sent by `httpx` and Playwright |

---

## Running Tests

Run the automated proof-of-healing and fetcher test suite:

```bash
pytest -v
```

`tests/test_realigner.py` verifies:
1. Initializing a target on `V1_HTML` and scraping `V2_HTML` after a frontend refactor (renamed CSS classes + added wrapper `<div>`s) heals broken container and field selectors with `> 0.75` confidence, logs all mutations, and produces identical normalized output.
2. When a selector still resolves to a DOM node whose content no longer passes Pydantic validation, realignment triggers (`reason="validation_failed"`) and heals onto the correct element.
3. `HybridFetcher` retries transient HTTP `503` responses with backoff and falls back to Playwright when an SPA shell is returned.

---

## Forking & Contributing (Pull Requests Welcome!)

This repository is licensed under the [MIT License](LICENSE). **You are encouraged to fork this repository, experiment, build on top of it, and submit Pull Requests!**

1. Click **Fork** on GitHub.
2. Create a branch (`git checkout -b feat/my-feature`).
3. Make your changes and verify `pytest -v` passes.
4. Open a **Pull Request** against `main`.

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines and contribution ideas.

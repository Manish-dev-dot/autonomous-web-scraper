# Contributing to Autonomous Web Scraper & Structure Re-Aligner

Thank you for your interest in contributing! **Forks, bug reports, feature ideas, and pull requests are warmly welcomed and encouraged.**

## How to Contribute

1. **Fork the repository** on GitHub and clone your fork locally:
   ```bash
   git clone https://github.com/Manish-dev-dot/autonomous-web-scraper.git
   cd autonomous-web-scraper
   ```
2. **Create a feature branch** from `main`:
   ```bash
   git checkout -b feat/your-improvement
   ```
3. **Set up your local environment**:
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\Activate.ps1
   # macOS/Linux:
   # source .venv/bin/activate
   pip install -r requirements.txt
   ```
4. **Make your changes** keeping code modular, type-annotated, and free of paid external API dependencies.
5. **Run the test suite** before opening a PR:
   ```bash
   pytest -v
   ```
6. **Commit and push** to your fork, then open a **Pull Request** against `main` describing what changed and why.

## Ideas for Contributions
- Additional field normalizers/validators in `app/schemas.py`
- Improved DOM similarity heuristics or selector synthesis strategies in `app/realigner.py`
- Scheduled/recurring scrape jobs or webhook notifications on layout mutations
- Export endpoints (CSV / JSONL / Parquet)
- More real-world HTML mutation test fixtures in `tests/`

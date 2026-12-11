# Agent 2 — Website Intelligence Agent

Local-first intelligence enrichment platform that reads exhibitor records from Agent 1 (`exhibitor_scraper`, strictly read-only), crawls official company websites under SSRF/robots.txt safeguards (HTTP-first with selective Playwright fallback), extracts structured multi-page company intelligence, and persists dossiers into `website_intel`.

---

## Quick Start (Windows — Double-Click)

### 1. Clone the Repository
```bash
git clone https://github.com/basheer1236/Web_intelligence.git
cd Web_intelligence
```

### 2. Add `.env` File
Place the shared `.env` file directly inside the `Web_intelligence\` root folder (see `.env.example` for expected variables such as `DATABASE_URL` / PostgreSQL credentials).
> **Note (Windows):** Make sure the file is named `.env` and not `.env.txt`.

### 3. One-Time Setup
Double-click **`setup.bat`**:
- Checks for Python (**3.10+** on `PATH`).
- Creates the local virtual environment (`.venv`).
- Installs all dependencies from `requirements.txt` (including `fastapi`, `uvicorn`, `psycopg[binary]`, `scrapling`, `playwright`).
- Installs Playwright Chromium browser binaries (`playwright install chromium`).
- Prompts to press any key to launch the dashboard automatically (or you can close it and use `run.bat`).

### 4. Run Application
Double-click **`run.bat`**:
- Uses the `.venv` virtual environment.
- Starts the FastAPI dashboard & REST API on `http://127.0.0.1:8000`.
- Automatically opens the dashboard in your default browser.

---

## Manual Installation (Cross-Platform)

```bash
git clone https://github.com/basheer1236/Web_intelligence.git
cd Web_intelligence

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install chromium

# Launch the Dashboard & REST API (binds strictly to 127.0.0.1:8000)
python -m app.main dashboard --host 127.0.0.1 --port 8000
```

---

## Local-Only Deployment Model

- **Intended for local single-user machine operation only.**
- **Loopback Binding:** The dashboard and API server bind strictly to `127.0.0.1:8000` (`0.0.0.0` binding is blocked).
- **No Login or API Key Required:** The dashboard UI and local APIs are directly accessible at `http://127.0.0.1:8000`.
- **Database Schema:** Reads Agent 1's `exhibitor_scraper` schema read-only and persists enriched profiles to `website_intel`. See [DEPLOYMENT.md](DEPLOYMENT.md) for environment variables and database setup.

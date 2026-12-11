# Agent 2 — Deployment & Operations Guide

## Prerequisites
- Python 3.11+
- PostgreSQL 15+ with `exhibitor_scraper` (Agent 1, read-only) and `website_intel` (Agent 2) schemas.

## Environment Variables
Copy `.env.example` to `.env` and configure:
- `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` (or `DATABASE_URL`)
- `POSTGRES_MIN_CONN=1`, `POSTGRES_MAX_CONN=10` (keep `POSTGRES_MAX_CONN >= AGENT2_BATCH_WORKERS + 4`)
- `AGENT2_BATCH_WORKERS=3` (configurable; benchmark 3/5/8 before raising in production)
- `AGENT2_DASHBOARD_WORKERS=4`
- `AGENT2_MAX_REQUEST_RETRIES=2`, `AGENT2_RETRY_BACKOFF_SECONDS=0.5`
- `POLITE_DELAY_SECONDS=0.5`

## Running the Dashboard & API (Local Machine Only)
Agent 2 is designed strictly for local single-user operation. No login or API key is required, and remote network access is not supported.
```bash
python -m app.main dashboard --host 127.0.0.1 --port 8000
# or directly:
uvicorn app.api.app:app --host 127.0.0.1 --port 8000
```
The server binds to `127.0.0.1` (loopback only; `0.0.0.0` is blocked by the CLI) and serves the frontend and API from the same origin without CORS or authentication middleware.

## Health & Startup Diagnostics
- `GET /health` checks live PostgreSQL connectivity (`200 healthy` when connected, `503 degraded` when unreachable).
- On startup, `lifespan()` logs pool/worker configuration and automatically sweeps expired `RUNNING` job leases (`recover_expired_running_jobs`) so crashed runs do not remain stuck in the live progress bar.

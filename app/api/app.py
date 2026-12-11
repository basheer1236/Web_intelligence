"""
app/api/app.py
FastAPI application factory for the Agent 2 Interactive Control Dashboard.
Configures CORS, API routers, static file mounting, and exception handling.
"""

from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.config import get_db_settings, get_enrichment_settings
from app.db.connection import get_db_manager
from app.db.repository_writer import IntelRepositoryWriter

logger = logging.getLogger("website_intel.api")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan context for startup and graceful shutdown."""
    logger.info("Initializing Agent 2 Control Dashboard API...")
    settings = get_db_settings()
    enrichment_settings = get_enrichment_settings()
    logger.info(
        "Database target: %s:%s/%s (pool=%d..%d, batch_workers=%d, dashboard_workers=%d)",
        settings.host,
        settings.port,
        settings.database,
        settings.min_pool_size,
        settings.max_pool_size,
        enrichment_settings.batch_max_workers,
        enrichment_settings.dashboard_max_workers,
    )
    if settings.enabled:
        try:
            ok, msg = get_db_manager().ping()
            if ok:
                recovered = IntelRepositoryWriter().recover_expired_running_jobs()
                logger.info("Startup DB check passed; stale RUNNING jobs recovered=%d", recovered)
            else:
                logger.warning("Startup DB connectivity check failed: %s", msg)
        except Exception as exc:
            logger.warning("Startup diagnostics encountered error: %s", exc)
    yield
    logger.info("Shutting down Agent 2 Control Dashboard API...")


def create_app() -> FastAPI:
    """Factory creating and configuring the FastAPI instance."""
    app = FastAPI(
        title="Agent 2 — Website Intelligence Control Dashboard",
        description="Operational UI and API for autonomous website intelligence enrichment.",
        version="4.4.5.0",
        lifespan=lifespan,
    )

    # Include REST API
    app.include_router(api_router)

    # Serve static UI files if directory exists
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def root():
            index_path = STATIC_DIR / "index.html"
            if index_path.exists():
                return FileResponse(str(index_path))
            return {"message": "Agent 2 Dashboard API active. UI index.html not found."}

    @app.get("/health", tags=["system"])
    async def health_check():
        db_settings = get_db_settings()
        if not db_settings.enabled:
            return {
                "status": "healthy",
                "service": "agent2-dashboard-api",
                "database": "disabled",
                "version": "4.4.5.0",
            }
        ok, _msg = get_db_manager().ping()
        payload = {
            "status": "healthy" if ok else "degraded",
            "service": "agent2-dashboard-api",
            "database": "connected" if ok else "disconnected",
            "detail": "Database connectivity check failed." if not ok else None,
            "version": "4.4.5.0",
        }
        return JSONResponse(status_code=200 if ok else 503, content=payload)

    return app


# Module-level instance for uvicorn running `app.api.app:app`
app = create_app()

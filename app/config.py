"""
app/config.py
Configuration loader for Agent 2 (Website Intelligence Agent) using Pydantic.
Manages distinct runtime vs. migration database credentials, schema ownership,
and enrichment execution parameters.
"""

import os
from enum import Enum
from typing import Optional
from pathlib import Path
from dotenv import load_dotenv
from pydantic import BaseModel, Field

# Load environment variables from .env file (robust path resolution)
_env_path = Path(__file__).resolve().parent.parent / ".env"
if _env_path.exists():
    load_dotenv(dotenv_path=_env_path)
else:
    load_dotenv()


class FailurePolicy(str, Enum):
    """Database failure policy."""
    LENIENT = "lenient"  # Logs error and continues; never crashes application if DB is unavailable
    STRICT = "strict"    # Raises exception immediately on database failure


class DatabaseRole(str, Enum):
    """PostgreSQL connection role."""
    RUNTIME = "runtime"      # Least-privilege: Read-only on exhibitor_scraper, DML only on website_intel
    MIGRATION = "migration"  # DDL role: Owns website_intel schema, manages migrations
    ADMIN = "admin"          # Administrative role for cross-schema cascade deletions


class DatabaseSettings(BaseModel):
    """Database connectivity and role configuration."""
    enabled: bool = Field(
        default_factory=lambda: os.getenv("ENABLE_DB_PERSISTENCE", "true").lower() in ("true", "1", "yes")
    )
    database_url: Optional[str] = Field(
        default_factory=lambda: os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
    )
    admin_database_url: Optional[str] = Field(
        default_factory=lambda: os.getenv("ADMIN_DATABASE_URL") or os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
    )
    host: str = Field(default_factory=lambda: os.getenv("POSTGRES_HOST", "localhost"))
    port: int = Field(default_factory=lambda: int(os.getenv("POSTGRES_PORT", "5432")))
    database: str = Field(default_factory=lambda: os.getenv("POSTGRES_DB", "exhibitor_db"))

    # Runtime user (least privilege)
    user: str = Field(default_factory=lambda: os.getenv("POSTGRES_USER", "website_intel_app"))
    password: str = Field(default_factory=lambda: os.getenv("POSTGRES_PASSWORD", "website_intel_app_password"))

    # Migration user (DDL owner)
    migration_user: str = Field(
        default_factory=lambda: os.getenv("MIGRATION_POSTGRES_USER", "website_intel_migration")
    )
    migration_password: str = Field(
        default_factory=lambda: os.getenv("MIGRATION_POSTGRES_PASSWORD", "website_intel_migration_password")
    )

    # Schema configuration
    readonly_schema: str = Field(
        default_factory=lambda: os.getenv("READONLY_EXHIBITOR_SCHEMA", "exhibitor_scraper")
    )
    website_intel_schema: str = Field(
        default_factory=lambda: os.getenv("WEBSITE_INTEL_SCHEMA", "website_intel")
    )

    sslmode: str = Field(default_factory=lambda: os.getenv("POSTGRES_SSLMODE", "prefer"))
    min_pool_size: int = Field(default_factory=lambda: int(os.getenv("POSTGRES_MIN_CONN", "1")))
    max_pool_size: int = Field(default_factory=lambda: int(os.getenv("POSTGRES_MAX_CONN", "10")))
    connect_timeout: float = Field(default_factory=lambda: float(os.getenv("POSTGRES_CONNECT_TIMEOUT", "5.0")))
    failure_policy: FailurePolicy = Field(
        default_factory=lambda: FailurePolicy(os.getenv("DB_FAILURE_POLICY", "lenient").lower())
    )

    def get_conninfo(self, role: DatabaseRole = DatabaseRole.RUNTIME) -> str:
        """
        Constructs a libpq connection string for the specified role.
        Separates runtime credentials from migration and admin credentials.
        """
        if role == DatabaseRole.ADMIN and self.admin_database_url:
            return self.admin_database_url.strip()

        if self.database_url and role == DatabaseRole.RUNTIME:
            return self.database_url.strip()

        u = self.migration_user if role == DatabaseRole.MIGRATION else self.user
        p = self.migration_password if role == DatabaseRole.MIGRATION else self.password

        auth = f"user={u}"
        if p:
            auth += f" password={p}"

        return (
            f"host={self.host} port={self.port} dbname={self.database} "
            f"{auth} sslmode={self.sslmode} connect_timeout={int(self.connect_timeout)}"
        )


class EnrichmentSettings(BaseModel):
    """Enrichment runtime operational thresholds and constraints."""
    polite_delay_seconds: float = Field(
        default_factory=lambda: float(os.getenv("POLITE_DELAY_SECONDS", os.getenv("CRAWL_POLITE_DELAY_SECONDS", "0.5"))),
        ge=0.0,
        le=30.0,
        description="Minimum politeness delay in seconds between consecutive requests to the same origin",
    )
    enrichment_ttl_days: int = Field(
        default_factory=lambda: int(os.getenv("ENRICHMENT_TTL_DAYS", "30"))
    )
    max_crawl_pages_per_domain: int = Field(
        default_factory=lambda: int(os.getenv("MAX_CRAWL_PAGES_PER_DOMAIN", "10"))
    )
    crawl_timeout_seconds: float = Field(
        default_factory=lambda: float(os.getenv("CRAWL_TIMEOUT_SECONDS", "45.0"))
    )
    page_connect_timeout_seconds: float = Field(
        default_factory=lambda: float(os.getenv("PAGE_CONNECT_TIMEOUT_SECONDS", "3.0"))
    )
    page_read_timeout_seconds: float = Field(
        default_factory=lambda: float(os.getenv("PAGE_READ_TIMEOUT_SECONDS", "7.0"))
    )
    max_page_body_bytes: int = Field(
        default_factory=lambda: int(os.getenv("MAX_PAGE_BODY_BYTES", str(5 * 1024 * 1024)))
    )
    batch_max_workers: int = Field(
        default_factory=lambda: int(os.getenv("AGENT2_BATCH_WORKERS", "3")),
        ge=1,
        le=16,
        description="Bounded worker concurrency for batch website enrichment",
    )
    dashboard_max_workers: int = Field(
        default_factory=lambda: int(os.getenv("AGENT2_DASHBOARD_WORKERS", "4")),
        ge=1,
        le=16,
        description="Worker pool size for dashboard API background tasks",
    )
    max_request_retries: int = Field(
        default_factory=lambda: int(os.getenv("AGENT2_MAX_REQUEST_RETRIES", "2")),
        ge=0,
        le=5,
        description="Maximum bounded retries for transient HTTP/network failures",
    )
    retry_backoff_base_seconds: float = Field(
        default_factory=lambda: float(os.getenv("AGENT2_RETRY_BACKOFF_SECONDS", "0.5")),
        ge=0.0,
        le=10.0,
        description="Base delay in seconds for exponential backoff with jitter",
    )
    playwright_fallback_enabled: bool = Field(
        default_factory=lambda: os.getenv("AGENT2_PLAYWRIGHT_ENABLED", "true").strip().lower() in ("true", "1", "yes"),
        description="Enable selective Playwright fallback when HTTP extraction yields an empty JS shell",
    )
    browser_max_concurrency: int = Field(
        default_factory=lambda: int(os.getenv("AGENT2_BROWSER_MAX_CONCURRENCY", "2")),
        ge=1,
        le=4,
        description="Independent concurrency ceiling for Playwright browser contexts",
    )
    browser_navigation_timeout_ms: int = Field(
        default_factory=lambda: int(os.getenv("AGENT2_BROWSER_NAV_TIMEOUT_MS", "12000")),
        ge=2000,
        le=30000,
        description="Playwright page navigation timeout in milliseconds",
    )
    browser_render_wait_ms: int = Field(
        default_factory=lambda: int(os.getenv("AGENT2_BROWSER_RENDER_WAIT_MS", "1500")),
        ge=250,
        le=10000,
        description="Bounded post-DOMContentLoaded wait for JS hydration in milliseconds",
    )
    browser_max_pages_per_exhibitor: int = Field(
        default_factory=lambda: int(os.getenv("AGENT2_BROWSER_MAX_PAGES", "2")),
        ge=1,
        le=5,
        description="Maximum pages rendered via Playwright per exhibitor",
    )
    browser_max_total_duration_seconds: float = Field(
        default_factory=lambda: float(os.getenv("AGENT2_BROWSER_MAX_DURATION_SECONDS", "20.0")),
        ge=5.0,
        le=60.0,
        description="Total browser fallback budget per exhibitor in seconds",
    )


def get_db_settings() -> DatabaseSettings:
    """Returns fresh database configuration from environment."""
    return DatabaseSettings()


def get_enrichment_settings() -> EnrichmentSettings:
    """Returns fresh enrichment configuration from environment."""
    return EnrichmentSettings()

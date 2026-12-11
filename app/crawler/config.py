"""
app/crawler/config.py
Configuration and operational limits for the bounded website crawler.
All limits are centrally enforced and start with conservative defaults.
"""

import os
from typing import Tuple
from pydantic import BaseModel, Field


class RobotsPolicy(BaseModel):
    """
    Milestone 4.4.5.1 Phase A: Configurable, status-aware robots.txt policy.
    Implements RFC 9309 compliant failure semantics with application-level policy control.
    """
    respect_robots_txt: bool = Field(
        default_factory=lambda: os.getenv("ROBOTS_RESPECT", os.getenv("CRAWLER_RESPECT_ROBOTS_TXT", "true")).lower() in ("true", "1", "yes"),
        description="Whether robots.txt checking is active (enabled by default)",
    )
    allow_on_4xx: bool = Field(
        default_factory=lambda: os.getenv("ROBOTS_ALLOW_4XX", "true").lower() in ("true", "1", "yes"),
        description="Whether HTTP 4xx responses (e.g. 404, 406) other than 401/403 are treated as unavailable under RFC 9309 and permit crawling",
    )
    deny_on_401: bool = Field(
        default_factory=lambda: os.getenv("ROBOTS_DENY_401", "true").lower() in ("true", "1", "yes"),
        description="Conservative policy: deny crawling when robots.txt returns HTTP 401 Unauthorized",
    )
    deny_on_403: bool = Field(
        default_factory=lambda: os.getenv("ROBOTS_DENY_403", "true").lower() in ("true", "1", "yes"),
        description="Conservative policy: deny crawling when robots.txt returns HTTP 403 Forbidden",
    )
    deny_on_5xx: bool = Field(
        default_factory=lambda: os.getenv("ROBOTS_DENY_5XX", "true").lower() in ("true", "1", "yes"),
        description="Conservative policy: fail-closed when robots.txt returns HTTP 5xx server error",
    )
    deny_on_timeout: bool = Field(
        default_factory=lambda: os.getenv("ROBOTS_DENY_TIMEOUT", "true").lower() in ("true", "1", "yes"),
        description="Conservative policy: fail-closed on DNS failure, connection failure, or timeout",
    )
    cache_ttl_seconds: float = Field(
        default_factory=lambda: float(os.getenv("ROBOTS_CACHE_TTL_SECONDS", "3600.0")),
        ge=0.0,
        description="TTL in seconds for cached robots evaluation decisions",
    )
    cache_max_entries: int = Field(
        default_factory=lambda: int(os.getenv("ROBOTS_CACHE_MAX_ENTRIES", "1000")),
        ge=1,
        description="Maximum bounded capacity for cross-crawl robots decision cache",
    )


class CrawlLimits(BaseModel):
    """
    Centrally enforced boundary controls for website crawling.
    Guarantees bounded resource consumption, memory safety, and time budgets.
    """
    # Crawl breadth and depth constraints
    max_depth: int = Field(default=2, ge=0, le=5, description="Maximum crawl depth (0=homepage only)")
    max_pages: int = Field(default=15, ge=1, le=50, description="Maximum total pages crawled per company")
    
    # Payload and memory constraints
    max_page_bytes: int = Field(
        default=5 * 1024 * 1024, ge=1024, le=10 * 1024 * 1024,
        description="Maximum response body size per page in bytes (5 MB cap)"
    )
    max_total_bytes: int = Field(
        default=20 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024,
        description="Maximum cumulative response body bytes per company crawl (20 MB cap)"
    )
    
    # Timing and deadline constraints
    max_crawl_duration_seconds: float = Field(
        default=30.0, ge=1.0, le=120.0,
        description="Overall wall-clock execution deadline for a company crawl"
    )
    request_connect_timeout: float = Field(
        default=3.0, ge=0.5, le=10.0,
        description="Per-request TCP connect timeout"
    )
    request_read_timeout: float = Field(
        default=7.0, ge=1.0, le=15.0,
        description="Per-request socket read timeout"
    )
    max_redirects: int = Field(
        default=5, ge=0, le=10,
        description="Maximum redirects allowed per single HTTP request"
    )

    # Politeness and content policy
    polite_delay_seconds: float = Field(
        default_factory=lambda: float(os.getenv("POLITE_DELAY_SECONDS", os.getenv("CRAWL_POLITE_DELAY_SECONDS", "0.5"))),
        ge=0.0,
        le=30.0,
        description="Minimum politeness delay in seconds between consecutive requests to the same origin",
    )
    user_agent: str = Field(
        default_factory=lambda: os.getenv(
            "CRAWLER_USER_AGENT",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        ),
        description="Browser-compatible User-Agent string for WAF and server compliance",
    )
    robots_policy: RobotsPolicy = Field(
        default_factory=RobotsPolicy,
        description="Configurable status-aware robots.txt policy"
    )
    respect_robots_txt: bool = Field(
        default=True,
        description="Whether to retrieve and evaluate robots.txt"
    )
    allowed_content_types: Tuple[str, ...] = (
        "text/html",
        "application/xhtml+xml",
    )
    strip_tracking_parameters: bool = Field(
        default=True,
        description="Whether to strip tracking and session parameters from URLs"
    )
    max_snippet_length: int = Field(
        default=1000, ge=100, le=5000,
        description="Maximum text snippet characters retained in database"
    )
    allow_www_apex_subdomains: bool = Field(
        default=True,
        description="Whether www.example.com and example.com are interchangeable within the crawl boundary"
    )

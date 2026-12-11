"""
app/crawler/models.py
Data models and structured outputs for bounded crawling and page classification.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from app.intelligence.models import PageArtifact


class PageClassification(BaseModel):
    """Structured deterministic page classification result."""
    category: str = Field(
        ...,
        description=(
            "Classified page type: homepage, about, company, services, products, "
            "solutions, contact, team, leadership, news, blog, resources, or other"
        )
    )
    confidence: float = Field(
        ..., ge=0.0, le=1.0,
        description=(
            "Deterministic heuristic evidence score on [0.0, 1.0] reflecting rule specificity; "
            "NOT a statistical or calibrated probability."
        )
    )
    evidence: Dict[str, Any] = Field(
        default_factory=dict,
        description="Signals and matches that informed the classification"
    )
    classification_method: str = Field(
        default="deterministic_rules_v1",
        description="Classification engine algorithm version"
    )


class CrawledPageResult(BaseModel):
    """Result of a single crawled and classified web page."""
    url: str
    canonical_url: str
    page_type: str = "other"
    http_status: int
    crawl_depth: int = 0
    content_hash: str
    raw_content_length_bytes: int
    extracted_text_snippet: Optional[str] = None
    response_time_ms: int = 0
    crawled_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    classification: Optional[PageClassification] = None
    discovered_links: List[str] = Field(default_factory=list)
    title: Optional[str] = None
    meta_description: Optional[str] = None
    headings: List[str] = Field(default_factory=list)
    error_message: Optional[str] = None
    extraction_source: str = "http"
    fallback_triggered: bool = False
    fallback_succeeded: bool = False
    fallback_reason: Optional[str] = None


class CrawlJobSummary(BaseModel):
    """Comprehensive summary of a bounded website crawl operation for a single company."""
    exhibitor_id: Optional[str] = None
    target_url: str
    canonical_origin: str
    final_landing_url: str
    pages: List[CrawledPageResult] = Field(default_factory=list)
    artifacts: List[PageArtifact] = Field(
        default_factory=list,
        description="In-memory PageArtifact items for downstream Phase 4 intelligence extraction",
    )
    total_pages_crawled: int = 0
    total_bytes_downloaded: int = 0
    duration_seconds: float = 0.0
    status: str = "COMPLETED"  # COMPLETED, PARTIAL_LIMIT_REACHED, FAILED
    robots_status: str = "NOT_EVALUATED"
    outcome: Optional[str] = None
    error_summary: Optional[str] = None
    js_rendering_suspected: bool = False
    js_shell_indicators: List[str] = Field(default_factory=list)
    extraction_source: str = "http"
    fallback_triggered: bool = False
    fallback_reason: Optional[str] = None
    fallback_succeeded: bool = False
    fallback_error: Optional[str] = None
    rendering_duration_ms: int = 0
    pages_rendered: int = 0
    technical_issues: List[Dict[str, Any]] = Field(default_factory=list)

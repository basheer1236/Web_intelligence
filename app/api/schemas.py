"""
app/api/schemas.py
Pydantic v2 request/response models for the Agent 2 Dashboard API.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Union
from uuid import UUID
from pydantic import BaseModel, Field


class DashboardMetricsResponse(BaseModel):
    """Aggregate metrics for the overview dashboard."""
    total_agent1_exhibitors: int
    total_with_websites: int
    total_enriched_profiles: int
    pending_enrichments: int
    running_enrichments: int
    failed_enrichments: int
    completed_enrichments: int
    recent_activity: List[Dict[str, Any]] = Field(default_factory=list)
    active_enrichments: List[Dict[str, Any]] = Field(default_factory=list)


class ScrapeJobItem(BaseModel):
    """Agent 1 source scrape job representation."""
    id: Union[str, UUID]
    source_url: Optional[str]
    records_saved: int
    created_at: Optional[datetime]


class ExhibitorListItem(BaseModel):
    """Exhibitor list summary item for paginated explorer table."""
    id: Union[str, UUID]
    company_name: str
    website: Optional[str]
    category: Optional[Any]
    country: Optional[str]
    city: Optional[str]
    source_job_id: Optional[Union[str, UUID]] = None
    enrichment_status: str = "UNPROCESSED"  # UNPROCESSED, PENDING, RUNNING, COMPLETED, FAILED
    last_enrichment_at: Optional[datetime] = None
    latest_job_id: Optional[Union[str, UUID]] = None
    profile_id: Optional[Union[str, UUID]] = None


class ExhibitorListResponse(BaseModel):
    """Paginated exhibitor explorer response."""
    items: List[ExhibitorListItem]
    total: int
    page: int
    page_size: int
    total_pages: int


class ExhibitorDetailResponse(BaseModel):
    """Exhibitor detail with Agent 1 source attributes and Agent 2 references."""
    id: Union[str, UUID]
    company_name: str
    normalized_company_name: Optional[str]
    website: Optional[str]
    description: Optional[str]
    email: Optional[str]
    emails: Optional[List[str]] = None
    phone: Optional[str]
    phones: Optional[List[str]] = None
    address: Optional[str]
    country: Optional[str]
    city: Optional[str]
    state: Optional[str]
    booth: Optional[str]
    hall: Optional[str]
    category: Optional[Any]
    products: Optional[Any]
    detail_url: Optional[str]
    first_seen_job_id: Optional[Union[str, UUID]] = None
    last_seen_job_id: Optional[Union[str, UUID]] = None
    source_job_ids: List[Union[str, UUID]] = Field(default_factory=list)
    has_profile: bool = False
    latest_job_id: Optional[Union[str, UUID]] = None
    latest_status: Optional[str] = None


class EnrichmentJobItem(BaseModel):
    """Enrichment job lifecycle record."""
    id: Union[str, UUID]
    exhibitor_id: Union[str, UUID]
    company_name: Optional[str] = None
    status: str
    target_url: Optional[str] = None
    canonical_origin: Optional[str] = None
    duration_seconds: Optional[float] = None
    error_summary: Optional[str] = None
    pages_crawled: int = 0
    created_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class StartEnrichmentRequest(BaseModel):
    """Request payload to initiate single-exhibitor enrichment."""
    exhibitor_id: Union[str, UUID]


class StartEnrichmentResponse(BaseModel):
    """Response returned upon successfully accepting an enrichment job."""
    job_id: Union[str, UUID]
    exhibitor_id: Union[str, UUID]
    company_name: str
    status: str
    message: str


class CompanyProfileResponse(BaseModel):
    """Full company profile persisted by Agent 2."""
    id: Union[str, UUID]
    exhibitor_id: Union[str, UUID]
    job_id: Optional[Union[str, UUID]] = None
    company_name: str
    canonical_origin: Optional[str] = None
    final_website_url: Optional[str] = None
    declared_name: Optional[str] = None
    legal_name: Optional[str] = None
    geographic_scope: Optional[str] = None
    completeness_score: float = 0.0
    confidence_score: float = 0.0
    business_overview: Optional[Dict[str, Any]] = None
    website_published_date: Optional[str] = None
    website_modified_date: Optional[str] = None
    copyright_notice: Optional[str] = None
    copyright_year: Optional[str] = None
    date_intelligence: Optional[Dict[str, Any]] = None
    company_evidence: Optional[Dict[str, Any]] = None
    server_signature: Optional[str] = None
    source_website: Optional[str] = None
    source_category: Optional[Any] = None
    source_address: Optional[str] = None
    source_city: Optional[str] = None
    source_state: Optional[str] = None
    source_country: Optional[str] = None
    source_phone: Optional[str] = None
    source_email: Optional[str] = None
    source_description: Optional[str] = None
    source_booth: Optional[str] = None
    source_hall: Optional[str] = None
    source_products: Optional[Any] = None
    technologies: List[Dict[str, Any]] = Field(default_factory=list)
    contacts: List[Dict[str, Any]] = Field(default_factory=list)
    people: List[Dict[str, Any]] = Field(default_factory=list)
    js_rendering_suspected: bool = False
    js_shell_indicators: List[str] = Field(default_factory=list)
    extraction_source: str = "http"
    fallback_triggered: bool = False
    fallback_reason: Optional[str] = None
    fallback_succeeded: bool = False
    fallback_error: Optional[str] = None
    rendering_duration_ms: int = 0
    locations: List[Dict[str, Any]] = Field(default_factory=list)
    products: List[Dict[str, Any]] = Field(default_factory=list)
    industries: List[Dict[str, Any]] = Field(default_factory=list)
    crawled_pages: List[Dict[str, Any]] = Field(default_factory=list)
    team_verification_status: str = "MANUAL_CHECK_REQUIRED"
    team_verification_reason: Optional[str] = None
    team_verification_notes: Optional[str] = None
    data_quality: Optional[Dict[str, Any]] = None
    technical_issues: List[Dict[str, Any]] = Field(default_factory=list)
    manual_review_reasons: List[str] = Field(default_factory=list)
    created_at: Optional[datetime] = None


class BatchEnrichmentRequest(BaseModel):
    """Request payload to initiate batch enrichment by source scrape job or list of exhibitor IDs."""
    scrape_job_id: Optional[Union[str, UUID]] = None
    exhibitor_ids: Optional[List[Union[str, UUID]]] = None
    status_filter: Optional[str] = "UNPROCESSED"  # UNPROCESSED, ALL, FAILED
    limit: Optional[int] = 500


class BatchEnrichmentResponse(BaseModel):
    """Response returned upon successfully accepting a batch enrichment operation."""
    batch_id: Optional[str] = None
    dispatched_count: int
    scrape_job_id: Optional[Union[str, UUID]] = None
    message: str
    target_exhibitor_ids: List[Union[str, UUID]] = Field(default_factory=list)


class BatchItemProgress(BaseModel):
    """Real-time per-exhibitor progress item inside an active or completed batch."""
    exhibitor_id: str
    company_name: str
    website_url: Optional[str] = None
    status: str  # PENDING, RUNNING, COMPLETED, FAILED
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    error_summary: Optional[str] = None
    job_id: Optional[str] = None


class BatchProgressResponse(BaseModel):
    """Real-time bulk scraping progress snapshot for the Dashboard Overview."""
    batch_id: str
    scrape_job_id: Optional[str] = None
    batch_status: str  # RUNNING, COMPLETED, COMPLETED_WITH_ERRORS
    is_active: bool
    total: int
    pending: int
    running: int
    completed: int
    failed: int
    progress_percent: int
    started_at: str
    completed_at: Optional[str] = None
    latest_processed: Optional[BatchItemProgress] = None
    items: List[BatchItemProgress] = Field(default_factory=list)



class EnrichmentJobListResponse(BaseModel):
    """Paginated list of enrichment jobs."""
    items: List[EnrichmentJobItem]
    total: int
    page: int
    page_size: int
    total_pages: int


class TechnologyCatalogCategory(BaseModel):
    """Category of detected technologies."""
    category: str
    count: int
    technologies: List[Dict[str, Any]] = Field(default_factory=list)


class AnalyzeUrlRequest(BaseModel):
    """Request payload for ad-hoc website analysis."""
    target_url: str
    company_name: Optional[str] = None
    parser: Optional[str] = "scrapling"


class AnalyzeUrlResponse(BaseModel):
    """Structured result of ad-hoc website analysis."""
    target_url: str
    canonical_origin: Optional[str] = None
    company_name: Optional[str] = None
    status: str
    parser_used: str
    execution_time_seconds: float
    completeness_score: float = 0.0
    confidence_score: float = 0.0
    metadata: Dict[str, Any] = Field(default_factory=dict)
    technologies: List[Dict[str, Any]] = Field(default_factory=list)
    contacts: List[Dict[str, Any]] = Field(default_factory=list)
    people: List[Dict[str, Any]] = Field(default_factory=list)
    js_rendering_suspected: bool = False
    js_shell_indicators: List[str] = Field(default_factory=list)
    extraction_source: str = "http"
    fallback_triggered: bool = False
    fallback_reason: Optional[str] = None
    fallback_succeeded: bool = False
    fallback_error: Optional[str] = None
    rendering_duration_ms: int = 0
    locations: List[Dict[str, Any]] = Field(default_factory=list)
    products: List[Dict[str, Any]] = Field(default_factory=list)
    industries: List[Dict[str, Any]] = Field(default_factory=list)
    message: Optional[str] = None
    error: Optional[str] = None


class RecipeItem(BaseModel):
    """Pre-configured extraction recipe template."""
    id: str
    name: str
    category: str
    description: str
    icon: str
    sample_url: Optional[str] = None
    selectors: List[Dict[str, Any]] = Field(default_factory=list)


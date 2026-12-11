"""
app/core/contracts.py
Core data contracts and read models for Agent 2.
"""

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class EnrichmentOutcome(str, Enum):
    """
    Milestone 4.4.5.1 Phase C: Crawler and enrichment outcome classification.
    Distinguishes operational execution status (COMPLETED/FAILED) from business enrichment outcome.
    """
    SUCCESS = "SUCCESS"
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
    NO_PAGES_CRAWLED = "NO_PAGES_CRAWLED"
    BLOCKED_BY_ROBOTS = "BLOCKED_BY_ROBOTS"
    ROBOTS_UNAVAILABLE_4XX = "ROBOTS_UNAVAILABLE_4XX"
    TLS_VERIFICATION_FAILED = "TLS_VERIFICATION_FAILED"
    NETWORK_UNREACHABLE = "NETWORK_UNREACHABLE"
    EXTRACTION_FAILED = "EXTRACTION_FAILED"


class ExhibitorReadModel(BaseModel):
    """
    Immutable representation of an exhibitor retrieved from Agent 1 (exhibitor_scraper).
    Never modified or written back to Agent 1.
    """
    id: str = Field(..., description="Stable master UUID from exhibitor_scraper.exhibitors")
    company_name: str = Field(..., description="Original company name")
    normalized_company_name: str = Field(..., description="Normalized company name")
    website: Optional[str] = Field(None, description="Discovered raw website URL")
    normalized_website: Optional[str] = Field(None, description="Normalized website URL")
    country: Optional[str] = Field(None, description="Country of origin")
    city: Optional[str] = Field(None, description="City")
    state: Optional[str] = Field(None, description="State / Province")
    description: Optional[str] = Field(None, description="Original exhibitor description")
    category: Optional[Any] = Field(None, description="Original exhibitor category from Agent 1")
    booth: Optional[str] = Field(None, description="Booth / Stand")
    hall: Optional[str] = Field(None, description="Hall / Pavilion")
    detail_url: Optional[str] = Field(None, description="Original detail page URL")
    email: Optional[str] = Field(None, description="Primary email from Agent 1")
    emails: List[str] = Field(default_factory=list, description="Additional emails from Agent 1")
    address: Optional[str] = Field(None, description="Address from Agent 1")
    source_url: Optional[str] = Field(None, description="Source directory URL from Agent 1")
    source_job_ids: List[str] = Field(
        default_factory=list,
        description="List of scrape_job_ids where this exhibitor was discovered",
    )

    @property
    def has_website(self) -> bool:
        """Checks if exhibitor has a non-empty website URL."""
        return bool(self.website and str(self.website).strip())

    @property
    def target_url(self) -> Optional[str]:
        """Returns normalized website if present, otherwise raw website."""
        if self.normalized_website and str(self.normalized_website).strip():
            return self.normalized_website.strip()
        if self.website and str(self.website).strip():
            return self.website.strip()
        return None


class BatchRetrievalResult(BaseModel):
    """Result of a batch exhibitor retrieval operation."""
    targets: List[ExhibitorReadModel] = Field(default_factory=list)
    total_requested: int = 0
    total_valid: int = 0
    skipped_no_website: int = 0
    skipped_missing: int = 0
    skipped_duplicates: int = 0
    errors: List[str] = Field(default_factory=list)


class RetrievalFilter(BaseModel):
    """Filtering criteria for batch retrieval."""
    require_website: bool = True
    limit: Optional[int] = None
    offset: int = 0

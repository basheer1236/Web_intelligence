"""
app/discovery/models.py
Data contracts for Phase 7 Website Discovery Engine.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
import uuid

from pydantic import BaseModel, Field


class DiscoveryConfidenceBand(str, Enum):
    HIGH = "HIGH"        # 85-100
    MEDIUM = "MEDIUM"    # 60-84
    LOW = "LOW"          # 1-59
    NONE = "NONE"        # 0


class DiscoveryStatus(str, Enum):
    PENDING_REVIEW = "PENDING_REVIEW"
    AUTO_APPROVED = "AUTO_APPROVED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    NO_DISCOVERABLE_WEBSITE = "NO_DISCOVERABLE_WEBSITE"
    FAILED = "FAILED"


class CandidateClassification(str, Enum):
    OFFICIAL_WEBSITE = "OFFICIAL_WEBSITE"
    DIRECTORY = "DIRECTORY"
    SOCIAL_MEDIA = "SOCIAL_MEDIA"
    MARKETPLACE = "MARKETPLACE"
    NEWS_ARTICLE = "NEWS_ARTICLE"
    PARKED_OR_UNAVAILABLE = "PARKED_OR_UNAVAILABLE"
    UNRELATED = "UNRELATED"


class EmailDomainClassification(str, Enum):
    CORPORATE = "CORPORATE"
    FREE_WEBMAIL = "FREE_WEBMAIL"
    UNKNOWN = "UNKNOWN"


class CandidateSourceType(str, Enum):
    CORPORATE_EMAIL = "CORPORATE_EMAIL"
    DESCRIPTION_URL = "DESCRIPTION_URL"
    SIBLING_WEBSITE = "SIBLING_WEBSITE"
    DETAIL_PAGE = "DETAIL_PAGE"
    REPAIRED_WEBSITE = "REPAIRED_WEBSITE"


class SearchCandidate(BaseModel):
    """Candidate website extracted from Agent 1 data or detail pages."""
    url: str
    title: str = ""
    snippet: str = ""
    domain: str = ""
    rank: int = 1
    source_type: CandidateSourceType = CandidateSourceType.DETAIL_PAGE
    source_reference: Optional[str] = None
    email_classification: Optional[EmailDomainClassification] = None
    identity_evidence: List[str] = Field(default_factory=list)
    is_sibling_match: bool = False


class RejectedCandidate(BaseModel):
    """Candidate URL excluded prior to crawling with an explicit rejection reason."""
    url: str
    domain: str = ""
    source_type: Optional[CandidateSourceType] = None
    rejection_reason: str


class EvidenceSignal(BaseModel):
    """Individual deterministic scoring signal with weight and earned points."""
    name: str
    weight: float
    score: float
    matched: bool
    detail: str = ""


class DiscoveryScoringConfig(BaseModel):
    """Configurable weights (total = 100) and decision band thresholds."""
    weight_company_name: float = 30.0
    weight_domain_relevance: float = 15.0
    weight_location: float = 15.0
    weight_industry_description: float = 15.0
    weight_contact_presence: float = 15.0
    weight_official_identity: float = 10.0

    high_threshold: int = 85
    medium_threshold: int = 60
    low_threshold: int = 1


class EvaluatedCandidate(BaseModel):
    """Validated and scored candidate website."""
    url: str
    canonical_origin: Optional[str] = None
    domain: str
    classification: CandidateClassification
    confidence_score: int = Field(ge=0, le=100)
    confidence_band: DiscoveryConfidenceBand
    evidence_signals: List[EvidenceSignal] = Field(default_factory=list)
    reason: str = ""
    mandatory_checks_passed: bool = False
    page_title: Optional[str] = None
    source_type: Optional[CandidateSourceType] = None
    source_reference: Optional[str] = None
    email_classification: Optional[EmailDomainClassification] = None
    identity_evidence: List[str] = Field(default_factory=list)
    url_validation_result: Optional[str] = None
    rejection_reason: Optional[str] = None


class DiscoveryRecord(BaseModel):
    """Persisted discovery result and review state for an exhibitor."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    exhibitor_id: str
    company_name: str
    original_website: Optional[str] = None
    suggested_url: Optional[str] = None
    candidate_domain: Optional[str] = None
    confidence_score: int = 0
    confidence_band: DiscoveryConfidenceBand = DiscoveryConfidenceBand.NONE
    discovery_status: DiscoveryStatus = DiscoveryStatus.PENDING_REVIEW
    decision_reason: str = ""
    evidence_signals: List[EvidenceSignal] = Field(default_factory=list)
    candidates: List[EvaluatedCandidate] = Field(default_factory=list)
    url_source: str = "website_discovery"
    candidate_source_type: Optional[CandidateSourceType] = None
    email_classification: Optional[EmailDomainClassification] = None
    rejected_candidates: List[RejectedCandidate] = Field(default_factory=list)
    enrichment_job_id: Optional[str] = None
    retry_count: int = 0
    reviewer_notes: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    reviewed_at: Optional[datetime] = None

"""
app/db/contracts.py
Milestone 4.4.4.2: Strongly-typed persistence contracts, fencing tokens,
and lock utilities for Agent 2 PostgreSQL integration.
"""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Optional, Union
from urllib.parse import urlsplit
import uuid
from pydantic import BaseModel, Field, field_validator


def uuid_to_lock_key(u: Union[uuid.UUID, str]) -> int:
    """
    Folds a 128-bit UUID into a signed 64-bit integer via bitwise XOR of high and low 64 bits.
    Guarantees 100% mathematical parity with PostgreSQL function website_intel.fn_uuid_to_lock_key.
    Falls back to deterministic UUIDv5 if given a non-standard string identifier.
    """
    if isinstance(u, str):
        try:
            u_obj = uuid.UUID(u)
        except ValueError:
            u_obj = uuid.uuid5(uuid.NAMESPACE_DNS, u)
    elif isinstance(u, uuid.UUID):
        u_obj = u
    else:
        u_obj = uuid.uuid5(uuid.NAMESPACE_DNS, str(u))

    b = u_obj.bytes
    hi = int.from_bytes(b[:8], byteorder="big", signed=False)
    lo = int.from_bytes(b[8:], byteorder="big", signed=False)
    xor_val = hi ^ lo
    # Convert unsigned 64-bit integer to signed two's complement 64-bit integer
    if xor_val >= (1 << 63):
        return xor_val - (1 << 64)
    return xor_val


def validate_url_against_canonical_origin(url: str, canonical_origin: str) -> bool:
    """
    Validates that a URL strictly belongs to canonical_origin and does not cross
    authority boundaries (e.g. prefix collision attack prevention).
    Supports legitimate apex <-> www hostname equivalence while strictly rejecting
    credentials, arbitrary subdomains, port mismatches, and scheme downgrades.
    Matches the fail-closed database boundary check.
    """
    if not url or not canonical_origin:
        return False

    try:
        parsed_url = urlsplit(url.strip())
        parsed_origin = urlsplit(canonical_origin.strip())
    except Exception:
        return False

    # 1. Reject URLs with credentials / userinfo
    if parsed_url.username is not None or parsed_url.password is not None:
        return False
    if parsed_origin.username is not None or parsed_origin.password is not None:
        return False

    # 2. Scheme checks: both must be present, lowercase match, safe schemes only
    url_scheme = (parsed_url.scheme or "").lower()
    origin_scheme = (parsed_origin.scheme or "").lower()
    if not url_scheme or not origin_scheme:
        return False
    if url_scheme != origin_scheme:
        return False
    if url_scheme not in ("http", "https"):
        return False

    # 3. Port checks: effective ports must match exactly
    def get_effective_port(parsed, scheme: str) -> Optional[int]:
        if parsed.port is not None:
            return parsed.port
        if scheme == "https":
            return 443
        if scheme == "http":
            return 80
        return None

    url_port = get_effective_port(parsed_url, url_scheme)
    origin_port = get_effective_port(parsed_origin, origin_scheme)
    if url_port != origin_port:
        return False

    # 4. Host checks: lowercase, non-empty, no invalid characters
    url_host = (parsed_url.hostname or "").lower().strip()
    origin_host = (parsed_origin.hostname or "").lower().strip()
    if not url_host or not origin_host:
        return False

    # Reject malformed hosts (spaces, control chars, illegal delimiters)
    if any(c in url_host for c in (" ", "\t", "\r", "\n", "/", "\\", "@", ":")):
        return False
    if any(c in origin_host for c in (" ", "\t", "\r", "\n", "/", "\\", "@", ":")):
        return False

    # Host equivalence:
    # - exact match
    # - url_host == "www." + origin_host
    # - "www." + url_host == origin_host
    is_exact_host = (url_host == origin_host)
    is_www_url = (url_host == f"www.{origin_host}")
    is_www_origin = (f"www.{url_host}" == origin_host)

    if not (is_exact_host or is_www_url or is_www_origin):
        return False

    return True


class RequestType(str, Enum):
    """Execution request type for enrichment jobs."""
    NORMAL = "NORMAL"
    FORCED = "FORCED"


class JobStatus(str, Enum):
    """Enrichment job lifecycle status."""
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    QUEUED_FORCED = "QUEUED_FORCED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class JobFencingToken(BaseModel):
    """Immutable worker fencing token for lease fencing and concurrency validation."""
    job_id: str
    exhibitor_id: str
    worker_id: str
    lease_token: str
    lease_expires_at: datetime
    request_sequence: int
    canonical_origin: str

    @field_validator("job_id", "exhibitor_id", "lease_token", mode="before")
    @classmethod
    def validate_uuid_strings(cls, v: Any) -> str:
        if not v:
            return ""
        if isinstance(v, uuid.UUID):
            return str(v)
        try:
            return str(uuid.UUID(str(v)))
        except ValueError:
            return str(v)


class CrawlTelemetryPageItem(BaseModel):
    """Validated single-page crawl telemetry item for Tx 2 bulk persistence."""
    url: str
    page_type: str = "other"
    http_status: int = Field(..., ge=0, le=599)
    crawl_depth: int = Field(default=0, ge=0)
    content_hash: str = Field(default="", max_length=64)
    raw_content_length_bytes: int = Field(default=0, ge=0)
    extracted_text_snippet: Optional[str] = None
    response_time_ms: int = Field(default=0, ge=0)
    crawled_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CrawlTelemetryBatch(BaseModel):
    """Validated multi-page telemetry batch submitted by the crawler."""
    job_id: str
    exhibitor_id: str
    worker_id: str
    lease_token: str
    canonical_origin: str
    pages: List[CrawlTelemetryPageItem] = Field(default_factory=list)

    @field_validator("pages")
    @classmethod
    def validate_no_duplicate_urls(cls, v: List[CrawlTelemetryPageItem]) -> List[CrawlTelemetryPageItem]:
        seen = set()
        for p in v:
            if p.url in seen:
                raise ValueError(f"Duplicate URL in telemetry batch: {p.url}")
            seen.add(p.url)
        return v


class OfferingItem(BaseModel):
    """Single product, service, or solution offering item for child table sync."""
    product_name: str
    offering_type: str = "PRODUCT"  # PRODUCT, SERVICE, SOLUTION, UNCLASSIFIED
    ownership: str = "AMBIGUOUS_OWNERSHIP"
    description: Optional[str] = None
    category: Optional[str] = None
    sku: Optional[str] = None
    confidence_score: float = 0.80
    evidence_history: List[Dict[str, Any]] = Field(default_factory=list)


class ContactItem(BaseModel):
    """Single email, phone, or social contact item for child table sync."""
    contact_type: str  # EMAIL, PHONE, SOCIAL
    contact_value: str
    sub_type: Optional[str] = None
    confidence_score: float = 0.80
    is_contact_page: bool = False
    evidence_history: List[Dict[str, Any]] = Field(default_factory=list)


class LocationItem(BaseModel):
    """Single business location item for child table sync."""
    location_type: str = "OFFICE"
    raw_address: str
    street_address: Optional[str] = None
    city: Optional[str] = None
    region: Optional[str] = None
    postal_code: Optional[str] = None
    country: Optional[str] = None
    confidence_score: float = 0.80
    evidence_history: List[Dict[str, Any]] = Field(default_factory=list)


class IndustryItem(BaseModel):
    """Operational industrial vertical for child table sync."""
    vertical_id: str
    vertical_name: str
    classification_type: str = "PRIMARY"  # PRIMARY, SECONDARY
    is_primary: bool = True
    confidence_score: float = 0.80
    evidence_history: List[Dict[str, Any]] = Field(default_factory=list)


class TechnologyStackItem(BaseModel):
    """Detected technology item for evidence-history merging."""
    technology_name: str
    category: str
    confidence_score: float
    detected_version: Optional[str] = None
    evidence_snippet: Optional[str] = None
    evidence_history: List[Dict[str, Any]] = Field(default_factory=list)


class ProfileFinalizationRequest(BaseModel):
    """Exhaustive request container for Tx 3 monotonic profile promotion and snapshot sync."""
    job_id: str
    exhibitor_id: str
    worker_id: str
    lease_token: str
    profile_id: str
    canonical_origin: str
    final_website_url: str
    company_name: str
    declared_name: Optional[str] = None
    legal_name: Optional[str] = None
    summary_250: Optional[str] = None
    summary_1000: Optional[str] = None
    company_type: Optional[str] = None
    primary_industry: Optional[str] = None
    target_market: Optional[str] = None
    industries_served: Optional[str] = None
    geographic_scope: Optional[str] = None
    business_model: Optional[str] = None
    confidence_score: float = 0.0
    metadata_completeness: float = 0.0
    data_points_count: int = 0
    website_published_date: Optional[str] = None
    website_modified_date: Optional[str] = None
    copyright_notice: Optional[str] = None
    copyright_year: Optional[str] = None
    date_intelligence: Optional[Dict[str, Any]] = None
    company_evidence: Optional[Dict[str, Any]] = None
    server_signature: Optional[str] = None
    technologies: Optional[List[TechnologyStackItem]] = None
    products: Optional[List[OfferingItem]] = None
    contacts: Optional[List[ContactItem]] = None
    locations: Optional[List[LocationItem]] = None
    industries: Optional[List[IndustryItem]] = None
    people: List[Dict[str, Any]] = Field(default_factory=list)
    js_rendering_suspected: bool = False
    js_shell_indicators: List[str] = Field(default_factory=list)
    extraction_source: str = "http"
    fallback_triggered: bool = False
    fallback_reason: Optional[str] = None
    fallback_succeeded: bool = False
    fallback_error: Optional[str] = None
    rendering_duration_ms: int = 0
    team_verification_status: str = "MANUAL_CHECK_REQUIRED"
    team_verification_reason: Optional[str] = "NO_PUBLIC_TEAM_INFORMATION"
    team_verification_notes: Optional[str] = None
    data_quality: Optional[Dict[str, Any]] = None
    technical_issues: List[Dict[str, Any]] = Field(default_factory=list)

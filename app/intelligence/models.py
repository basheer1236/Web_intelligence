"""
app/intelligence/models.py
Core data contracts and evidence models for structured company intelligence extraction.
Enforces immutable provenance, bounded string lengths, and deterministic heuristic scoring.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Generic, List, Literal, Optional, Tuple, TypeVar, Union
from pydantic import BaseModel, Field, model_validator


class ExtractionMethod(str, Enum):
    """Categorization of extraction techniques to distinguish observed facts from inference."""
    STRUCTURED_JSON_LD = "STRUCTURED_JSON_LD"
    STRUCTURED_MICRODATA = "STRUCTURED_MICRODATA"
    OPEN_GRAPH = "OPEN_GRAPH"
    META_TAG = "META_TAG"
    REGEX_ANCHOR = "REGEX_ANCHOR"
    HTTP_HEADER = "HTTP_HEADER"
    SCRIPT_SIGNATURE = "SCRIPT_SIGNATURE"
    INLINE_SCRIPT = "INLINE_SCRIPT"
    STYLESHEET_SIGNATURE = "STYLESHEET_SIGNATURE"
    DOM_HEADING = "DOM_HEADING"
    DOM_MARKER = "DOM_MARKER"
    HTML_COMMENT = "HTML_COMMENT"
    REGEX_BODY_TEXT = "REGEX_BODY_TEXT"
    DETERMINISTIC_HEURISTIC = "DETERMINISTIC_HEURISTIC"


class EvidenceTuple(BaseModel):
    """
    Standardized, immutable provenance record attached to every extracted datum.
    Explicitly distinguishes directly observed facts from deterministic inference.
    Heuristic scores represent rule-based deterministic weights and are NEVER statistical
    or calibrated probabilities.
    """
    source_url: str = Field(..., description="Exact URL where this datum was discovered")
    supporting_text: str = Field(..., max_length=1500, description="Verbatim text excerpt or attribute evidence")
    extraction_method: ExtractionMethod = Field(..., description="Method used to extract this value")
    heuristic_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description=(
            "Deterministic heuristic weight on [0.0, 1.0] reflecting signal reliability; "
            "NOT a statistical or calibrated probability."
        ),
    )
    is_directly_observed: bool = Field(
        ...,
        description="True if directly declared in markup/headers, False if inferred through heuristic rules"
    )
    extracted_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Timezone-aware UTC extraction timestamp",
    )


T = TypeVar("T")


class ExtractedValue(BaseModel, Generic[T]):
    """Pairs an extracted value with its standardized evidence tuple."""
    value: T = Field(..., description="The extracted data value")
    evidence: EvidenceTuple = Field(..., description="Attached evidence and provenance")


class PageArtifact(BaseModel):
    """
    In-memory representation of a single crawled web page during an enrichment run.
    Transports structured DOM signals, headers, script sources, and clean text to Phase 4
    extractors without persisting large raw HTML to PostgreSQL.
    """
    requested_url: str = Field(..., description="Original URL requested before redirects")
    final_url: str = Field(..., description="Final landing URL after redirects")
    http_status: int = Field(..., ge=0, le=599, description="HTTP status code")
    crawl_depth: int = Field(default=0, ge=0, le=10, description="Crawl depth from seed")
    page_type: str = Field(default="other", description="Phase 3 classified page type")
    content_hash: str = Field(..., description="SHA-256 hash of response content")
    response_time_ms: int = Field(default=0, ge=0, description="Network round-trip latency in ms")
    
    # Network & protocol metadata
    headers: Dict[str, str] = Field(
        default_factory=dict,
        description="HTTP response headers captured from SafeSession",
    )
    
    # Metadata & SEO signals
    title: Optional[str] = Field(None, max_length=500, description="Extracted HTML page title")
    meta_tags: Dict[str, str] = Field(
        default_factory=dict,
        description="All normalized meta name/property/http-equiv to content mappings",
    )
    json_ld_blocks: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Parsed JSON-LD objects extracted from <script type='application/ld+json'>",
    )
    
    # Structural content
    headings: List[str] = Field(
        default_factory=list,
        max_length=50,
        description="Extracted h1, h2, h3 headings",
    )
    lead_snippet: str = Field(
        default="",
        max_length=1500,
        description="First 1,000 characters of clean body text (persisted to DB)",
    )
    clean_body_text: str = Field(
        default="",
        description="Full clean body text with HTML stripped, used for in-memory extraction",
    )
    
    # Outbound links & technology scripts
    anchor_links: List[Tuple[str, str]] = Field(
        default_factory=list,
        description="List of (resolved_href, anchor_text) tuples",
    )
    script_sources: List[str] = Field(
        default_factory=list,
        description="List of script src URLs discovered on the page",
    )
    stylesheet_urls: List[str] = Field(
        default_factory=list,
        description="List of stylesheet href URLs discovered on the page",
    )
    inline_script_snippets: List[str] = Field(
        default_factory=list,
        description="Bounded inline <script> snippets for deterministic technology/evidence matching",
    )
    html_comments: List[str] = Field(
        default_factory=list,
        description="Bounded HTML comments extracted from the page",
    )
    dom_markers: List[str] = Field(
        default_factory=list,
        description="Extracted DOM attribute, id, and class markers for technology fingerprinting",
    )
    structured_sections: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="Structured DOM sections (footer, contact, address, nav, product_cards, service_sections, tables)",
    )
    parser_diagnostics: Dict[str, Any] = Field(
        default_factory=dict,
        description="Diagnostic metadata recording requested parser, effective parser, and fallback status",
    )


# ---------------------------------------------------------------------------
# Metadata Extraction Models (Milestone 4.1)
# ---------------------------------------------------------------------------

class ExtractedPostalAddress(BaseModel):
    """Schema.org PostalAddress extracted from JSON-LD or Microdata."""
    raw_address: Optional[ExtractedValue[str]] = None
    street_address: Optional[ExtractedValue[str]] = None
    address_locality: Optional[ExtractedValue[str]] = None  # City
    address_region: Optional[ExtractedValue[str]] = None    # State / Province
    postal_code: Optional[ExtractedValue[str]] = None
    address_country: Optional[ExtractedValue[str]] = None
    evidence: EvidenceTuple


class ExtractedOrganizationMetadata(BaseModel):
    """Schema.org Organization/LocalBusiness extracted from JSON-LD."""
    name: Optional[ExtractedValue[str]] = None
    legal_name: Optional[ExtractedValue[str]] = None
    description: Optional[ExtractedValue[str]] = None
    url: Optional[ExtractedValue[str]] = None
    logo: Optional[ExtractedValue[str]] = None
    email: Optional[ExtractedValue[str]] = None
    telephone: Optional[ExtractedValue[str]] = None
    same_as: List[ExtractedValue[str]] = Field(default_factory=list)
    address: Optional[ExtractedPostalAddress] = None
    organization_type: str = "Organization"
    evidence: EvidenceTuple


class ExtractedProductMetadata(BaseModel):
    """Schema.org Product or Service extracted from JSON-LD."""
    name: ExtractedValue[str]
    description: Optional[ExtractedValue[str]] = None
    sku: Optional[ExtractedValue[str]] = None
    category: Optional[ExtractedValue[str]] = None
    offers_url: Optional[ExtractedValue[str]] = None
    evidence: EvidenceTuple


class ExtractedMetadataResult(BaseModel):
    """Consolidated metadata extracted from one or more PageArtifacts."""
    organizations: List[ExtractedOrganizationMetadata] = Field(default_factory=list)
    products: List[ExtractedProductMetadata] = Field(default_factory=list)
    addresses: List[ExtractedPostalAddress] = Field(default_factory=list)
    open_graph: Dict[str, ExtractedValue[str]] = Field(default_factory=dict)
    standard_meta: Dict[str, ExtractedValue[str]] = Field(default_factory=dict)
    script_sources: List[ExtractedValue[str]] = Field(default_factory=list)
    total_json_ld_blocks_parsed: int = 0


# ---------------------------------------------------------------------------
# Technology Fingerprinting Models (Milestone 4.2)
# ---------------------------------------------------------------------------

class TechnologyCategory(str, Enum):
    """Categorization of web technologies detected during intelligence extraction."""
    CMS = "CMS"
    ECOMMERCE = "ECOMMERCE"
    FRONTEND_FRAMEWORK = "FRONTEND_FRAMEWORK"
    BACKEND_TECHNOLOGY = "BACKEND_TECHNOLOGY"
    JAVASCRIPT_LIBRARY = "JAVASCRIPT_LIBRARY"
    ANALYTICS = "ANALYTICS"
    TAG_MANAGER = "TAG_MANAGER"
    MARKETING_AUTOMATION = "MARKETING_AUTOMATION"
    WEB_SERVER = "WEB_SERVER"
    CDN = "CDN"
    CLOUD_INFRASTRUCTURE = "CLOUD_INFRASTRUCTURE"
    REVERSE_PROXY = "REVERSE_PROXY"
    HOSTING = "HOSTING"
    OTHER = "OTHER"


class ExtractedTechnology(BaseModel):
    """
    Deterministic technology finding with attached evidence provenance.
    Heuristic scores represent rule-based signal weights on [0.0, 1.0], not calibrated probabilities.
    """
    name: str = Field(..., description="Canonical name of the detected technology (e.g., 'WordPress')")
    category: TechnologyCategory = Field(..., description="Category of the detected technology")
    version: Optional[str] = Field(None, description="Explicit version string if supported by evidence; None if unverified")
    is_inferred: bool = Field(
        default=False,
        description="True if technology presence was inferred from another technology rather than directly observed"
    )
    evidence: List[EvidenceTuple] = Field(
        default_factory=list,
        description="One or more immutable EvidenceTuple records providing verifiable provenance"
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Deterministic heuristic confidence score on [0.0, 1.0], NOT a calibrated probability",
    )
    detected_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Timezone-aware UTC timestamp of detection",
    )


class ExtractedTechnologyResult(BaseModel):
    """Consolidated technology fingerprinting results across one or more PageArtifacts."""
    technologies: List[ExtractedTechnology] = Field(default_factory=list)
    total_technologies_detected: int = 0


# ---------------------------------------------------------------------------
# Contact & Social Intelligence Models (Milestone 4.3)
# ---------------------------------------------------------------------------

class SocialPlatform(str, Enum):
    """Recognized social media and corporate profile platforms."""
    LINKEDIN = "LINKEDIN"
    FACEBOOK = "FACEBOOK"
    INSTAGRAM = "INSTAGRAM"
    YOUTUBE = "YOUTUBE"
    TWITTER_X = "TWITTER_X"


class ExtractedEmail(BaseModel):
    """
    Publicly declared business email address with attached evidence provenance.
    Normalized to lowercase; whitespace stripped.
    """
    value: str = Field(..., description="Normalized lowercase email address")
    raw_value: str = Field(..., description="Original raw email string as observed")
    evidence: List[EvidenceTuple] = Field(default_factory=list, description="Evidence provenance records")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Deterministic confidence score on [0.0, 1.0]")
    is_contact_page: bool = Field(default=False, description="True if discovered on a dedicated contact page")
    email_category: str = Field(default="general", description="Contact category: general, sales, support, marketing, partnerships, careers")
    page_context: Optional[str] = Field(None, description="Relevant page type or heading context where email was found")
    source_pages: List[str] = Field(default_factory=list, description="Unique URLs where this email was observed")


class ExtractedPhone(BaseModel):
    """
    Publicly declared business telephone number with attached evidence provenance.
    Maintains original displayed value alongside normalized format.
    """
    value: str = Field(..., description="Normalized telephone number format")
    raw_value: str = Field(..., description="Original displayed telephone string as observed")
    evidence: List[EvidenceTuple] = Field(default_factory=list, description="Evidence provenance records")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Deterministic confidence score on [0.0, 1.0]")
    phone_type: Optional[str] = Field(None, description="Optional phone category (e.g., 'toll_free', 'office', 'direct')")
    extension: Optional[str] = Field(None, description="Optional telephone extension (e.g., '101')")
    source_pages: List[str] = Field(default_factory=list, description="Unique URLs where this phone number was observed")


class ExtractedSocialLink(BaseModel):
    """
    Verified company social media profile link with platform normalization.
    """
    platform: SocialPlatform = Field(..., description="Recognized social platform")
    url: str = Field(..., description="Canonical, cleaned profile URL (tracking params removed)")
    raw_url: str = Field(..., description="Original href attribute string as observed")
    handle: Optional[str] = Field(None, description="Extracted company account handle if discernable")
    evidence: List[EvidenceTuple] = Field(default_factory=list, description="Evidence provenance records")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Deterministic confidence score on [0.0, 1.0]")


class ExtractedContactPerson(BaseModel):
    """Publicly declared contact person or executive from structured or HTML page evidence."""
    person_id: Optional[str] = None
    name: str = Field(..., min_length=2, max_length=150)
    job_title: Optional[str] = Field(None, max_length=150)
    normalized_designation: Optional[str] = None
    role_category: str = "Other"
    department: Optional[str] = None
    seniority_level: str = "Other Identified People"
    seniority_priority: int = 9
    email: Optional[str] = None
    phone: Optional[str] = None
    linkedin_url: Optional[str] = None
    source_url: Optional[str] = None
    source_urls: List[str] = Field(default_factory=list)
    additional_titles: List[str] = Field(default_factory=list)
    extraction_source: str = "JSON_LD"
    current_status: str = "UNKNOWN"
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    verification_state: str = "VERIFIED"  # VERIFIED, CARRIED_FORWARD, UNVERIFIED
    reconfirmed_in_latest_crawl: bool = True
    carried_forward: bool = False
    last_verified_at: Optional[str] = None
    original_source_url: Optional[str] = None
    evidence: List[EvidenceTuple] = Field(default_factory=list)


class ExtractedContactResult(BaseModel):
    """Consolidated business contact intelligence findings across one or more PageArtifacts."""
    emails: List[ExtractedEmail] = Field(default_factory=list)
    phones: List[ExtractedPhone] = Field(default_factory=list)
    social_links: List[ExtractedSocialLink] = Field(default_factory=list)
    people: List[ExtractedContactPerson] = Field(default_factory=list)
    contact_pages: List[str] = Field(default_factory=list, description="URLs of detected contact pages")
    total_emails_detected: int = 0
    total_phones_detected: int = 0
    total_social_links_detected: int = 0
    team_verification_status: str = Field(
        default="MANUAL_CHECK_REQUIRED",
        description="Evidence-based team extraction outcome: VERIFIED, PARTIAL, or MANUAL_CHECK_REQUIRED",
    )
    team_verification_reason: Optional[str] = Field(
        default="NO_PUBLIC_TEAM_INFORMATION",
        description="Deterministic reason code for team extraction outcome",
    )
    team_verification_notes: Optional[str] = Field(
        default=None,
        description="Human-readable explanation of the team verification outcome",
    )


# ---------------------------------------------------------------------------
# Location & Office Intelligence Models (Milestone 4.3)
# ---------------------------------------------------------------------------

class ExtractedBusinessLocation(BaseModel):
    """
    Publicly declared business physical address (headquarters, branch, office).
    Distinguishes physical commercial location from network/hosting location.
    """
    location_type: str = Field(default="OFFICE", description="Location classification (e.g. 'HEADQUARTERS', 'OFFICE')")
    raw_address: Optional[ExtractedValue[str]] = Field(None, description="Full raw address string if declared as a single block")
    street_address: Optional[ExtractedValue[str]] = Field(None, description="Street name, number, building, suite")
    locality: Optional[ExtractedValue[str]] = Field(None, description="City / Town / Locality")
    region: Optional[ExtractedValue[str]] = Field(None, description="State / Province / Region")
    postal_code: Optional[ExtractedValue[str]] = Field(None, description="Postal / ZIP code")
    country: Optional[ExtractedValue[str]] = Field(None, description="Country name or ISO code")
    evidence: List[EvidenceTuple] = Field(default_factory=list, description="Evidence provenance records")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Deterministic confidence score on [0.0, 1.0]")


class ExtractedLocationResult(BaseModel):
    """Consolidated business location intelligence findings across one or more PageArtifacts."""
    locations: List[ExtractedBusinessLocation] = Field(default_factory=list)
    total_locations_detected: int = 0


# ---------------------------------------------------------------------------
# Business Profile & Offering Intelligence Models (Milestone 4.4)
# ---------------------------------------------------------------------------

class OfferingType(str, Enum):
    """Categorization of commercial offerings extracted from website intelligence."""
    PRODUCT = "PRODUCT"
    SERVICE = "SERVICE"
    SOLUTION = "SOLUTION"
    UNCLASSIFIED = "UNCLASSIFIED"


class OfferingOwnership(str, Enum):
    """
    Ownership context of an extracted offering determined by deterministic anchoring.
    Distinguishes proprietary offerings from third-party brands and catalog reselling.
    """
    PROPRIETARY = "PROPRIETARY"            # Anchors A, B, or C verified proprietary ownership
    THIRD_PARTY = "THIRD_PARTY"            # Explicit third-party product mention or integration
    RESELLER_CATALOG = "RESELLER_CATALOG"  # Item offered via authorized reseller/distributor catalog
    AMBIGUOUS_OWNERSHIP = "AMBIGUOUS_OWNERSHIP"  # Ambiguous ownership or marketing buzzwords without proof


class BaseExtractedOffering(BaseModel):
    """
    Common base contract for extracted products, services, and solutions.
    Provides verifiable provenance, deterministic ownership anchoring, and confidence scoring.
    """
    name: str = Field(..., min_length=2, max_length=150, description="Canonical name of the offering")
    offering_type: OfferingType = Field(..., description="Type of offering (PRODUCT, SERVICE, SOLUTION)")
    ownership: OfferingOwnership = Field(
        default=OfferingOwnership.AMBIGUOUS_OWNERSHIP,
        description="Ownership attribution context"
    )
    description: Optional[str] = Field(
        None,
        max_length=1500,
        description="Verbatim or summarized description of the offering"
    )
    category: Optional[str] = Field(
        None,
        max_length=200,
        description="Product or service category (e.g. Industrial Machinery, Cloud SaaS)"
    )
    evidence: List[EvidenceTuple] = Field(
        default_factory=list,
        description="Immutable evidence tuples linking offering to source pages and markup"
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Deterministic offering confidence score on [0.0, 1.0]"
    )
    source_pages: List[str] = Field(
        default_factory=list,
        description="Unique page URLs where this offering was observed"
    )
    detected_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Timezone-aware UTC detection timestamp"
    )


class ExtractedProduct(BaseExtractedOffering):
    """Extracted physical or digital product offering."""
    offering_type: Literal[OfferingType.PRODUCT] = Field(default=OfferingType.PRODUCT, description="Fixed offering type PRODUCT")
    sku: Optional[str] = Field(None, max_length=100, description="Stock Keeping Unit or model identifier")
    model_number: Optional[str] = Field(None, max_length=100, description="Manufacturer model number")


class ExtractedService(BaseExtractedOffering):
    """Extracted commercial, technical, or professional service offering."""
    offering_type: Literal[OfferingType.SERVICE] = Field(default=OfferingType.SERVICE, description="Fixed offering type SERVICE")
    service_tier: Optional[str] = Field(None, max_length=100, description="Service tier (e.g., Consulting, Managed)")


class ExtractedSolution(BaseExtractedOffering):
    """Extracted integrated, enterprise, or industry-specific solution offering."""
    offering_type: Literal[OfferingType.SOLUTION] = Field(default=OfferingType.SOLUTION, description="Fixed offering type SOLUTION")
    target_industry: Optional[str] = Field(None, max_length=150, description="Target industry vertical of solution")


class ExtractedUnclassifiedOffering(BaseExtractedOffering):
    """Extracted commercial offering with ambiguous or undetermined category."""
    offering_type: Literal[OfferingType.UNCLASSIFIED] = Field(
        default=OfferingType.UNCLASSIFIED,
        description="Fixed offering type UNCLASSIFIED"
    )


class BusinessOrientation(str, Enum):
    """Categorization of commercial business orientation."""
    B2B = "B2B"          # Business-to-Business
    B2C = "B2C"          # Business-to-Consumer
    B2B2C = "B2B2C"      # Dual/hybrid direct business and consumer channels
    UNKNOWN = "UNKNOWN"  # Ambiguous, insufficient, or conflicting evidence


class IndustryClassificationType(str, Enum):
    """Classification rank for operational industries."""
    PRIMARY = "PRIMARY"
    SECONDARY = "SECONDARY"


class ExtractedIndustry(BaseModel):
    """
    Deterministic operational industry classification.
    Distinguishes the company's own operational vertical from client industries it serves.
    """
    vertical_id: str = Field(..., max_length=20, description="Standard vertical code (e.g., 'V01')")
    vertical_name: str = Field(..., max_length=150, description="Official taxonomy vertical name")
    classification_type: IndustryClassificationType = Field(
        ...,
        description="Classification status: PRIMARY (score >= 0.75) or SECONDARY (score >= 0.70)"
    )
    is_primary: bool = Field(..., description="Flag indicating if this is the primary operational industry")
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Deterministic heuristic confidence score on [0.0, 1.0]"
    )
    evidence: List[EvidenceTuple] = Field(
        default_factory=list,
        description="Verifiable corporate-level evidence provenance"
    )
    diagnostics: List[str] = Field(
        default_factory=list,
        description="Audit diagnostics or rationale"
    )

    @model_validator(mode="after")
    def validate_primary_consistency(self) -> "ExtractedIndustry":
        expected_is_primary = (self.classification_type == IndustryClassificationType.PRIMARY)
        if self.is_primary != expected_is_primary:
            raise ValueError(
                f"is_primary ({self.is_primary}) must match classification_type ({self.classification_type})"
            )
        if self.is_primary and self.confidence < 0.75:
            raise ValueError(
                f"Primary industry confidence ({self.confidence}) must meet or exceed 0.75 gating threshold"
            )
        if not self.is_primary and self.confidence < 0.70:
            raise ValueError(
                f"Secondary industry confidence ({self.confidence}) must meet or exceed 0.70 threshold"
            )
        return self


class ExtractedTargetMarket(BaseModel):
    """
    Extracted customer target markets, client sectors, and geographic reach.
    Explicitly separates customer markets served from the company's own operational industries.
    """
    customer_segments: List[ExtractedValue[str]] = Field(
        default_factory=list,
        description="Customer scale/persona segments (e.g., 'Enterprise', 'SMB', 'Government')"
    )
    industries_served: List[ExtractedValue[str]] = Field(
        default_factory=list,
        description="Client/customer industry verticals served by company offerings (NOT company's own industry)"
    )
    geographic_markets: List[ExtractedValue[str]] = Field(
        default_factory=list,
        description="Declared geographic reach or operational regions (e.g., 'North America', 'DACH', 'Global')"
    )
    evidence: List[EvidenceTuple] = Field(
        default_factory=list,
        description="Evidence records substantiating target market claims"
    )


class IdentityReconciliationState(str, Enum):
    """Reconciliation state between Agent 1 master exhibitor name and website declarations."""
    MATCH = "MATCH"                    # Website-declared name matches Master Exhibitor Name
    STANDALONE = "STANDALONE"          # Master Exhibitor Name preserved; website has no contradictory name
    DISAGREEMENT = "DISAGREEMENT"      # Website declares a divergent legal/brand name without alias proof
    UNCERTAIN = "UNCERTAIN"            # Ambiguous match (e.g. acronym or subsidiary without corporate link)


class CompanyIdentity(BaseModel):
    """
    Immutable representation of company identity preserving Agent 1 reference data.
    Accommodates website-declared names, legal names, and trading names without
    overwriting the master exhibitor name during disagreements.
    """
    master_exhibitor_name: str = Field(
        ...,
        min_length=1,
        max_length=255,
        frozen=True,
        description="Immutable reference exhibitor name from Agent 1 (Source of Truth)"
    )
    website_declared_name: Optional[ExtractedValue[str]] = Field(
        None,
        description="Company name explicitly declared in website markup, titles, or headers"
    )
    legal_name: Optional[ExtractedValue[str]] = Field(
        None,
        description="Full registered legal entity name (e.g., Schema.org legalName, footer legal notice)"
    )
    trading_names: List[ExtractedValue[str]] = Field(
        default_factory=list,
        description="Declared trading names, DBAs, or commercial brand names"
    )
    reconciliation_state: IdentityReconciliationState = Field(
        default=IdentityReconciliationState.STANDALONE,
        description="Deterministic reconciliation state relative to master_exhibitor_name"
    )
    unreconciled_display_name: Optional[str] = Field(
        None,
        max_length=255,
        description="Conflicting declared name recorded separately when reconciliation_state is DISAGREEMENT"
    )
    confidence: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Deterministic confidence in identity reconciliation"
    )
    diagnostics: List[str] = Field(
        default_factory=list,
        description="Diagnostic warnings (e.g. IDENTITY_STEM_MISMATCH, SUBSIDIARY_AMBIGUITY)"
    )

    @model_validator(mode="after")
    def validate_disagreement_fields(self) -> "CompanyIdentity":
        if self.reconciliation_state == IdentityReconciliationState.DISAGREEMENT:
            if not self.unreconciled_display_name:
                raise ValueError("unreconciled_display_name must be provided when reconciliation_state is DISAGREEMENT")
        return self


class ExtractedCompanyProfile(BaseModel):
    """
    Consolidated corporate business profile combining verified company identity,
    deterministic operational industries, customer target markets, and business orientation.
    Separates the company's operational classification from markets served as customers.
    """
    identity: CompanyIdentity = Field(..., description="Reconciled company identity preserving master exhibitor name")
    business_overview: Optional[ExtractedValue[str]] = Field(None, description="Concise synthesized business overview")
    business_orientation: BusinessOrientation = Field(
        default=BusinessOrientation.UNKNOWN,
        description="Categorization into B2B, B2C, B2B2C, or UNKNOWN"
    )
    business_orientation_confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Deterministic confidence score for business orientation"
    )
    business_orientation_evidence: List[EvidenceTuple] = Field(
        default_factory=list,
        description="Evidence records supporting business orientation classification"
    )
    operational_industries: List[ExtractedIndustry] = Field(
        default_factory=list,
        description="Operational industries of the company (at most 1 primary, up to 2 secondaries)"
    )
    target_market: Optional[ExtractedTargetMarket] = Field(
        None,
        description="Target customer markets, customer segments, and geographic scope"
    )
    is_diversified: bool = Field(
        default=False,
        description="True if company legitimately operates across multiple operational industries"
    )
    company_evidence: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Structured multi-page factual evidence bundle for downstream Agent 3 consumption"
    )
    diagnostics: List[str] = Field(
        default_factory=list,
        description="Diagnostic flags, unverified secondary notices, or classification notes"
    )

    @model_validator(mode="after")
    def validate_industry_composition(self) -> "ExtractedCompanyProfile":
        # 1. At most one primary operational industry
        primaries = [ind for ind in self.operational_industries if ind.is_primary]
        if len(primaries) > 1:
            raise ValueError(f"Company profile cannot have more than one primary industry (found {len(primaries)})")

        # 2. Maximum of two secondary operational industries
        secondaries = [ind for ind in self.operational_industries if not ind.is_primary]
        if len(secondaries) > 2:
            raise ValueError(f"Company profile cannot have more than two secondary industries (found {len(secondaries)})")

        # 3. No duplicate vertical IDs
        vertical_ids = [ind.vertical_id for ind in self.operational_industries]
        if len(vertical_ids) != len(set(vertical_ids)):
            raise ValueError(f"Duplicate vertical_id in operational_industries: {vertical_ids}")

        # 4. Secondary cannot exist without an established primary industry
        if secondaries and not primaries:
            raise ValueError("Secondary industries cannot be designated without an established primary industry")

        return self


class ExtractedBusinessProfileResult(BaseModel):
    """
    Consolidated container for business profile and offering intelligence findings
    across one or more PageArtifacts.
    """
    company_profile: ExtractedCompanyProfile = Field(
        ...,
        description="Consolidated company profile (identity, industries, orientation, target market)"
    )
    products: List[ExtractedProduct] = Field(
        default_factory=list,
        description="Extracted commercial/industrial products"
    )
    services: List[ExtractedService] = Field(
        default_factory=list,
        description="Extracted services"
    )
    solutions: List[ExtractedSolution] = Field(
        default_factory=list,
        description="Extracted enterprise/industry solutions"
    )
    unclassified_offerings: List[ExtractedUnclassifiedOffering] = Field(
        default_factory=list,
        description="Extracted offerings whose category is ambiguous"
    )
    total_offerings_detected: int = 0
    total_products_detected: int = 0
    total_services_detected: int = 0
    total_solutions_detected: int = 0

    @model_validator(mode="after")
    def sync_offering_counts(self) -> "ExtractedBusinessProfileResult":
        # Automatically populate totals if left at default 0
        if self.total_products_detected == 0:
            self.total_products_detected = len(self.products)
        if self.total_services_detected == 0:
            self.total_services_detected = len(self.services)
        if self.total_solutions_detected == 0:
            self.total_solutions_detected = len(self.solutions)
        if self.total_offerings_detected == 0:
            self.total_offerings_detected = (
                self.total_products_detected
                + self.total_services_detected
                + self.total_solutions_detected
                + len(self.unclassified_offerings)
            )
        return self


# ---------------------------------------------------------------------------
# Pipeline Integration & Execution Models (Milestone 4.4.3)
# ---------------------------------------------------------------------------

class PipelineExecutionStatus(str, Enum):
    """Overall execution status of the unified business intelligence pipeline."""
    COMPLETED = "COMPLETED"              # All extractors executed successfully
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"  # One or more non-critical extractors failed, partial result assembled
    FAILED = "FAILED"                    # Critical pipeline or input failure preventing result assembly


class ExtractorStatus(BaseModel):
    """Execution status and diagnostics for an individual intelligence extractor."""
    extractor_name: str = Field(..., description="Name of the extractor (e.g. 'metadata', 'offering')")
    status: str = Field(default="SUCCESS", description="Execution outcome: SUCCESS, FAILED, or SKIPPED")
    error_message: Optional[str] = Field(None, description="Captured exception details if failed")
    items_extracted: int = Field(default=0, description="Count of discrete intelligence items extracted")


class UnifiedBusinessIntelligenceResult(BaseModel):
    """
    Unified result container for the complete Phase 4 Business Intelligence pipeline.
    Combines company profile & offerings (4.4), contacts & social (4.3),
    locations & physical offices (4.3), technologies (4.2), and metadata (4.1).
    """
    master_exhibitor_name: str = Field(..., description="Authoritative master exhibitor reference name from Agent 1")
    target_url: Optional[str] = Field(None, description="Target crawled website URL")
    business_profile: ExtractedBusinessProfileResult = Field(..., description="Consolidated business profile, identity, industries, and offerings")
    contacts: ExtractedContactResult = Field(default_factory=ExtractedContactResult, description="Public business emails, phones, and social links")
    locations: ExtractedLocationResult = Field(default_factory=ExtractedLocationResult, description="Physical business locations and addresses")
    technologies: ExtractedTechnologyResult = Field(default_factory=ExtractedTechnologyResult, description="Detected technology stack and infrastructure")
    metadata: ExtractedMetadataResult = Field(default_factory=ExtractedMetadataResult, description="Raw structured metadata, Open Graph, and meta tags")
    pipeline_status: PipelineExecutionStatus = Field(default=PipelineExecutionStatus.COMPLETED, description="Overall pipeline execution status")
    extractor_statuses: Dict[str, ExtractorStatus] = Field(default_factory=dict, description="Per-extractor execution status records")
    errors: List[str] = Field(default_factory=list, description="Diagnostic and recoverable error logs")
    extracted_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="UTC extraction timestamp")

    @property
    def identity(self) -> CompanyIdentity:
        return self.business_profile.company_profile.identity

    @property
    def company_profile(self) -> ExtractedCompanyProfile:
        return self.business_profile.company_profile

    @property
    def products(self) -> List[ExtractedProduct]:
        return self.business_profile.products

    @property
    def services(self) -> List[ExtractedService]:
        return self.business_profile.services

    @property
    def solutions(self) -> List[ExtractedSolution]:
        return self.business_profile.solutions

    @property
    def unclassified_offerings(self) -> List[ExtractedUnclassifiedOffering]:
        return self.business_profile.unclassified_offerings

    @property
    def emails(self) -> List[ExtractedEmail]:
        return self.contacts.emails

    @property
    def phones(self) -> List[ExtractedPhone]:
        return self.contacts.phones

    @property
    def social_links(self) -> List[ExtractedSocialLink]:
        return self.contacts.social_links

    @property
    def people(self) -> List[ExtractedContactPerson]:
        return self.contacts.people

    @property
    def contact_pages(self) -> List[str]:
        return self.contacts.contact_pages

    @property
    def locations_list(self) -> List[ExtractedBusinessLocation]:
        return self.locations.locations

    @property
    def technologies_list(self) -> List[ExtractedTechnology]:
        return self.technologies.technologies


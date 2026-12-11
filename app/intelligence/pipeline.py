"""
app/intelligence/pipeline.py
Deterministic Business Profile Extraction Pipeline Integration (Milestone 4.4.3).
Orchestrates Phase 4 intelligence extractors:
- Metadata extraction (4.1)
- Technology fingerprinting (4.2)
- Contact and social extraction (4.3)
- Physical location extraction (4.3)
- Anchor B Offering extraction (4.4.2)
- Anchor C Legal entity normalization and identity reconciliation (4.4.2)
- Operational industry classification, target markets, and business orientation (4.4.1)

Guarantees:
- Authoritative master exhibitor identity immutability.
- Strict error isolation: partial success when individual extractors fail.
- Verifiable evidence provenance preservation.
- Idempotent and deterministic in-memory execution without network requests or LLMs.
"""

from datetime import datetime, timezone
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from app.crawler.models import CrawlJobSummary
from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.extractors.content_quality import (
    assess_text_quality,
    find_repeated_chrome_lines,
    is_placeholder_or_nav_description,
    strip_boilerplate_text,
)
from app.intelligence.extractors.legal_name_normalizer import (
    normalize_legal_name,
    reconcile_company_identity,
)
from app.intelligence.extractors.location_extractor import LocationExtractor
from app.intelligence.extractors.metadata_extractor import MetadataExtractor
from app.intelligence.extractors.offering_extractor import OfferingExtractor
from app.intelligence.extractors.technology_extractor import TechnologyExtractor
from app.intelligence.extractors.universal_company_extractor import UniversalCompanyExtractor
from app.intelligence.models import (
    BaseExtractedOffering,
    BusinessOrientation,
    CompanyIdentity,
    EvidenceTuple,
    ExtractedBusinessLocation,
    ExtractedBusinessProfileResult,
    ExtractedCompanyProfile,
    ExtractedContactResult,
    ExtractedIndustry,
    ExtractedLocationResult,
    ExtractedMetadataResult,
    ExtractedProduct,
    ExtractedService,
    ExtractedSolution,
    ExtractedTargetMarket,
    ExtractedTechnologyResult,
    ExtractedUnclassifiedOffering,
    ExtractedValue,
    ExtractionMethod,
    ExtractorStatus,
    IdentityReconciliationState,
    IndustryClassificationType,
    PageArtifact,
    PipelineExecutionStatus,
    UnifiedBusinessIntelligenceResult,
)

logger = logging.getLogger(__name__)

# ============================================================================
# DETERMINISTIC INDUSTRY TAXONOMY & KEYWORD MAPPINGS
# ============================================================================

VERTICAL_TAXONOMY: Dict[str, Tuple[str, frozenset[str]]] = {
    "V01": (
        "Information Technology & Software",
        frozenset({
            "software", "saas", "cloud", "platform", "cybersecurity", "ai",
            "machine learning", "it services", "data analytics", "database",
            "developer tools", "application", "crm", "erp", "computing"
        }),
    ),
    "V02": (
        "Healthcare & Medical Technology",
        frozenset({
            "medical", "healthcare", "diagnostic", "clinical", "pharmaceutical",
            "biotechnology", "telemedicine", "hospital", "patient care", "devices"
        }),
    ),
    "V03": (
        "Industrial Manufacturing & Machinery",
        frozenset({
            "manufacturing", "machinery", "robotics", "robot", "automation",
            "cnc", "laser cutting", "cnc cutting", "metal cutting", "pumps", "industrial", "fabrication",
            "equipment", "hardware", "engineering", "sensor", "actuator"
        }),
    ),
    "V04": (
        "Telecommunications & Networking",
        frozenset({
            "telecommunications", "telecom", "networking", "5g", "iot",
            "connectivity", "wireless", "broadband", "router", "switch",
            "modbus", "can bus", "telemetry"
        }),
    ),
    "V06": (
        "Energy, Utilities & Clean Technology",
        frozenset({
            "energy", "solar", "clean tech", "cleantech", "renewable", "power",
            "utilities", "grid", "smart grid", "battery", "storage", "hydro"
        }),
    ),
    "V07": (
        "Food & Beverage",
        frozenset({
            "food", "beverage", "beverages", "dairy", "bakery", "snack", "snacks",
            "coffee", "tea", "spices", "confectionery", "edible", "nutrition", "organic food"
        }),
    ),
    "V08": (
        "Agriculture & Agribusiness",
        frozenset({
            "agriculture", "agricultural", "agribusiness", "farming", "crop", "crops",
            "seeds", "fertilizer", "irrigation", "horticulture", "livestock", "grain"
        }),
    ),
    "V09": (
        "Packaging & Materials",
        frozenset({
            "packaging", "corrugated", "carton", "cartons", "bottles", "closures",
            "pouch", "pouches", "shrink wrap", "labeling", "blister pack", "containers"
        }),
    ),
    "V10": (
        "Chemicals & Pharmaceuticals",
        frozenset({
            "chemical", "chemicals", "pharmaceutical", "pharmaceuticals", "api",
            "formulation", "reagent", "solvents", "polymers", "petrochemical", "specialty chemicals"
        }),
    ),
    "V11": (
        "Home & Consumer Goods",
        frozenset({
            "kitchenware", "cutting board", "cutting boards", "homeware", "furniture",
            "tableware", "cookware", "household", "decor", "home decor", "home décor",
            "scarf", "scarves", "shawl", "shawls", "bags", "handicraft", "handicrafts",
            "textile", "textiles", "apparel", "garments", "cushions", "embroidery", "personal care"
        }),
    ),
    "V12": (
        "Logistics & Transportation",
        frozenset({
            "logistics", "freight", "shipping", "warehousing", "supply chain",
            "cargo", "courier", "fleet", "transportation", "cold chain", "customs"
        }),
    ),
    "V13": (
        "Construction & Building Materials",
        frozenset({
            "construction", "building materials", "cement", "concrete", "steel",
            "architecture", "infrastructure", "roofing", "flooring", "plumbing", "hvac"
        }),
    ),
    "V14": (
        "Retail & E-Commerce",
        frozenset({
            "retail", "ecommerce", "e-commerce", "online store", "marketplace",
            "wholesale", "merchandise", "consumer retail"
        }),
    ),
    "V15": (
        "Professional & Business Consulting",
        frozenset({
            "consulting", "advisory", "audit", "tax", "legal services",
            "management consulting", "hr consulting", "staffing", "recruitment", "business services"
        }),
    ),
}

# B2B Orientation Keywords
B2B_KEYWORDS = frozenset({
    "enterprise", "commercial", "industrial", "oem", "business", "manufacturers",
    "b2b", "distributor", "corporate", "supply chain", "partner", "consulting",
    "professional services", "custom engineering", "solution for"
})

# B2C Orientation Keywords
B2C_KEYWORDS = frozenset({
    "consumer", "retail", "personal", "home use", "individual", "shopper",
    "residential", "family", "lifestyle", "shop online", "cart"
})


class BusinessProfilePipeline:
    """
    Unified extraction pipeline orchestrator.
    Processes crawled PageArtifacts alongside authoritative Agent 1 identity data,
    producing a complete, validated UnifiedBusinessIntelligenceResult.

    DETERMINISM & IDEMPOTENCY CONTRACT:
    1. Business Intelligence Determinism:
       Given identical PageArtifacts and master exhibitor name, all business entities
       (products, services, solutions, unclassified offerings, contact emails, phones,
       social profiles, physical locations, technology stack, operational industries,
       target markets, and business orientation) are 100% deterministic and equivalent.
    2. Stable Result Ordering:
       Offerings are sorted lexicographically by casefolded name (`name.casefold()`) to
       guarantee stable output sequences regardless of page traversal order.
    3. Operational Metadata vs. Business Intelligence:
       Operational audit timestamps (`extracted_at`, `detected_at`) naturally record the
       exact UTC wall-clock time of execution. Consequently, two consecutive executions
       on identical inputs produce semantically equivalent business intelligence but
       will differ byte-for-byte in raw serialized JSON due to operational timestamps.
    4. Subsystem Isolation:
       Every extraction subsystem executes within an isolated failure boundary. Partial
       success is emitted when one or more subsystems fail while others succeed.
    """

    @classmethod
    def calculate_pipeline_status(
        cls,
        extractor_statuses: Dict[str, ExtractorStatus],
    ) -> PipelineExecutionStatus:
        """
        Calculates the explicit overall pipeline execution status:
        - COMPLETED: all evaluated meaningful subsystems completed successfully.
        - PARTIAL_SUCCESS: at least one meaningful subsystem succeeded and at least one failed.
        - FAILED: all meaningful extraction subsystems failed (zero succeeded).

        Optional or skipped subsystems (status == 'SKIPPED') are excluded from failure calculations.
        """
        evaluated = [s for s in extractor_statuses.values() if s.status != "SKIPPED"]
        if not evaluated:
            return PipelineExecutionStatus.COMPLETED

        failed_count = sum(1 for s in evaluated if s.status == "FAILED")
        success_count = sum(1 for s in evaluated if s.status == "SUCCESS")

        if failed_count == 0:
            return PipelineExecutionStatus.COMPLETED
        elif success_count == 0:
            return PipelineExecutionStatus.FAILED
        else:
            return PipelineExecutionStatus.PARTIAL_SUCCESS

    @classmethod
    def run(
        cls,
        crawl_job: Any,
        master_exhibitor_name: str,
        master_category: Optional[str] = None,
    ) -> UnifiedBusinessIntelligenceResult:
        """
        Executes the extraction pipeline from a completed CrawlJobSummary.
        """
        if not crawl_job:
            raise ValueError("crawl_job must not be None")

        target_url = crawl_job.target_url or crawl_job.final_landing_url
        artifacts = crawl_job.artifacts or []
        return cls.run_from_artifacts(
            artifacts=artifacts,
            master_exhibitor_name=master_exhibitor_name,
            target_url=target_url,
            master_category=master_category,
        )

    @classmethod
    def run_from_artifacts(
        cls,
        artifacts: List[PageArtifact],
        master_exhibitor_name: str,
        target_url: Optional[str] = None,
        master_category: Optional[str] = None,
    ) -> UnifiedBusinessIntelligenceResult:
        """
        Executes the extraction pipeline directly from a list of PageArtifacts.
        Preserves authoritative master exhibitor identity and isolates extractor failures.
        """
        # 1. Mandatory Input Validation
        if master_exhibitor_name is None or not master_exhibitor_name.strip():
            raise ValueError("master_exhibitor_name must be a non-empty string")
        if artifacts is None:
            raise ValueError("artifacts must not be None")

        cleaned_master = master_exhibitor_name.strip()
        extractor_statuses: Dict[str, ExtractorStatus] = {}
        error_logs: List[str] = []

        # Default source url if not provided
        effective_target_url = target_url
        if not effective_target_url and artifacts:
            effective_target_url = artifacts[0].final_url or artifacts[0].requested_url

        # 2. Extractor A: Metadata Extraction (Milestone 4.1)
        metadata_result = ExtractedMetadataResult()
        try:
            metadata_result = MetadataExtractor.extract_from_artifacts(artifacts)
            total_items = (
                len(metadata_result.organizations)
                + len(metadata_result.products)
                + len(metadata_result.addresses)
                + len(metadata_result.open_graph)
            )
            extractor_statuses["metadata"] = ExtractorStatus(
                extractor_name="metadata",
                status="SUCCESS",
                items_extracted=total_items,
            )
        except Exception as e:
            logger.error("MetadataExtractor failure: %s", e, exc_info=True)
            error_msg = f"MetadataExtractor: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["metadata"] = ExtractorStatus(
                extractor_name="metadata",
                status="FAILED",
                error_message=error_msg,
            )

        # 3. Extractor B: Technology Fingerprinting (Milestone 4.2)
        technology_result = ExtractedTechnologyResult()
        try:
            technology_result = TechnologyExtractor.extract_from_artifacts(artifacts)
            extractor_statuses["technology"] = ExtractorStatus(
                extractor_name="technology",
                status="SUCCESS",
                items_extracted=len(technology_result.technologies),
            )
        except Exception as e:
            logger.error("TechnologyExtractor failure: %s", e, exc_info=True)
            error_msg = f"TechnologyExtractor: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["technology"] = ExtractorStatus(
                extractor_name="technology",
                status="FAILED",
                error_message=error_msg,
            )

        # 4. Extractor C: Contact Intelligence (Milestone 4.3)
        contact_result = ExtractedContactResult()
        try:
            contact_result = ContactExtractor.extract_from_artifacts(artifacts)
            total_items = (
                len(contact_result.emails)
                + len(contact_result.phones)
                + len(contact_result.social_links)
            )
            extractor_statuses["contact"] = ExtractorStatus(
                extractor_name="contact",
                status="SUCCESS",
                items_extracted=total_items,
            )
        except Exception as e:
            logger.error("ContactExtractor failure: %s", e, exc_info=True)
            error_msg = f"ContactExtractor: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["contact"] = ExtractorStatus(
                extractor_name="contact",
                status="FAILED",
                error_message=error_msg,
            )

        # 5. Extractor D: Location Intelligence (Milestone 4.3)
        location_result = ExtractedLocationResult()
        try:
            location_result = LocationExtractor.extract_from_artifacts(artifacts)
            extractor_statuses["location"] = ExtractorStatus(
                extractor_name="location",
                status="SUCCESS",
                items_extracted=len(location_result.locations),
            )
        except Exception as e:
            logger.error("LocationExtractor failure: %s", e, exc_info=True)
            error_msg = f"LocationExtractor: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["location"] = ExtractorStatus(
                extractor_name="location",
                status="FAILED",
                error_message=error_msg,
            )

        # 6. Extractor E: Offerings (Products, Services, Solutions, Unclassified) (Milestone 4.4.2)
        raw_offerings: List[BaseExtractedOffering] = []
        try:
            raw_offerings = OfferingExtractor.extract_from_artifacts(
                artifacts,
                master_exhibitor_name=cleaned_master,
            )
            extractor_statuses["offering"] = ExtractorStatus(
                extractor_name="offering",
                status="SUCCESS",
                items_extracted=len(raw_offerings),
            )
        except Exception as e:
            logger.error("OfferingExtractor failure: %s", e, exc_info=True)
            error_msg = f"OfferingExtractor: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["offering"] = ExtractorStatus(
                extractor_name="offering",
                status="FAILED",
                error_message=error_msg,
            )

        # Partition offerings deterministically by subclass and sort stably by name
        products: List[ExtractedProduct] = sorted(
            [o for o in raw_offerings if isinstance(o, ExtractedProduct)],
            key=lambda x: x.name.casefold(),
        )
        services: List[ExtractedService] = sorted(
            [o for o in raw_offerings if isinstance(o, ExtractedService)],
            key=lambda x: x.name.casefold(),
        )
        solutions: List[ExtractedSolution] = sorted(
            [o for o in raw_offerings if isinstance(o, ExtractedSolution)],
            key=lambda x: x.name.casefold(),
        )
        unclassified_offerings: List[ExtractedUnclassifiedOffering] = sorted(
            [o for o in raw_offerings if isinstance(o, ExtractedUnclassifiedOffering)],
            key=lambda x: x.name.casefold(),
        )

        # 7. Identity Reconciliation (Anchor C)
        identity = cls._reconcile_identity(
            master_name=cleaned_master,
            metadata=metadata_result,
            artifacts=artifacts,
            extractor_statuses=extractor_statuses,
            error_logs=error_logs,
        )

        # 8. Business Overview Extraction
        overview: Optional[ExtractedValue[str]] = None
        try:
            overview = cls._extract_business_overview(
                metadata=metadata_result,
                artifacts=artifacts,
                company_name=cleaned_master,
            )
        except Exception as e:
            logger.error("Business overview extraction failure: %s", e, exc_info=True)
            error_logs.append(f"BusinessOverview: {type(e).__name__}: {str(e)}")

        # 9. Deterministic Industry Classification (Task 2 / F-02 Isolation)
        industries: List[ExtractedIndustry] = []
        is_diversified: bool = False
        industry_diag: List[str] = []
        try:
            industries, is_diversified, industry_diag = cls._classify_industries(
                offerings=raw_offerings,
                metadata=metadata_result,
                artifacts=artifacts,
                overview=overview,
                master_category=master_category,
            )
            extractor_statuses["industry"] = ExtractorStatus(
                extractor_name="industry",
                status="SUCCESS",
                items_extracted=len(industries),
            )
        except Exception as e:
            logger.error("Industry classification failure: %s", e, exc_info=True)
            error_msg = f"IndustryClassifier: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["industry"] = ExtractorStatus(
                extractor_name="industry",
                status="FAILED",
                error_message=error_msg,
            )
            industries, is_diversified, industry_diag = [], False, [f"ERROR: {str(e)}"]

        # 10. Commercial Business Orientation Classification (Task 2 / F-02 Isolation)
        orientation: BusinessOrientation = BusinessOrientation.UNKNOWN
        orientation_conf: float = 0.0
        orientation_evidence: List[EvidenceTuple] = []
        try:
            orientation, orientation_conf, orientation_evidence = cls._classify_orientation(
                offerings=raw_offerings,
                artifacts=artifacts,
            )
            extractor_statuses["orientation"] = ExtractorStatus(
                extractor_name="orientation",
                status="SUCCESS",
                items_extracted=1 if orientation != BusinessOrientation.UNKNOWN else 0,
            )
        except Exception as e:
            logger.error("Orientation classification failure: %s", e, exc_info=True)
            error_msg = f"OrientationClassifier: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["orientation"] = ExtractorStatus(
                extractor_name="orientation",
                status="FAILED",
                error_message=error_msg,
            )
            orientation, orientation_conf, orientation_evidence = BusinessOrientation.UNKNOWN, 0.0, []

        # 11. Target Market Extraction (Task 2 / F-02 Isolation)
        target_market: Optional[ExtractedTargetMarket] = None
        try:
            target_market = cls._extract_target_market(
                offerings=raw_offerings,
                locations=location_result,
                artifacts=artifacts,
            )
            items_count = 0
            if target_market:
                items_count = (
                    len(target_market.customer_segments)
                    + len(target_market.industries_served)
                    + len(target_market.geographic_markets)
                )
            extractor_statuses["target_market"] = ExtractorStatus(
                extractor_name="target_market",
                status="SUCCESS",
                items_extracted=items_count,
            )
        except Exception as e:
            logger.error("Target market extraction failure: %s", e, exc_info=True)
            error_msg = f"TargetMarketExtractor: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["target_market"] = ExtractorStatus(
                extractor_name="target_market",
                status="FAILED",
                error_message=error_msg,
            )
            target_market = None

        # 11B. Universal Multi-Page Company Evidence Bundle (Agent 3 input)
        evidence_bundle: Dict[str, Any] = UniversalCompanyExtractor.extract_evidence_bundle(
            artifacts, company_name=cleaned_master
        )
        missing_categories: List[str] = []
        if not overview or not overview.value:
            missing_categories.append("company_overview")
        if not evidence_bundle.get("history_evidence"):
            missing_categories.append("company_history")
        if not evidence_bundle.get("business_model_evidence"):
            missing_categories.append("business_model")
        if not raw_offerings:
            missing_categories.append("products_and_services")
        if not industries:
            missing_categories.append("industries")
        if not evidence_bundle.get("certification_evidence"):
            missing_categories.append("certifications")
        if not (location_result and location_result.locations):
            missing_categories.append("locations")
        if not (contact_result and contact_result.people):
            missing_categories.append("leadership")
        evidence_bundle["best_overview"] = (
            {
                "value": overview.value,
                "source_url": overview.evidence.source_url,
                "extraction_method": overview.evidence.extraction_method.value,
                "confidence": overview.evidence.heuristic_score,
            }
            if overview and overview.value
            else None
        )
        evidence_bundle["product_service_evidence"] = [
            {
                "fact_category": "products_and_services",
                "value": off.name,
                "offering_type": getattr(off, "offering_type", "PRODUCT"),
                "source_url": off.source_pages[0] if off.source_pages else effective_target_url,
                "confidence": round(float(off.confidence), 2),
            }
            for off in raw_offerings[:30]
        ]
        evidence_bundle["industry_evidence"] = [
            {
                "fact_category": "industries",
                "value": ind.vertical_name,
                "classification_type": ind.classification_type.value,
                "confidence": round(float(ind.confidence), 2),
                "evidence": [ev.supporting_text for ev in ind.evidence[:5]],
            }
            for ind in industries
        ]
        evidence_bundle["leadership_evidence"] = [
            {
                "fact_category": "leadership",
                "value": f"{p.name} ({p.job_title or p.role_category})",
                "source_url": p.source_url,
                "confidence": round(float(p.confidence), 2),
            }
            for p in (contact_result.people if contact_result else [])
        ]
        evidence_bundle["location_evidence"] = [
            {
                "fact_category": "locations",
                "value": loc.raw_address.value if loc.raw_address else "",
                "city": loc.locality.value if loc.locality else None,
                "region": loc.region.value if loc.region else None,
                "country": loc.country.value if loc.country else None,
                "postal_code": loc.postal_code.value if loc.postal_code else None,
                "source_url": loc.evidence[0].source_url if loc.evidence else effective_target_url,
            }
            for loc in (location_result.locations if location_result else [])
        ]
        evidence_bundle["missing_categories"] = missing_categories

        # 12. Assemble ExtractedCompanyProfile
        company_profile = ExtractedCompanyProfile(
            identity=identity,
            business_overview=overview,
            business_orientation=orientation,
            business_orientation_confidence=orientation_conf,
            business_orientation_evidence=orientation_evidence,
            operational_industries=industries,
            target_market=target_market,
            is_diversified=is_diversified,
            company_evidence=evidence_bundle,
            diagnostics=industry_diag,
        )

        # 13. Assemble ExtractedBusinessProfileResult
        business_profile_result = ExtractedBusinessProfileResult(
            company_profile=company_profile,
            products=products,
            services=services,
            solutions=solutions,
            unclassified_offerings=unclassified_offerings,
        )

        # 14. Determine Overall Pipeline Execution Status (Task 1 / F-01 Hardening)
        pipeline_status = cls.calculate_pipeline_status(extractor_statuses)

        # 13. Assemble Final Unified Result
        return UnifiedBusinessIntelligenceResult(
            master_exhibitor_name=cleaned_master,
            target_url=effective_target_url,
            business_profile=business_profile_result,
            contacts=contact_result,
            locations=location_result,
            technologies=technology_result,
            metadata=metadata_result,
            pipeline_status=pipeline_status,
            extractor_statuses=extractor_statuses,
            errors=error_logs,
        )

    # ========================================================================
    # PRIVATE PIPELINE SUBSYSTEM HELPERS
    # ========================================================================

    @classmethod
    def _reconcile_identity(
        cls,
        master_name: str,
        metadata: ExtractedMetadataResult,
        artifacts: List[PageArtifact],
        extractor_statuses: Dict[str, ExtractorStatus],
        error_logs: List[str],
    ) -> CompanyIdentity:
        """Discovers declared company names and reconciles with authoritative master name."""
        try:
            declared_name: Optional[ExtractedValue[str]] = None
            legal_name: Optional[ExtractedValue[str]] = None
            trading_names: List[ExtractedValue[str]] = []

            # 1. Structured Organization metadata from Schema.org
            for org in metadata.organizations:
                if org.name and not declared_name:
                    declared_name = org.name
                if org.legal_name and not legal_name:
                    legal_name = org.legal_name

            # 2. Open Graph fallback
            if not declared_name and "og:site_name" in metadata.open_graph:
                declared_name = metadata.open_graph["og:site_name"]

            # 3. Standard meta author / application-name fallback
            if not declared_name and "application-name" in metadata.standard_meta:
                declared_name = metadata.standard_meta["application-name"]

            # 4. Heading or Title fallback from artifacts
            if not declared_name:
                for art in artifacts:
                    title = art.meta_tags.get("title") or art.meta_tags.get("twitter:title")
                    if title and " - " in title:
                        clean_brand = title.split(" - ")[-1].strip()
                        if 2 <= len(clean_brand) <= 60:
                            source_url = art.final_url or art.requested_url
                            declared_name = ExtractedValue(
                                value=clean_brand,
                                evidence=EvidenceTuple(
                                    source_url=source_url,
                                    supporting_text=f"Title brand suffix: {clean_brand}",
                                    extraction_method=ExtractionMethod.META_TAG,
                                    heuristic_score=0.70,
                                    is_directly_observed=True,
                                ),
                            )
                            break

            identity = reconcile_company_identity(
                master_exhibitor_name=master_name,
                website_declared_name=declared_name,
                legal_name=legal_name,
                trading_names=trading_names if trading_names else None,
            )
            extractor_statuses["identity"] = ExtractorStatus(
                extractor_name="identity",
                status="SUCCESS",
                items_extracted=1,
            )
            return identity

        except Exception as e:
            logger.error("Identity reconciliation failure: %s", e, exc_info=True)
            error_msg = f"IdentityReconciliation: {type(e).__name__}: {str(e)}"
            error_logs.append(error_msg)
            extractor_statuses["identity"] = ExtractorStatus(
                extractor_name="identity",
                status="FAILED",
                error_message=error_msg,
            )
            return CompanyIdentity(
                master_exhibitor_name=master_name,
                reconciliation_state=IdentityReconciliationState.STANDALONE,
                diagnostics=[f"RECONCILIATION_ERROR: {str(e)}"],
            )

    @classmethod
    def _extract_business_overview(
        cls,
        metadata: ExtractedMetadataResult,
        artifacts: List[PageArtifact],
        company_name: Optional[str] = None,
    ) -> Optional[ExtractedValue[str]]:
        """Extracts synthesized business overview description with verified provenance and quality gating."""
        def _is_good_meta(val: Optional[str]) -> bool:
            if not val or is_placeholder_or_nav_description(val, company_name=company_name):
                return False
            qa = assess_text_quality(val, company_name=company_name)
            return qa.is_acceptable

        # 1. Organization description in Schema.org
        for org in metadata.organizations:
            if org.description and org.description.value and _is_good_meta(org.description.value):
                return org.description

        # 2. Open Graph description
        if "og:description" in metadata.open_graph and _is_good_meta(metadata.open_graph["og:description"].value):
            return metadata.open_graph["og:description"]

        # 3. Standard meta description
        if "description" in metadata.standard_meta and _is_good_meta(metadata.standard_meta["description"].value):
            return metadata.standard_meta["description"]

        # 4. Artifact meta tags fallback (only substantive, non-placeholder descriptions)
        for art in artifacts:
            desc = art.meta_tags.get("description")
            if desc and _is_good_meta(desc):
                source_url = art.final_url or art.requested_url
                return ExtractedValue(
                    value=desc.strip(),
                    evidence=EvidenceTuple(
                        source_url=source_url,
                        supporting_text=f'<meta name="description" content="{desc.strip()}">',
                        extraction_method=ExtractionMethod.META_TAG,
                        heuristic_score=0.80,
                        is_directly_observed=True,
                    ),
                )

        # 5. Substantive paragraph fallback from Homepage, About/Company, and Contact pages
        return cls._extract_body_overview_fallback(artifacts, company_name=company_name)

    @classmethod
    def _extract_body_overview_fallback(
        cls,
        artifacts: List[PageArtifact],
        company_name: Optional[str] = None,
    ) -> Optional[ExtractedValue[str]]:
        """
        Extracts a clean, substantive company description from Homepage, About/Company,
        or Contact clean_body_text after stripping repeated chrome & boilerplate.
        """
        if not artifacts:
            return None

        repeated_chrome = find_repeated_chrome_lines(
            [getattr(a, "clean_body_text", "") or "" for a in artifacts],
            min_pages=3,
        )

        def _is_about_page(art: PageArtifact) -> bool:
            pt = (getattr(art, "page_type", "") or "").lower()
            url = (art.final_url or art.requested_url or "").lower()
            return pt == "about" or any(seg in url for seg in ("/about", "/company", "/who-we-are", "/our-story", "/profile"))

        def _is_home_page(art: PageArtifact) -> bool:
            pt = (getattr(art, "page_type", "") or "").lower()
            if pt in ("home", "homepage"):
                return True
            url = (art.final_url or art.requested_url or "").rstrip("/")
            path = url.split("://", 1)[-1]
            return "/" not in path and getattr(art, "crawl_depth", 1) == 0

        def _is_contact_page(art: PageArtifact) -> bool:
            pt = (getattr(art, "page_type", "") or "").lower()
            url = (art.final_url or art.requested_url or "").lower()
            return pt == "contact" or "/contact" in url

        about_pages = [a for a in artifacts if _is_about_page(a)]
        home_pages = [a for a in artifacts if _is_home_page(a) and a not in about_pages]
        contact_pages = [a for a in artifacts if _is_contact_page(a) and a not in about_pages and a not in home_pages]

        for candidate_group in (about_pages, home_pages, contact_pages):
            for art in candidate_group:
                raw_text = strip_boilerplate_text(
                    (getattr(art, "clean_body_text", "") or "").strip(),
                    repeated_lines=repeated_chrome,
                )
                if len(raw_text) < 30:
                    continue

                # Split into line/sentence chunks and filter via universal content quality
                raw_chunks = re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z0-9])", raw_text)
                seen_chunks: Set[str] = set()
                clean_chunks: List[str] = []

                for chunk in raw_chunks:
                    norm = re.sub(r"\s+", " ", chunk).strip()
                    if norm.count("|") >= 2 or norm.count("•") >= 3:
                        continue
                    qa = assess_text_quality(norm, company_name=company_name)
                    if not qa.is_acceptable:
                        continue
                    dedup_key = norm.lower().rstrip(".,;:!?")
                    if dedup_key in seen_chunks:
                        continue
                    seen_chunks.add(dedup_key)
                    clean_chunks.append(norm)
                    if len(" ".join(clean_chunks)) >= 220:
                        break

                if clean_chunks:
                    combined = " ".join(clean_chunks)
                    if len(combined) > 250:
                        trimmed = combined[:247].rsplit(" ", 1)[0].rstrip(",;:-")
                        combined = f"{trimmed}..."
                    source_url = art.final_url or art.requested_url
                    return ExtractedValue(
                        value=combined,
                        evidence=EvidenceTuple(
                            source_url=source_url,
                            supporting_text=combined[:500],
                            extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                            heuristic_score=0.72,
                            is_directly_observed=True,
                        ),
                    )

        return None

    @classmethod
    def _classify_industries(
        cls,
        offerings: List[BaseExtractedOffering],
        metadata: ExtractedMetadataResult,
        artifacts: List[PageArtifact],
        overview: Optional[ExtractedValue[str]] = None,
        master_category: Optional[str] = None,
    ) -> Tuple[List[ExtractedIndustry], bool, List[str]]:
        """
        Deterministically classifies operational industries based on offering, metadata,
        business overview, page headings/body text, and optional Agent 1 category signals.
        Applies confidence gating (>= 0.75 for Primary, >= 0.70 for Secondary) and detects diversification.
        """
        vertical_scores: Dict[str, Tuple[float, List[EvidenceTuple]]] = {}

        # Aggregate evidence text across offerings, metadata, overview, page content, and Agent 1 category
        text_corpus: List[Tuple[str, str, ExtractionMethod, float, bool]] = []
        for off in offerings:
            src = off.source_pages[0] if off.source_pages else "https://example.com"
            text_corpus.append((off.name, src, ExtractionMethod.REGEX_BODY_TEXT, max(0.75, off.confidence), True))
            if off.description:
                text_corpus.append((off.description, src, ExtractionMethod.REGEX_BODY_TEXT, max(0.72, off.confidence * 0.9), True))

        for org in metadata.organizations:
            if org.description and org.description.value:
                text_corpus.append((org.description.value, org.description.evidence.source_url, org.description.evidence.extraction_method, 0.85, True))

        if overview and overview.value:
            text_corpus.append((overview.value, overview.evidence.source_url, overview.evidence.extraction_method, 0.78, True))

        repeated_chrome = find_repeated_chrome_lines(
            [getattr(a, "clean_body_text", "") or "" for a in (artifacts or [])],
            min_pages=3,
        )

        for art in (artifacts or [])[:5]:
            src = art.final_url or art.requested_url
            if art.title:
                text_corpus.append((art.title, src, ExtractionMethod.META_TAG, 0.72, False))
            if art.headings:
                text_corpus.append((" ".join(art.headings[:15]), src, ExtractionMethod.DOM_MARKER, 0.72, False))
            if art.clean_body_text:
                cleaned_body = strip_boilerplate_text(art.clean_body_text, repeated_lines=repeated_chrome)
                if cleaned_body:
                    text_corpus.append((cleaned_body[:2500], src, ExtractionMethod.REGEX_BODY_TEXT, 0.70, False))

        if master_category and str(master_category).strip():
            fallback_src = (artifacts[0].final_url or artifacts[0].requested_url) if artifacts else "agent1://exhibitor"
            text_corpus.append((str(master_category).strip(), fallback_src, ExtractionMethod.META_TAG, 0.65, False))

        for v_id, (v_name, keywords) in VERTICAL_TAXONOMY.items():
            matched_evidence: List[EvidenceTuple] = []
            distinct_keywords: Set[str] = set()
            has_strong_source = False

            for text, src, method, base_score, is_strong in text_corpus:
                low_text = text.lower()
                matches = [kw for kw in keywords if re.search(r"\b" + re.escape(kw) + r"\b", low_text)]
                if matches:
                    distinct_keywords.update(matches)
                    if is_strong and base_score >= 0.75:
                        has_strong_source = True
                    ev = EvidenceTuple(
                        source_url=src,
                        supporting_text=f"Keyword match for {v_name}: {', '.join(matches[:3])}",
                        extraction_method=method,
                        heuristic_score=round(base_score, 2),
                        is_directly_observed=True,
                    )
                    matched_evidence.append(ev)

            if matched_evidence:
                # Require >= 2 distinct keywords or a strong offering/org/overview signal (never 1 generic word repeated across pages)
                if len(distinct_keywords) < 2 and not has_strong_source:
                    continue
                max_score = max(ev.heuristic_score for ev in matched_evidence)
                boost = 0.08 if (len(distinct_keywords) >= 2 and len(matched_evidence) >= 2) else (0.05 if len(matched_evidence) >= 2 else 0.0)
                final_conf = min(0.95, round(max_score + boost, 2))
                vertical_scores[v_id] = (final_conf, matched_evidence)

        # Sort verticals by confidence descending
        sorted_verticals = sorted(
            vertical_scores.items(),
            key=lambda item: item[1][0],
            reverse=True,
        )

        industries: List[ExtractedIndustry] = []
        diagnostics: List[str] = []

        if sorted_verticals:
            top_vid, (top_conf, top_ev) = sorted_verticals[0]
            if top_conf >= 0.75:
                top_name = VERTICAL_TAXONOMY[top_vid][0]
                primary_ind = ExtractedIndustry(
                    vertical_id=top_vid,
                    vertical_name=top_name,
                    classification_type=IndustryClassificationType.PRIMARY,
                    is_primary=True,
                    confidence=top_conf,
                    evidence=top_ev,
                    diagnostics=[f"PRIMARY: Validated operational vertical based on {len(top_ev)} evidence signals"],
                )
                industries.append(primary_ind)

                # Secondary industries (at most 2 secondaries, confidence >= 0.70)
                for sec_vid, (sec_conf, sec_ev) in sorted_verticals[1:3]:
                    if sec_conf >= 0.70:
                        sec_name = VERTICAL_TAXONOMY[sec_vid][0]
                        sec_ind = ExtractedIndustry(
                            vertical_id=sec_vid,
                            vertical_name=sec_name,
                            classification_type=IndustryClassificationType.SECONDARY,
                            is_primary=False,
                            confidence=sec_conf,
                            evidence=sec_ev,
                            diagnostics=[f"SECONDARY: Corroborated operational vertical with confidence {sec_conf}"],
                        )
                        industries.append(sec_ind)

        is_diversified = len(industries) > 1
        if is_diversified:
            diagnostics.append(f"DIVERSIFIED: Company operates across {len(industries)} distinct industrial verticals")

        return industries, is_diversified, diagnostics

    @classmethod
    def _classify_orientation(
        cls,
        offerings: List[BaseExtractedOffering],
        artifacts: List[PageArtifact],
    ) -> Tuple[BusinessOrientation, float, List[EvidenceTuple]]:
        """Classifies commercial business orientation (B2B, B2C, B2B2C, or UNKNOWN)."""
        b2b_matches: List[EvidenceTuple] = []
        b2c_matches: List[EvidenceTuple] = []

        # Analyze offerings
        for off in offerings:
            src = off.source_pages[0] if off.source_pages else "https://example.com"
            low_name = off.name.lower()
            if any(re.search(r"\b" + re.escape(kw) + r"\b", low_name) for kw in B2B_KEYWORDS):
                b2b_matches.append(
                    EvidenceTuple(
                        source_url=src,
                        supporting_text=f"B2B indicator in offering: {off.name}",
                        extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                        heuristic_score=0.80,
                        is_directly_observed=True,
                    )
                )
            if any(re.search(r"\b" + re.escape(kw) + r"\b", low_name) for kw in B2C_KEYWORDS):
                b2c_matches.append(
                    EvidenceTuple(
                        source_url=src,
                        supporting_text=f"B2C indicator in offering: {off.name}",
                        extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                        heuristic_score=0.80,
                        is_directly_observed=True,
                    )
                )

        if b2b_matches and b2c_matches:
            evidence = (b2b_matches + b2c_matches)[:5]
            return BusinessOrientation.B2B2C, 0.85, evidence
        elif b2b_matches:
            return BusinessOrientation.B2B, 0.85, b2b_matches[:5]
        elif b2c_matches:
            return BusinessOrientation.B2C, 0.80, b2c_matches[:5]

        # Default fallback
        return BusinessOrientation.UNKNOWN, 0.0, []

    @classmethod
    def _extract_target_market(
        cls,
        offerings: List[BaseExtractedOffering],
        locations: ExtractedLocationResult,
        artifacts: List[PageArtifact],
    ) -> Optional[ExtractedTargetMarket]:
        """Separates client industries served and geographic scope from company operational verticals."""
        customer_segments: List[ExtractedValue[str]] = []
        industries_served: List[ExtractedValue[str]] = []
        geographic_markets: List[ExtractedValue[str]] = []
        evidence_list: List[EvidenceTuple] = []

        # Client industries served (e.g. from vertical solutions: "Telemetry Solution for Hospitals")
        seen_industries: Set[str] = set()
        for off in offerings:
            if isinstance(off, ExtractedSolution):
                target_match = re.search(r"\b(?:for|in)\s+([A-Z][a-zA-Z\s]+)$", off.name)
                if target_match:
                    client_ind = target_match.group(1).strip()
                    if client_ind and client_ind.lower() not in seen_industries and len(client_ind) >= 3:
                        seen_industries.add(client_ind.lower())
                        src = off.source_pages[0] if off.source_pages else "https://example.com"
                        ev = EvidenceTuple(
                            source_url=src,
                            supporting_text=f"Client vertical served by {off.name}: {client_ind}",
                            extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                            heuristic_score=0.80,
                            is_directly_observed=True,
                        )
                        industries_served.append(ExtractedValue(value=client_ind, evidence=ev))
                        evidence_list.append(ev)

        # Geographic markets from physical declared business locations
        seen_countries: Set[str] = set()
        for loc in locations.locations:
            if loc.country and loc.country.value:
                country_name = loc.country.value.strip()
                if country_name.lower() not in seen_countries:
                    seen_countries.add(country_name.lower())
                    geographic_markets.append(loc.country)
                    evidence_list.extend(loc.evidence[:1])

        if not (customer_segments or industries_served or geographic_markets):
            return None

        return ExtractedTargetMarket(
            customer_segments=customer_segments,
            industries_served=industries_served,
            geographic_markets=geographic_markets,
            evidence=evidence_list,
        )

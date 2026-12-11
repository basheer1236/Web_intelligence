"""
app/intelligence/orchestrator.py
Milestone 4.4.4.2: End-to-end persistence coordinator for website intelligence.
Orchestrates crawler execution, fenced telemetry persistence (Tx 2),
intelligence extraction (BusinessProfilePipeline), and monotonic profile promotion (Tx 3).
"""

from datetime import datetime, timezone
import logging
import re
from typing import Any, Dict, List, Optional
import uuid

from app.core.error_classifier import is_retryable
from app.core.exceptions import (
    FencingError,
    JobMismatchError,
    OwnershipViolationError,
    SequenceCollisionError,
    WebsiteIntelError,
)
from app.crawler.crawler import BoundedWebsiteCrawler
from app.crawler.models import CrawlJobSummary
from app.db.contracts import (
    ContactItem,
    CrawlTelemetryBatch,
    CrawlTelemetryPageItem,
    IndustryItem,
    JobFencingToken,
    LocationItem,
    OfferingItem,
    ProfileFinalizationRequest,
    TechnologyStackItem,
)
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.models import (
    ExtractedProduct,
    ExtractedService,
    ExtractedSolution,
    ExtractedUnclassifiedOffering,
    PageArtifact,
    PipelineExecutionStatus,
    UnifiedBusinessIntelligenceResult,
)
from app.intelligence.pipeline import BusinessProfilePipeline
from app.intelligence.quality import DataQualityAssessor

logger = logging.getLogger(__name__)


def _calculate_profile_confidence(
    profile: Any,
    identity: Any,
    final_technologies: Optional[List[TechnologyStackItem]] = None,
    final_contacts: Optional[List[ContactItem]] = None,
    final_locations: Optional[List[LocationItem]] = None,
    final_industries: Optional[List[IndustryItem]] = None,
    final_products: Optional[List[OfferingItem]] = None,
) -> float:
    """
    Computes an aggregate, evidence-based confidence score across extracted sections.
    Replaces defaulting to zero when business orientation is UNKNOWN while preserving
    monotonically verifiable entity scores.
    """
    scores: List[float] = []

    def _extract_score(val: Any) -> Optional[float]:
        if val is None:
            return None
        if hasattr(val, "confidence"):
            return float(val.confidence) if val.confidence is not None else None
        if hasattr(val, "confidence_score"):
            return float(val.confidence_score) if val.confidence_score is not None else None
        if hasattr(val, "evidence") and hasattr(val.evidence, "heuristic_score"):
            hs = val.evidence.heuristic_score
            return float(hs) if hs is not None else None
        return None

    # 1. Identity confidence
    if identity:
        declared_score = _extract_score(getattr(identity, "website_declared_name", None))
        legal_score = _extract_score(getattr(identity, "legal_name", None))
        if declared_score is not None:
            scores.append(declared_score)
        elif legal_score is not None:
            scores.append(legal_score)

    # 2. Business Overview confidence
    if profile:
        overview_score = _extract_score(getattr(profile, "business_overview", None))
        if overview_score is not None:
            scores.append(overview_score)

    # 3. Business Orientation confidence (if positive)
    if profile and getattr(profile, "business_orientation_confidence", None) is not None:
        if profile.business_orientation_confidence > 0.0:
            scores.append(float(profile.business_orientation_confidence))

    # 4. Technologies
    if final_technologies:
        avg_tech = sum(t.confidence_score for t in final_technologies) / len(final_technologies)
        scores.append(avg_tech)

    # 5. Contacts
    if final_contacts:
        avg_contact = sum(c.confidence_score for c in final_contacts) / len(final_contacts)
        scores.append(avg_contact)

    # 6. Locations
    if final_locations:
        avg_loc = sum(l.confidence_score for l in final_locations) / len(final_locations)
        scores.append(avg_loc)

    # 7. Industries
    if final_industries:
        avg_ind = sum(i.confidence_score for i in final_industries) / len(final_industries)
        scores.append(avg_ind)

    # 8. Products
    if final_products:
        avg_prod = sum(p.confidence_score for p in final_products) / len(final_products)
        scores.append(avg_prod)

    if not scores:
        return 0.0

    overall = sum(scores) / len(scores)
    return round(max(0.0, min(1.0, overall)), 2)


class IntelPersistenceCoordinator:
    """
    Coordinates crawling, extraction, and transactional persistence across Tx 1, Tx 2, and Tx 3.
    Guarantees strict separation of concerns, lease fencing, and data provenance.
    """

    def __init__(
        self,
        repository_writer: Optional[IntelRepositoryWriter] = None,
        crawler: Optional[BoundedWebsiteCrawler] = None,
    ):
        self.writer = repository_writer or IntelRepositoryWriter()
        self.crawler = crawler

    def coordinate_and_execute(
        self,
        exhibitor_id: str,
        master_exhibitor_name: str,
        target_url: str,
        canonical_origin: str,
        request_type: str = "NORMAL",
        operation_id: Optional[str] = None,
        worker_id: str = "worker-default",
        parent_job_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Executes end-to-end enrichment workflow:
        1. Job Coordination (Tx 1): Create or attach to active/queued job.
        2. Worker Lease Claim (Tx 1).
        3. Bounded Website Crawling.
        4. Fenced Telemetry Persistence (Tx 2).
        5. Intelligence Extraction (BusinessProfilePipeline).
        6. Profile Promotion & Child-Table Snapshot Sync (Tx 3).
        """
        # Step 1: Coordinate / Attach Job
        fencing_token, action = self.writer.create_or_attach_enrichment_job(
            exhibitor_id=exhibitor_id,
            request_type=request_type,
            operation_id=operation_id,
            target_url=target_url,
            canonical_origin=canonical_origin,
            parent_job_id=parent_job_id,
            config=config,
        )

        job_id = fencing_token.job_id

        # If already attached to existing running job or queued forced, client awaits completion
        if action in ("ATTACHED_RUNNING", "ATTACHED_QUEUED_FORCED"):
            return {
                "job_id": job_id,
                "status": "ATTACHED",
                "action": action,
                "request_sequence": fencing_token.request_sequence,
            }

        # Step 2: Claim Job Lease (Tx 1)
        active_token = self.writer.claim_specific_job_lease(
            job_id=job_id,
            worker_id=worker_id,
        )
        if not active_token or active_token.job_id != job_id:
            # Another worker claimed it or lease conflict
            return {
                "job_id": job_id,
                "status": "DISPATCHED",
                "action": action,
            }

        try:
            # Step 3: Execute Bounded Crawl
            if self.crawler:
                crawl_summary = self.crawler.crawl_company(target_url)
            else:
                crawl_summary = CrawlJobSummary(
                    exhibitor_id=exhibitor_id,
                    target_url=target_url,
                    canonical_origin=canonical_origin,
                    final_landing_url=target_url,
                    pages=[],
                    artifacts=[],
                )

            # Step 4: Persist Crawl Telemetry (Tx 2)
            telemetry_pages = [
                CrawlTelemetryPageItem(
                    url=p.url,
                    page_type=p.page_type,
                    http_status=p.http_status,
                    crawl_depth=p.crawl_depth,
                    content_hash=p.content_hash or "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                    raw_content_length_bytes=p.raw_content_length_bytes,
                    extracted_text_snippet=p.extracted_text_snippet,
                    response_time_ms=p.response_time_ms,
                    crawled_at=p.crawled_at,
                )
                for p in crawl_summary.pages
            ]

            batch = CrawlTelemetryBatch(
                job_id=job_id,
                exhibitor_id=exhibitor_id,
                worker_id=worker_id,
                lease_token=active_token.lease_token,
                canonical_origin=canonical_origin,
                pages=telemetry_pages,
            )
            persisted_page_count = self.writer.persist_crawled_pages_fenced(batch)

            # Phase C: Check for zero crawled pages
            # A completed job with zero pages must not be represented as a successful profile.
            if persisted_page_count == 0:
                if (crawl_summary.robots_status or "").startswith("BLOCKED_") or crawl_summary.outcome == "BLOCKED_BY_ROBOTS":
                    outcome = "BLOCKED_BY_ROBOTS"
                    reason = f"Crawl blocked by robots policy: {crawl_summary.robots_status}"
                else:
                    outcome = "NO_PAGES_CRAWLED"
                    reason = "Zero pages crawled and persisted from target domain"

                logger.info(
                    "Job %s completed with zero pages crawled; recording outcome %s without profile promotion",
                    job_id,
                    outcome,
                )
                self.writer.update_job_status(
                    job_id=job_id,
                    status="COMPLETED",
                    successfully_enriched=0,
                    failed_enrichment=1,
                    duration_seconds=crawl_summary.duration_seconds,
                    error_summary=f"OUTCOME: {outcome} - {reason}",
                )
                return {
                    "job_id": job_id,
                    "profile_id": None,
                    "status": "COMPLETED",
                    "outcome": outcome,
                    "pages_crawled": 0,
                    "error": reason,
                }

            # Step 5: Execute Phase 4 Extraction Pipeline (only when pages exist)
            artifacts = crawl_summary.artifacts or []
            master_category = (config or {}).get("master_category") if isinstance(config, dict) else None
            result: UnifiedBusinessIntelligenceResult = BusinessProfilePipeline.run_from_artifacts(
                artifacts=artifacts,
                master_exhibitor_name=master_exhibitor_name,
                target_url=target_url,
                master_category=master_category,
            )

            # Check for total pipeline failure
            if result.pipeline_status == PipelineExecutionStatus.FAILED:
                self.writer.record_enrichment_error(
                    job_id=job_id,
                    exhibitor_id=exhibitor_id,
                    error_stage="EXTRACTION",
                    error_code="EXTRACTION_FAILED",
                    error_message=f"All extractors failed: {result.errors}",
                    retryable=True,
                )
                self.writer.update_job_status(
                    job_id=job_id,
                    status="FAILED",
                    error_summary=str(result.errors),
                )
                return {
                    "job_id": job_id,
                    "status": "FAILED",
                    "outcome": "EXTRACTION_FAILED",
                    "error": "All intelligence extractors failed",
                }

            # Step 6: Map to ProfileFinalizationRequest
            fin_req = self._build_finalization_request(
                job_token=active_token,
                result=result,
                final_website_url=crawl_summary.final_landing_url or target_url,
                artifacts=artifacts,
                js_rendering_suspected=bool(getattr(crawl_summary, "js_rendering_suspected", False)),
                js_shell_indicators=list(getattr(crawl_summary, "js_shell_indicators", []) or []),
                extraction_source=str(getattr(crawl_summary, "extraction_source", "http") or "http"),
                fallback_triggered=bool(getattr(crawl_summary, "fallback_triggered", False)),
                fallback_reason=getattr(crawl_summary, "fallback_reason", None),
                fallback_succeeded=bool(getattr(crawl_summary, "fallback_succeeded", False)),
                fallback_error=getattr(crawl_summary, "fallback_error", None),
                rendering_duration_ms=int(getattr(crawl_summary, "rendering_duration_ms", 0) or 0),
                technical_issues=list(getattr(crawl_summary, "technical_issues", []) or []),
                last_crawled_at=max(
                    (p.crawled_at for p in telemetry_pages if 200 <= int(p.http_status or 0) < 400 and p.crawled_at),
                    default=None,
                ),
            )

            # Finalize and Promote (Tx 3)
            self.writer.finalize_and_promote_profile(fin_req)

            if crawl_summary.outcome == "ROBOTS_UNAVAILABLE_4XX":
                final_outcome = "ROBOTS_UNAVAILABLE_4XX"
            elif result.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS or (crawl_summary.outcome == "PARTIAL_SUCCESS"):
                final_outcome = "PARTIAL_SUCCESS"
            else:
                final_outcome = "SUCCESS"

            return {
                "job_id": job_id,
                "profile_id": fin_req.profile_id,
                "status": "COMPLETED",
                "outcome": final_outcome,
                "pages_crawled": persisted_page_count,
                "pipeline_status": result.pipeline_status.value,
            }

        except Exception as exc:
            logger.error("Enrichment execution error for job %s: %s", job_id, exc, exc_info=True)
            self.writer.record_enrichment_error(
                job_id=job_id,
                exhibitor_id=exhibitor_id,
                error_stage="PERSISTENCE_COORDINATION",
                error_code=type(exc).__name__,
                error_message=str(exc),
                retryable=is_retryable(exc),
            )
            self.writer.update_job_status(
                job_id=job_id,
                status="FAILED",
                error_summary=str(exc),
            )
            raise

    def _build_finalization_request(
        self,
        job_token: JobFencingToken,
        result: UnifiedBusinessIntelligenceResult,
        final_website_url: str,
        artifacts: Optional[List[PageArtifact]] = None,
        js_rendering_suspected: bool = False,
        js_shell_indicators: Optional[List[str]] = None,
        extraction_source: str = "http",
        fallback_triggered: bool = False,
        fallback_reason: Optional[str] = None,
        fallback_succeeded: bool = False,
        fallback_error: Optional[str] = None,
        rendering_duration_ms: int = 0,
        technical_issues: Optional[List[Dict[str, Any]]] = None,
        last_crawled_at: Optional[datetime] = None,
    ) -> ProfileFinalizationRequest:
        """Converts extraction results to ProfileFinalizationRequest."""
        profile = result.company_profile
        identity = profile.identity

        # Extract website lead telemetry & timestamps (publish, modified, copyright, server)
        from app.intelligence.extractors.date_extractor import DateIntelligenceExtractor
        date_intel = DateIntelligenceExtractor.extract(artifacts or [])
        pub_date: Optional[str] = date_intel.get("website_published_date")
        mod_date: Optional[str] = date_intel.get("website_modified_date")
        copyright_notice: Optional[str] = date_intel.get("copyright_notice")
        copyright_year: Optional[str] = date_intel.get("copyright_year")
        server_sig: Optional[str] = None

        if artifacts:
            for art in artifacts:
                headers = {k.lower(): str(v) for k, v in art.headers.items()}
                if not server_sig:
                    srv = headers.get("server")
                    pwr = headers.get("x-powered-by")
                    if srv and pwr:
                        server_sig = f"{srv} ({pwr})"
                    elif srv:
                        server_sig = srv
                    elif pwr:
                        server_sig = pwr
                if server_sig:
                    break

        # Offerings
        products: List[OfferingItem] = []
        for p in result.products:
            products.append(
                OfferingItem(
                    product_name=p.name,
                    offering_type="PRODUCT",
                    ownership=p.ownership.value,
                    description=p.description,
                    category=p.category,
                    sku=p.sku,
                    confidence_score=p.confidence,
                    evidence_history=[ev.model_dump(mode="json") for ev in p.evidence],
                )
            )
        for s in result.services:
            products.append(
                OfferingItem(
                    product_name=s.name,
                    offering_type="SERVICE",
                    ownership=s.ownership.value,
                    description=s.description,
                    category=s.category,
                    confidence_score=s.confidence,
                    evidence_history=[ev.model_dump(mode="json") for ev in s.evidence],
                )
            )
        for sol in result.solutions:
            products.append(
                OfferingItem(
                    product_name=sol.name,
                    offering_type="SOLUTION",
                    ownership=sol.ownership.value,
                    description=sol.description,
                    category=sol.category,
                    confidence_score=sol.confidence,
                    evidence_history=[ev.model_dump(mode="json") for ev in sol.evidence],
                )
            )
        for uo in result.unclassified_offerings:
            products.append(
                OfferingItem(
                    product_name=uo.name,
                    offering_type="UNCLASSIFIED",
                    ownership=uo.ownership.value,
                    description=uo.description,
                    category=uo.category,
                    confidence_score=uo.confidence,
                    evidence_history=[ev.model_dump(mode="json") for ev in uo.evidence],
                )
            )

        # Contacts
        contacts: List[ContactItem] = []
        for em in result.emails:
            email_cat = (getattr(em, "email_category", None) or "").strip() or "general"
            contacts.append(
                ContactItem(
                    contact_type="EMAIL",
                    contact_value=em.value,
                    sub_type=email_cat,
                    confidence_score=em.confidence,
                    is_contact_page=em.is_contact_page,
                    evidence_history=[ev.model_dump(mode="json") for ev in em.evidence],
                )
            )
        for ph in result.phones:
            contacts.append(
                ContactItem(
                    contact_type="PHONE",
                    contact_value=ph.value,
                    sub_type=ph.phone_type,
                    confidence_score=ph.confidence,
                    evidence_history=[ev.model_dump(mode="json") for ev in ph.evidence],
                )
            )
        for soc in result.social_links:
            contacts.append(
                ContactItem(
                    contact_type="SOCIAL",
                    contact_value=soc.url,
                    sub_type=soc.platform.value,
                    confidence_score=soc.confidence,
                    evidence_history=[ev.model_dump(mode="json") for ev in soc.evidence],
                )
            )

        # Locations
        locations: List[LocationItem] = []
        for loc in result.locations_list:
            raw_addr = loc.raw_address.value if loc.raw_address else "Unknown"
            street = loc.street_address.value if loc.street_address else None
            city = loc.locality.value if loc.locality else None
            reg = loc.region.value if loc.region else None
            post = loc.postal_code.value if loc.postal_code else None
            country = loc.country.value if loc.country else None
            locations.append(
                LocationItem(
                    location_type=loc.location_type,
                    raw_address=raw_addr,
                    street_address=street,
                    city=city,
                    region=reg,
                    postal_code=post,
                    country=country,
                    confidence_score=loc.confidence,
                    evidence_history=[ev.model_dump(mode="json") for ev in loc.evidence],
                )
            )

        # Industries
        industries: List[IndustryItem] = []
        primary_ind_name = None
        for ind in profile.operational_industries:
            if ind.is_primary:
                primary_ind_name = ind.vertical_name
            industries.append(
                IndustryItem(
                    vertical_id=ind.vertical_id,
                    vertical_name=ind.vertical_name,
                    classification_type=ind.classification_type.value,
                    is_primary=ind.is_primary,
                    confidence_score=ind.confidence,
                    evidence_history=[ev.model_dump(mode="json") for ev in ind.evidence],
                )
            )

        # Technologies
        technologies: List[TechnologyStackItem] = []
        for tech in result.technologies_list:
            technologies.append(
                TechnologyStackItem(
                    technology_name=tech.name,
                    category=tech.category.value,
                    confidence_score=tech.confidence,
                    detected_version=tech.version,
                    evidence_snippet=tech.evidence[0].supporting_text if tech.evidence else None,
                    evidence_history=[ev.model_dump(mode="json") for ev in tech.evidence],
                )
            )

        # Status-aware Subsystem Inspection (None = Failed/Skipped/Unavailable; [] = Succeeded with 0 items)
        extractor_statuses = getattr(result, "extractor_statuses", None) or {}

        # 1. Offerings
        offering_stat = extractor_statuses.get("offering")
        final_products: Optional[List[OfferingItem]] = None
        if offering_stat and offering_stat.status == "SUCCESS":
            final_products = products

        # 2. Contacts
        contact_stat = extractor_statuses.get("contact")
        final_contacts: Optional[List[ContactItem]] = None
        if contact_stat and contact_stat.status == "SUCCESS":
            final_contacts = contacts

        # 3. Locations
        location_stat = extractor_statuses.get("location")
        final_locations: Optional[List[LocationItem]] = None
        if location_stat and location_stat.status == "SUCCESS":
            final_locations = locations

        # 4. Industries
        industry_stat = extractor_statuses.get("industry")
        final_industries: Optional[List[IndustryItem]] = None
        if industry_stat and industry_stat.status == "SUCCESS":
            final_industries = industries

        # 5. Technologies
        tech_stat = extractor_statuses.get("technology")
        final_technologies: Optional[List[TechnologyStackItem]] = None
        if tech_stat and tech_stat.status == "SUCCESS":
            final_technologies = technologies

        # Target Market Details
        tm = profile.target_market
        cust_segments = ", ".join(s.value for s in tm.customer_segments) if tm and tm.customer_segments else None
        ind_served = ", ".join(i.value for i in tm.industries_served) if tm and tm.industries_served else None
        geo_scope = ", ".join(g.value for g in tm.geographic_markets) if tm and tm.geographic_markets else None

        data_pts_count = (
            (len(final_products) if final_products is not None else 0)
            + (len(final_contacts) if final_contacts is not None else 0)
            + (len(final_locations) if final_locations is not None else 0)
            + (len(final_technologies) if final_technologies is not None else 0)
        )

        agg_confidence = _calculate_profile_confidence(
            profile=profile,
            identity=identity,
            final_technologies=final_technologies,
            final_contacts=final_contacts,
            final_locations=final_locations,
            final_industries=final_industries,
            final_products=final_products,
        )

        # Deduplicate extracted people safely (never fail job on incomplete person records)
        persisted_people: List[Dict[str, Any]] = []
        seen_people = set()
        for person in getattr(result, "people", []) or []:
            p_name = (getattr(person, "name", None) or "").strip()
            if not p_name:
                continue
            p_title = (getattr(person, "job_title", None) or "").strip() or None
            p_key = (p_name.lower(), (p_title or "").lower())
            if p_key in seen_people:
                continue
            seen_people.add(p_key)
            source_url = (getattr(person, "source_url", None) or "").strip() or None
            source_urls = [u for u in (getattr(person, "source_urls", None) or []) if u]
            if source_url and source_url not in source_urls:
                source_urls.insert(0, source_url)
            persisted_people.append({
                "person_id": getattr(person, "person_id", None),
                "name": p_name,
                "job_title": p_title,
                "normalized_designation": getattr(person, "normalized_designation", None),
                "role_category": getattr(person, "role_category", None),
                "department": getattr(person, "department", None),
                "seniority_level": getattr(person, "seniority_level", None),
                "seniority_priority": getattr(person, "seniority_priority", None),
                "email": (getattr(person, "email", None) or "").strip() or None,
                "phone": (getattr(person, "phone", None) or "").strip() or None,
                "linkedin_url": (getattr(person, "linkedin_url", None) or "").strip() or None,
                "source_url": source_url,
                "source_urls": source_urls,
                "additional_titles": list(getattr(person, "additional_titles", None) or []),
                "extraction_source": getattr(person, "extraction_source", None) or "http",
                "current_status": getattr(person, "current_status", None) or "UNKNOWN",
                "confidence": getattr(person, "confidence", None),
                "verification_state": getattr(person, "verification_state", None) or "VERIFIED",
                "reconfirmed_in_latest_crawl": bool(getattr(person, "reconfirmed_in_latest_crawl", True)),
                "carried_forward": bool(getattr(person, "carried_forward", False)),
                "last_verified_at": getattr(person, "last_verified_at", None) or datetime.now(timezone.utc).isoformat(),
                "original_source_url": getattr(person, "original_source_url", None) or source_url,
                "evidence_history": [ev.model_dump(mode="json") for ev in (getattr(person, "evidence", None) or [])],
            })

        tv_status = getattr(getattr(result, "contacts", None), "team_verification_status", None) or "MANUAL_CHECK_REQUIRED"
        tv_reason = getattr(getattr(result, "contacts", None), "team_verification_reason", None)
        tv_notes = getattr(getattr(result, "contacts", None), "team_verification_notes", None)
        tech_issues_list = list(technical_issues or [])
        dq_report = DataQualityAssessor.assess(
            website_url=final_website_url,
            declared_name=(identity.website_declared_name.value if identity.website_declared_name else None) or result.master_exhibitor_name,
            summary_250=profile.business_overview.value[:250] if profile.business_overview else None,
            industries=[i.model_dump() for i in (final_industries or [])],
            products=[p.model_dump() for p in (final_products or [])],
            contacts=[c.model_dump() for c in (final_contacts or [])],
            locations=[loc.model_dump() for loc in (final_locations or [])],
            technologies=[t.model_dump() for t in (final_technologies or [])],
            people=persisted_people,
            team_verification_status=tv_status,
            team_verification_reason=tv_reason,
            technical_issues=tech_issues_list,
            last_crawled_at=last_crawled_at,
        )

        raw_company_ev = getattr(profile, "company_evidence", None)
        company_ev = raw_company_ev if isinstance(raw_company_ev, dict) else None

        return ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=job_token.exhibitor_id,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=str(uuid.uuid4()),
            canonical_origin=job_token.canonical_origin,
            final_website_url=final_website_url,
            company_name=result.master_exhibitor_name,
            declared_name=identity.website_declared_name.value if identity.website_declared_name else None,
            legal_name=identity.legal_name.value if identity.legal_name else None,
            summary_250=profile.business_overview.value[:250] if profile.business_overview else None,
            summary_1000=profile.business_overview.value if profile.business_overview else None,
            company_type="Corporation",
            primary_industry=primary_ind_name if final_industries is not None else None,
            target_market=cust_segments,
            industries_served=ind_served,
            geographic_scope=geo_scope,
            business_model=profile.business_orientation.value,
            confidence_score=agg_confidence,
            metadata_completeness=0.85,
            data_points_count=data_pts_count,
            website_published_date=pub_date,
            website_modified_date=mod_date,
            copyright_notice=copyright_notice,
            copyright_year=copyright_year,
            date_intelligence=date_intel,
            company_evidence=company_ev,
            server_signature=server_sig,
            technologies=final_technologies,
            products=final_products,
            contacts=final_contacts,
            locations=final_locations,
            industries=final_industries,
            people=persisted_people,
            js_rendering_suspected=js_rendering_suspected,
            js_shell_indicators=list(js_shell_indicators or []),
            extraction_source=extraction_source,
            fallback_triggered=fallback_triggered,
            fallback_reason=fallback_reason,
            fallback_succeeded=fallback_succeeded,
            fallback_error=fallback_error,
            rendering_duration_ms=rendering_duration_ms,
            team_verification_status=getattr(getattr(result, "contacts", None), "team_verification_status", None) or "MANUAL_CHECK_REQUIRED",
            team_verification_reason=getattr(getattr(result, "contacts", None), "team_verification_reason", None),
            team_verification_notes=getattr(getattr(result, "contacts", None), "team_verification_notes", None),
            data_quality=dq_report,
            technical_issues=tech_issues_list,
        )

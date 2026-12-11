"""
tests/test_milestone4_4_pipeline.py
Comprehensive test suite for Phase 4 Milestone 4.4.3: Business Profile Extraction Pipeline Integration.

Tests cover:
A. Successful full pipeline execution
B. Error isolation and partial failure resilience
C. Authoritative identity handling and reconciliation
D. Evidence aggregation and provenance preservation
E. Offering aggregation and ownership preservation
F. Technology stack integration and version conflict handling
G. Multiple locations and contacts preservation
H. Idempotency, stability, and input immutability
I. Input validation and Pydantic serialization roundtrip
"""

import copy
from datetime import datetime, timezone
import pytest
from unittest.mock import patch

from app.crawler.models import CrawledPageResult, CrawlJobSummary
from app.intelligence.models import (
    BusinessOrientation,
    CompanyIdentity,
    EvidenceTuple,
    ExtractedBusinessLocation,
    ExtractedBusinessProfileResult,
    ExtractedCompanyProfile,
    ExtractedContactResult,
    ExtractedEmail,
    ExtractedIndustry,
    ExtractedLocationResult,
    ExtractedMetadataResult,
    ExtractedPhone,
    ExtractedProduct,
    ExtractedService,
    ExtractedSocialLink,
    ExtractedSolution,
    ExtractedTechnology,
    ExtractedTechnologyResult,
    ExtractedUnclassifiedOffering,
    ExtractedValue,
    ExtractionMethod,
    ExtractorStatus,
    IdentityReconciliationState,
    IndustryClassificationType,
    OfferingOwnership,
    OfferingType,
    PageArtifact,
    PipelineExecutionStatus,
    SocialPlatform,
    TechnologyCategory,
    UnifiedBusinessIntelligenceResult,
)
from app.intelligence.pipeline import BusinessProfilePipeline


# ============================================================================
# TEST FIXTURES
# ============================================================================

@pytest.fixture
def sample_artifacts():
    """Provides a realistic set of crawled PageArtifacts representing a company website."""
    art_home = PageArtifact(
        requested_url="https://acme-robotics.com",
        final_url="https://acme-robotics.com",
        http_status=200,
        content_hash="hash_home",
        page_type="homepage",
        meta_tags={
            "description": "Acme Robotics is a global leader in industrial automation and robotic arms.",
            "application-name": "Acme Robotics Technologies GmbH",
        },
        headers={
            "server": "nginx/1.24.0",
            "x-powered-by": "Next.js",
        },
        json_ld_blocks=[
            {
                "@context": "https://schema.org",
                "@graph": [
                    {
                        "@type": "Organization",
                        "name": "Acme Robotics Technologies GmbH",
                        "legalName": "Acme Robotics Technologies GmbH",
                        "url": "https://acme-robotics.com",
                        "email": "contact@acme-robotics.com",
                        "telephone": "+49 89 12345678",
                        "address": {
                            "@type": "PostalAddress",
                            "streetAddress": "Industriestrasse 10",
                            "addressLocality": "Munich",
                            "postalCode": "80331",
                            "addressCountry": "DE",
                        },
                    },
                    {
                        "@type": "Product",
                        "name": "Acme RoboArm 500",
                        "sku": "ROBO-500",
                        "brand": {"@type": "Brand", "name": "Acme Robotics"},
                    },
                ],
            }
        ],
        anchor_links=[
            ("https://linkedin.com/company/acme-robotics", "LinkedIn Profile"),
            ("https://github.com/acme-robotics", "GitHub Organization"),
        ],
        clean_body_text=(
            "Welcome to Acme Robotics. We manufacture the Acme RoboArm 500 in Munich. "
            "Our offerings include Telemetry Solution for Hospitals. "
            "Our services include Enterprise Automation Consulting Services."
        ),
    )

    art_contact = PageArtifact(
        requested_url="https://acme-robotics.com/contact",
        final_url="https://acme-robotics.com/contact",
        http_status=200,
        content_hash="hash_contact",
        page_type="contact",
        anchor_links=[
            ("mailto:sales@acme-robotics.com", "Email Sales"),
            ("tel:+498912345678", "Call Office"),
        ],
        clean_body_text=(
            "Get in touch with Acme Robotics at our Munich headquarters or reach out via email. "
            "Our products include the Core Platform."
        ),
    )

    return [art_home, art_contact]


@pytest.fixture
def sample_crawl_job(sample_artifacts):
    """Provides a completed CrawlJobSummary fixture."""
    return CrawlJobSummary(
        exhibitor_id="exhibitor-1234",
        target_url="https://acme-robotics.com",
        canonical_origin="https://acme-robotics.com",
        final_landing_url="https://acme-robotics.com",
        artifacts=sample_artifacts,
        total_pages_crawled=2,
        status="COMPLETED",
    )


# ============================================================================
# A. SUCCESSFUL FULL PIPELINE TESTS
# ============================================================================

class TestFullPipelineExecution:

    def test_full_pipeline_success_orchestration(self, sample_crawl_job):
        """Verify full pipeline runs all extractors and produces unified result with evidence."""
        res = BusinessProfilePipeline.run(
            crawl_job=sample_crawl_job,
            master_exhibitor_name="Acme Robotics Technologies Inc.",
        )

        assert isinstance(res, UnifiedBusinessIntelligenceResult)
        assert res.master_exhibitor_name == "Acme Robotics Technologies Inc."
        assert res.pipeline_status == PipelineExecutionStatus.COMPLETED
        assert len(res.errors) == 0

        # Check extractor statuses
        assert res.extractor_statuses["metadata"].status == "SUCCESS"
        assert res.extractor_statuses["technology"].status == "SUCCESS"
        assert res.extractor_statuses["contact"].status == "SUCCESS"
        assert res.extractor_statuses["location"].status == "SUCCESS"
        assert res.extractor_statuses["offering"].status == "SUCCESS"
        assert res.extractor_statuses["identity"].status == "SUCCESS"

        # Check Identity (MATCH state from stem equality)
        assert res.identity.reconciliation_state == IdentityReconciliationState.MATCH
        assert res.identity.master_exhibitor_name == "Acme Robotics Technologies Inc."

        # Check Offerings
        assert len(res.products) >= 1
        assert any(p.name == "Acme RoboArm 500" for p in res.products)
        assert any(s.name == "Enterprise Automation Consulting Services" for s in res.services)
        assert any(sol.name == "Telemetry Solution for Hospitals" for sol in res.solutions)
        assert any(u.name == "Core Platform" for u in res.unclassified_offerings)

        # Check Contacts
        assert len(res.emails) >= 1
        assert len(res.phones) >= 1
        assert len(res.social_links) >= 1
        assert any(e.value == "contact@acme-robotics.com" for e in res.emails)

        # Check Locations
        assert len(res.locations_list) >= 1
        assert any(loc.locality and loc.locality.value == "Munich" for loc in res.locations_list)

        # Check Technologies (Nginx, Next.js detected from headers)
        assert len(res.technologies_list) >= 1
        tech_names = {t.name for t in res.technologies_list}
        assert "Nginx" in tech_names or "Next.js" in tech_names

        # Check Operational Industries
        assert len(res.company_profile.operational_industries) >= 1
        primaries = [ind for ind in res.company_profile.operational_industries if ind.is_primary]
        assert len(primaries) == 1
        assert primaries[0].confidence >= 0.75

        # Check Orientation
        assert res.company_profile.business_orientation in (BusinessOrientation.B2B, BusinessOrientation.B2B2C)

        # Check Evidence & Provenance
        assert len(res.products[0].evidence) >= 1
        assert res.products[0].evidence[0].source_url.startswith("https://acme-robotics.com")

    def test_run_from_artifacts_direct(self, sample_artifacts):
        """Verify pipeline execution directly from PageArtifact list."""
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=sample_artifacts,
            master_exhibitor_name="Acme Robotics",
        )
        assert res.pipeline_status == PipelineExecutionStatus.COMPLETED
        assert res.identity.master_exhibitor_name == "Acme Robotics"
        assert len(res.products) >= 1


# ============================================================================
# B. ERROR ISOLATION & PARTIAL FAILURE TESTS
# ============================================================================

class TestErrorIsolationAndPartialFailure:

    def test_metadata_extractor_failure_isolation(self, sample_artifacts):
        """Failure in MetadataExtractor must not prevent other extractors from executing."""
        with patch("app.intelligence.pipeline.MetadataExtractor.extract_from_artifacts", side_effect=RuntimeError("Metadata DB corrupted")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["metadata"].status == "FAILED"
            assert "Metadata DB corrupted" in res.extractor_statuses["metadata"].error_message

            # Other extractors must succeed
            assert res.extractor_statuses["technology"].status == "SUCCESS"
            assert res.extractor_statuses["contact"].status == "SUCCESS"
            assert res.extractor_statuses["offering"].status == "SUCCESS"
            assert len(res.technologies_list) >= 1
            assert len(res.emails) >= 1
            assert len(res.products) >= 1

    def test_technology_extractor_failure_isolation(self, sample_artifacts):
        """Failure in TechnologyExtractor must not destroy contact or offering results."""
        with patch("app.intelligence.pipeline.TechnologyExtractor.extract_from_artifacts", side_effect=ValueError("Regex crash")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["technology"].status == "FAILED"
            assert res.extractor_statuses["contact"].status == "SUCCESS"
            assert len(res.emails) >= 1
            assert len(res.products) >= 1

    def test_contact_extractor_failure_isolation(self, sample_artifacts):
        """Failure in ContactExtractor must not destroy company profile or location results."""
        with patch("app.intelligence.pipeline.ContactExtractor.extract_from_artifacts", side_effect=Exception("Timeout")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["contact"].status == "FAILED"
            assert res.extractor_statuses["location"].status == "SUCCESS"
            assert len(res.locations_list) >= 1
            assert res.identity.master_exhibitor_name == "Acme Robotics"

    def test_offering_extractor_failure_isolation(self, sample_artifacts):
        """Failure in OfferingExtractor must not destroy identity or contact results."""
        with patch("app.intelligence.pipeline.OfferingExtractor.extract_from_artifacts", side_effect=RuntimeError("Grammar parse error")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["offering"].status == "FAILED"
            assert res.extractor_statuses["identity"].status == "SUCCESS"
            assert res.identity.master_exhibitor_name == "Acme Robotics"
            assert len(res.products) == 0
            assert len(res.emails) >= 1

    def test_location_extractor_failure_isolation(self, sample_artifacts):
        """Failure in LocationExtractor must not destroy contact or offering results."""
        with patch("app.intelligence.pipeline.LocationExtractor.extract_from_artifacts", side_effect=RuntimeError("Location parsing error")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["location"].status == "FAILED"
            assert "Location parsing error" in res.extractor_statuses["location"].error_message
            assert res.extractor_statuses["contact"].status == "SUCCESS"
            assert res.extractor_statuses["offering"].status == "SUCCESS"
            assert len(res.locations_list) == 0
            assert len(res.emails) >= 1
            assert len(res.products) >= 1

    def test_identity_reconciliation_failure_isolation(self, sample_artifacts):
        """Failure in identity reconciliation must fall back to STANDALONE without crashing."""
        with patch("app.intelligence.pipeline.reconcile_company_identity", side_effect=RuntimeError("Reconciliation crash")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["identity"].status == "FAILED"
            assert "Reconciliation crash" in res.extractor_statuses["identity"].error_message
            assert res.identity.reconciliation_state == IdentityReconciliationState.STANDALONE
            assert res.identity.master_exhibitor_name == "Acme Robotics"
            assert res.extractor_statuses["offering"].status == "SUCCESS"
            assert len(res.products) >= 1

    def test_industry_classification_failure_isolation(self, sample_artifacts):
        """Failure in industry classification must not crash pipeline and must record FAILED status."""
        with patch.object(BusinessProfilePipeline, "_classify_industries", side_effect=RuntimeError("Taxonomy lookup error")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["industry"].status == "FAILED"
            assert "Taxonomy lookup error" in res.extractor_statuses["industry"].error_message
            assert res.company_profile.operational_industries == []
            assert res.extractor_statuses["offering"].status == "SUCCESS"
            assert len(res.products) >= 1

    def test_business_orientation_failure_isolation(self, sample_artifacts):
        """Failure in orientation classification falls back to UNKNOWN without crashing."""
        with patch.object(BusinessProfilePipeline, "_classify_orientation", side_effect=RuntimeError("Orientation keyword error")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["orientation"].status == "FAILED"
            assert "Orientation keyword error" in res.extractor_statuses["orientation"].error_message
            assert res.company_profile.business_orientation == BusinessOrientation.UNKNOWN
            assert res.extractor_statuses["contact"].status == "SUCCESS"
            assert len(res.emails) >= 1

    def test_target_market_failure_isolation(self, sample_artifacts):
        """Failure in target market extraction falls back to None without crashing."""
        with patch.object(BusinessProfilePipeline, "_extract_target_market", side_effect=RuntimeError("Target market regex error")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["target_market"].status == "FAILED"
            assert "Target market regex error" in res.extractor_statuses["target_market"].error_message
            assert res.company_profile.target_market is None
            assert res.extractor_statuses["offering"].status == "SUCCESS"
            assert len(res.products) >= 1

    def test_all_meaningful_extractors_fail_simultaneously(self, sample_artifacts):
        """When all meaningful extractors fail, pipeline_status must be FAILED."""
        with patch("app.intelligence.pipeline.MetadataExtractor.extract_from_artifacts", side_effect=RuntimeError("Err A")), \
             patch("app.intelligence.pipeline.TechnologyExtractor.extract_from_artifacts", side_effect=RuntimeError("Err B")), \
             patch("app.intelligence.pipeline.ContactExtractor.extract_from_artifacts", side_effect=RuntimeError("Err C")), \
             patch("app.intelligence.pipeline.LocationExtractor.extract_from_artifacts", side_effect=RuntimeError("Err D")), \
             patch("app.intelligence.pipeline.OfferingExtractor.extract_from_artifacts", side_effect=RuntimeError("Err E")), \
             patch("app.intelligence.pipeline.reconcile_company_identity", side_effect=RuntimeError("Err F")), \
             patch.object(BusinessProfilePipeline, "_classify_industries", side_effect=RuntimeError("Err G")), \
             patch.object(BusinessProfilePipeline, "_classify_orientation", side_effect=RuntimeError("Err H")), \
             patch.object(BusinessProfilePipeline, "_extract_target_market", side_effect=RuntimeError("Err I")):

            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="All Fail Corp",
            )
            assert res.pipeline_status == PipelineExecutionStatus.FAILED
            assert all(s.status == "FAILED" for s in res.extractor_statuses.values())
            assert len(res.errors) >= 5
            # Master name must remain preserved
            assert res.master_exhibitor_name == "All Fail Corp"
            assert res.identity.master_exhibitor_name == "All Fail Corp"

    def test_multiple_extractors_fail_while_others_succeed(self, sample_artifacts):
        """Multiple extractors failing while others succeed yields PARTIAL_SUCCESS and retains good data."""
        with patch("app.intelligence.pipeline.MetadataExtractor.extract_from_artifacts", side_effect=RuntimeError("Meta err")), \
             patch("app.intelligence.pipeline.TechnologyExtractor.extract_from_artifacts", side_effect=RuntimeError("Tech err")):

            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert res.extractor_statuses["metadata"].status == "FAILED"
            assert res.extractor_statuses["technology"].status == "FAILED"
            # Succeeded subsystems
            assert res.extractor_statuses["contact"].status == "SUCCESS"
            assert res.extractor_statuses["location"].status == "SUCCESS"
            assert res.extractor_statuses["offering"].status == "SUCCESS"
            assert len(res.emails) >= 1
            assert len(res.locations_list) >= 1
            assert len(res.products) >= 1

    def test_partial_success_serialization_roundtrip(self, sample_artifacts):
        """PARTIAL_SUCCESS result with error logs and failed statuses serializes and deserializes losslessly."""
        with patch("app.intelligence.pipeline.TechnologyExtractor.extract_from_artifacts", side_effect=ValueError("Tech parser crash")):
            res = BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="Acme Robotics",
            )
            assert res.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            json_str = res.model_dump_json()
            deserialized = UnifiedBusinessIntelligenceResult.model_validate_json(json_str)

            assert deserialized.pipeline_status == PipelineExecutionStatus.PARTIAL_SUCCESS
            assert deserialized.extractor_statuses["technology"].status == "FAILED"
            assert "Tech parser crash" in deserialized.extractor_statuses["technology"].error_message
            assert deserialized.extractor_statuses["offering"].status == "SUCCESS"
            assert len(deserialized.products) == len(res.products)
            assert len(deserialized.errors) == len(res.errors)


# ============================================================================
# C. AUTHORITATIVE IDENTITY & RECONCILIATION TESTS
# ============================================================================

class TestIdentityReconciliationPipeline:

    def test_master_exhibitor_name_never_overwritten_in_disagreement(self):
        """In identity disagreement, master exhibitor name remains strictly preserved."""
        artifact = PageArtifact(
            requested_url="https://example.com",
            final_url="https://example.com",
            http_status=200,
            content_hash="h1",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Organization",
                    "name": "Completely Rebranded Alpha Corp",
                    "legalName": "Completely Rebranded Alpha Corp Ltd",
                }
            ],
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[artifact],
            master_exhibitor_name="Original Exhibitor AG",
        )
        # Master exhibitor name must be completely untouched
        assert res.identity.master_exhibitor_name == "Original Exhibitor AG"
        assert res.identity.reconciliation_state == IdentityReconciliationState.DISAGREEMENT
        assert res.identity.unreconciled_display_name == "Completely Rebranded Alpha Corp"
        assert res.identity.confidence == 0.40

    def test_standalone_state_when_no_website_name(self):
        """When no declared name is found on website, state is STANDALONE."""
        artifact = PageArtifact(
            requested_url="https://example.com",
            final_url="https://example.com",
            http_status=200,
            content_hash="h2",
            clean_body_text="Welcome to our technical portal.",
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[artifact],
            master_exhibitor_name="Solo Corp",
        )
        assert res.identity.master_exhibitor_name == "Solo Corp"
        assert res.identity.reconciliation_state == IdentityReconciliationState.STANDALONE
        assert res.identity.unreconciled_display_name is None
        assert res.identity.confidence == 1.0

    def test_uncertain_acronym_state_preserved(self):
        """Short acronyms differing from master stem result in UNCERTAIN state."""
        artifact = PageArtifact(
            requested_url="https://example.com",
            final_url="https://example.com",
            http_status=200,
            content_hash="h3",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Organization",
                    "name": "XYZ",
                }
            ],
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[artifact],
            master_exhibitor_name="Alpha Engineering Technologies Inc.",
        )
        assert res.identity.master_exhibitor_name == "Alpha Engineering Technologies Inc."
        assert res.identity.reconciliation_state == IdentityReconciliationState.UNCERTAIN
        assert res.identity.unreconciled_display_name == "XYZ"


# ============================================================================
# D. EVIDENCE & PROVENANCE TESTS
# ============================================================================

class TestEvidenceAggregationPipeline:

    def test_evidence_deduplication_and_distinct_urls(self):
        """Duplicate evidence tuples are deduplicated while distinct source pages are preserved."""
        art1 = PageArtifact(
            requested_url="https://example.com/p1",
            final_url="https://example.com/p1",
            http_status=200,
            content_hash="h1",
            clean_body_text="We manufacture the Titan-500 in Munich.",
        )
        art2 = PageArtifact(
            requested_url="https://example.com/p2",
            final_url="https://example.com/p2",
            http_status=200,
            content_hash="h2",
            clean_body_text="We manufacture the Titan-500 in Munich.",
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[art1, art2],
            master_exhibitor_name="Titan Robotics",
        )
        assert len(res.products) == 1
        prod = res.products[0]
        assert prod.name == "Titan-500"
        # Source pages must include both distinct URLs
        assert len(prod.source_pages) == 2
        assert "https://example.com/p1" in prod.source_pages
        assert "https://example.com/p2" in prod.source_pages

    def test_direct_vs_inferred_evidence_distinction(self, sample_artifacts):
        """Direct and inferred evidence remain clearly flagged in technology stack."""
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=sample_artifacts,
            master_exhibitor_name="Acme Corp",
        )
        for tech in res.technologies_list:
            for ev in tech.evidence:
                assert isinstance(ev.is_directly_observed, bool)
                assert isinstance(ev.extraction_method, ExtractionMethod)

    def test_conflicting_evidence_across_distinct_urls_preserved(self):
        """Conflicting evidence from distinct source URLs is retained rather than discarded."""
        art1 = PageArtifact(
            requested_url="https://example.com/page-us",
            final_url="https://example.com/page-us",
            http_status=200,
            content_hash="h_us",
            clean_body_text="Contact our US headquarters at sales@acme.com in New York, US.",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "LocalBusiness",
                "name": "Acme US Branch",
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": "350 5th Ave",
                    "addressLocality": "New York",
                    "addressRegion": "NY",
                    "postalCode": "10118",
                    "addressCountry": "US",
                },
            }],
        )
        art2 = PageArtifact(
            requested_url="https://example.com/page-uk",
            final_url="https://example.com/page-uk",
            http_status=200,
            content_hash="h_uk",
            clean_body_text="Contact our European branch at sales-uk@acme.com in London, GB.",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "LocalBusiness",
                "name": "Acme UK Branch",
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": "100 Oxford St",
                    "addressLocality": "London",
                    "postalCode": "W1D 1LL",
                    "addressCountry": "GB",
                },
            }],
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[art1, art2],
            master_exhibitor_name="Acme Global",
        )
        # Distinct contact details and source pages are preserved
        emails = {e.value: e.source_pages for e in res.emails}
        assert "sales@acme.com" in emails
        assert "sales-uk@acme.com" in emails
        assert any("page-us" in src for src in emails["sales@acme.com"])
        assert any("page-uk" in src for src in emails["sales-uk@acme.com"])
        assert len(res.locations_list) >= 2

    def test_boilerplate_suppression_does_not_inflate_confidence(self):
        """Repetitive keyword matches across multiple offerings do not inflate confidence past 0.95."""
        artifacts = [
            PageArtifact(
                requested_url=f"https://example.com/p{i}",
                final_url=f"https://example.com/p{i}",
                http_status=200,
                content_hash=f"hash_{i}",
                clean_body_text=f"We manufacture the Titan-{i} industrial robotic automation arm.",
            )
            for i in range(1, 10)
        ]
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=artifacts,
            master_exhibitor_name="Titan Corp",
        )
        for ind in res.company_profile.operational_industries:
            # Multi-signal corroboration boost is strictly capped at 0.95 and does not reach 1.0
            assert ind.confidence <= 0.95


# ============================================================================
# E. OFFERING AGGREGATION & OWNERSHIP PRESERVATION TESTS
# ============================================================================

class TestOfferingAggregationPipeline:

    def test_products_services_solutions_unclassified_distinct(self):
        """All 4 offering categories are properly segregated and unclassified is preserved."""
        artifact = PageArtifact(
            requested_url="https://example.com/all",
            final_url="https://example.com/all",
            http_status=200,
            content_hash="h_all",
            clean_body_text=(
                "Our products include Titan-500.\n"
                "Our services include Cloud Migration Consulting Services.\n"
                "Our offerings include Telemetry Solution for Hospitals.\n"
                "Our offerings include the Core Platform."
            ),
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[artifact],
            master_exhibitor_name="Acme Corp",
        )
        assert len(res.products) == 1
        assert res.products[0].name == "Titan-500"
        assert isinstance(res.products[0], ExtractedProduct)

        assert len(res.services) == 1
        assert res.services[0].name == "Cloud Migration Consulting Services"
        assert isinstance(res.services[0], ExtractedService)

        assert len(res.solutions) == 1
        assert res.solutions[0].name == "Telemetry Solution for Hospitals"
        assert isinstance(res.solutions[0], ExtractedSolution)

        assert len(res.unclassified_offerings) == 1
        assert res.unclassified_offerings[0].name == "Core Platform"
        assert isinstance(res.unclassified_offerings[0], ExtractedUnclassifiedOffering)

    def test_reseller_and_third_party_ownership_not_promoted(self):
        """Reseller catalog and third-party products are never falsely promoted to proprietary."""
        artifact = PageArtifact(
            requested_url="https://example.com/store",
            final_url="https://example.com/store",
            http_status=200,
            content_hash="h_store",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Simatic S7-1200",
                    "brand": {"@type": "Brand", "name": "Siemens AG"},
                }
            ],
            clean_body_text="We manufacture the Titan-500 and distribute Siemens controllers.",
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[artifact],
            master_exhibitor_name="Acme Distributor",
        )
        # Siemens products must be RESELLER_CATALOG, not PROPRIETARY
        siemens_prods = [p for p in res.products if "Siemens" in p.name or "Simatic" in p.name]
        for sp in siemens_prods:
            assert sp.ownership == OfferingOwnership.RESELLER_CATALOG


# ============================================================================
# F. TECHNOLOGY VERSION CONFLICT TESTS
# ============================================================================

class TestTechnologyPipelineIntegration:

    def test_technology_conflicting_versions_handled_gracefully(self):
        """Conflicting technology versions across pages are resolved or reported as None if equal."""
        art1 = PageArtifact(
            requested_url="https://example.com/p1",
            final_url="https://example.com/p1",
            http_status=200,
            content_hash="h1",
            crawl_depth=0,
            headers={"server": "nginx/1.24.0"},
        )
        art2 = PageArtifact(
            requested_url="https://example.com/p2",
            final_url="https://example.com/p2",
            http_status=200,
            content_hash="h2",
            crawl_depth=1,
            headers={"server": "nginx/1.22.0"},
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[art1, art2],
            master_exhibitor_name="Acme Corp",
        )
        nginx_tech = next(t for t in res.technologies_list if t.name == "Nginx")
        # Depth 0 (1.24.0) has higher priority over depth 1
        assert nginx_tech.version == "1.24.0"

    def test_conflicting_technology_versions_at_same_depth_resolved_to_none(self):
        """When conflicting versions have equal priority at the same depth, version is None while keeping all evidence."""
        art1 = PageArtifact(
            requested_url="https://example.com/a",
            final_url="https://example.com/a",
            http_status=200,
            content_hash="h1",
            crawl_depth=0,
            headers={"server": "nginx/1.24.0"},
        )
        art2 = PageArtifact(
            requested_url="https://example.com/b",
            final_url="https://example.com/b",
            http_status=200,
            content_hash="h2",
            crawl_depth=0,
            headers={"server": "nginx/1.22.0"},
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[art1, art2],
            master_exhibitor_name="Acme Tech",
        )
        nginx_tech = next(t for t in res.technologies_list if t.name == "Nginx")
        # Inconclusive equal-depth conflict: version must be None
        assert nginx_tech.version is None
        # All evidence records must be retained
        assert len(nginx_tech.evidence) == 2
        evidence_texts = [e.supporting_text for e in nginx_tech.evidence]
        assert any("nginx/1.24.0" in text for text in evidence_texts)
        assert any("nginx/1.22.0" in text for text in evidence_texts)


# ============================================================================
# G. MULTIPLE LOCATIONS AND CONTACTS TESTS
# ============================================================================

class TestLocationsAndContactsPipeline:

    def test_multiple_offices_and_contact_details_preserved(self):
        """Pipeline preserves multiple legitimate office addresses and email contacts."""
        art = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h_locs",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "LocalBusiness",
                    "name": "Acme Europe",
                    "email": "munich@acme.com",
                    "telephone": "+49 89 111111",
                    "address": {
                        "@type": "PostalAddress",
                        "streetAddress": "Str 1",
                        "addressLocality": "Munich",
                        "addressCountry": "DE",
                    },
                },
                {
                    "@context": "https://schema.org",
                    "@type": "LocalBusiness",
                    "name": "Acme US",
                    "email": "boston@acme.com",
                    "telephone": "+1 617 222 3333",
                    "address": {
                        "@type": "PostalAddress",
                        "streetAddress": "100 Main St",
                        "addressLocality": "Boston",
                        "addressRegion": "MA",
                        "addressCountry": "US",
                    },
                },
            ],
        )
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[art],
            master_exhibitor_name="Acme Corp",
        )
        assert len(res.locations_list) == 2
        assert len(res.emails) == 2
        assert len(res.phones) == 2
        localities = {loc.locality.value for loc in res.locations_list if loc.locality}
        assert "Munich" in localities
        assert "Boston" in localities


# ============================================================================
# H. DETERMINISM, STABILITY & INPUT IMMUTABILITY TESTS
# ============================================================================

class TestPipelineDeterminismAndImmutability:

    def test_input_artifacts_are_not_mutated(self, sample_artifacts):
        """Pipeline execution must never mutate input PageArtifacts."""
        artifacts_copy = copy.deepcopy(sample_artifacts)
        BusinessProfilePipeline.run_from_artifacts(
            artifacts=sample_artifacts,
            master_exhibitor_name="Acme Robotics",
        )
        assert sample_artifacts == artifacts_copy

    def test_repeated_pipeline_invocation_is_idempotent(self, sample_crawl_job):
        """Repeated invocations produce identical deterministic results."""
        res1 = BusinessProfilePipeline.run(
            crawl_job=sample_crawl_job,
            master_exhibitor_name="Acme Robotics",
        )
        res2 = BusinessProfilePipeline.run(
            crawl_job=sample_crawl_job,
            master_exhibitor_name="Acme Robotics",
        )
        assert res1.master_exhibitor_name == res2.master_exhibitor_name
        assert res1.pipeline_status == res2.pipeline_status
        assert [p.name for p in res1.products] == [p.name for p in res2.products]
        assert [s.name for s in res1.services] == [s.name for s in res2.services]
        assert [e.value for e in res1.emails] == [e.value for e in res2.emails]
        assert [loc.locality.value for loc in res1.locations_list if loc.locality] == [
            loc.locality.value for loc in res2.locations_list if loc.locality
        ]

    def test_empty_artifacts_returns_valid_standalone_result(self):
        """Empty artifacts list returns a clean STANDALONE result without crashing."""
        res = BusinessProfilePipeline.run_from_artifacts(
            artifacts=[],
            master_exhibitor_name="Empty Crawl Corp",
        )
        assert res.pipeline_status == PipelineExecutionStatus.COMPLETED
        assert res.identity.reconciliation_state == IdentityReconciliationState.STANDALONE
        assert len(res.products) == 0
        assert len(res.emails) == 0

    def test_determinism_vs_operational_timestamp_distinction(self, sample_artifacts):
        """
        Verifies the determinism contract:
        - Business intelligence results and ordering are strictly identical across repeated runs.
        - Operational timestamps (extracted_at, detected_at) naturally differ across runs.
        """
        import time
        res1 = BusinessProfilePipeline.run_from_artifacts(
            artifacts=sample_artifacts,
            master_exhibitor_name="Acme Robotics",
        )
        time.sleep(0.005)
        res2 = BusinessProfilePipeline.run_from_artifacts(
            artifacts=sample_artifacts,
            master_exhibitor_name="Acme Robotics",
        )

        # 1. Semantic Business Intelligence Equivalence
        assert res1.master_exhibitor_name == res2.master_exhibitor_name
        assert res1.pipeline_status == res2.pipeline_status
        assert [p.name for p in res1.products] == [p.name for p in res2.products]
        assert [p.ownership for p in res1.products] == [p.ownership for p in res2.products]
        assert [s.name for s in res1.services] == [s.name for s in res2.services]
        assert [sol.name for sol in res1.solutions] == [sol.name for sol in res2.solutions]
        assert [u.name for u in res1.unclassified_offerings] == [u.name for u in res2.unclassified_offerings]
        assert [e.value for e in res1.emails] == [e.value for e in res2.emails]
        assert [ph.value for ph in res1.phones] == [ph.value for ph in res2.phones]
        assert [t.name for t in res1.technologies_list] == [t.name for t in res2.technologies_list]
        assert res1.company_profile.business_orientation == res2.company_profile.business_orientation
        assert [ind.vertical_id for ind in res1.company_profile.operational_industries] == [
            ind.vertical_id for ind in res2.company_profile.operational_industries
        ]

        # 2. Stable Lexicographical Ordering
        product_names = [p.name for p in res1.products]
        assert product_names == sorted(product_names, key=str.casefold)

        # 3. Operational Metadata Differs in Serialized JSON
        # The raw serialized JSON will differ purely because of UTC timestamps (extracted_at)
        json1 = res1.model_dump_json()
        json2 = res2.model_dump_json()
        assert res1.extracted_at != res2.extracted_at or json1 != json2


# ============================================================================
# I. INPUT VALIDATION & PYDANTIC SERIALIZATION TESTS
# ============================================================================

class TestPipelineValidationAndSerialization:

    def test_empty_master_name_raises_value_error(self, sample_artifacts):
        """Empty or blank master exhibitor name must be rejected immediately."""
        with pytest.raises(ValueError, match="master_exhibitor_name must be a non-empty string"):
            BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="",
            )

        with pytest.raises(ValueError, match="master_exhibitor_name must be a non-empty string"):
            BusinessProfilePipeline.run_from_artifacts(
                artifacts=sample_artifacts,
                master_exhibitor_name="   ",
            )

    def test_none_artifacts_raises_value_error(self):
        """None artifacts must raise ValueError."""
        with pytest.raises(ValueError, match="artifacts must not be None"):
            BusinessProfilePipeline.run_from_artifacts(
                artifacts=None,  # type: ignore
                master_exhibitor_name="Valid Corp",
            )

    def test_unified_result_pydantic_serialization_roundtrip(self, sample_crawl_job):
        """Result must serialize to JSON and deserialize back losslessly."""
        res = BusinessProfilePipeline.run(
            crawl_job=sample_crawl_job,
            master_exhibitor_name="Acme Robotics Technologies GmbH",
        )
        json_str = res.model_dump_json()
        deserialized = UnifiedBusinessIntelligenceResult.model_validate_json(json_str)

        assert deserialized.master_exhibitor_name == res.master_exhibitor_name
        assert deserialized.pipeline_status == res.pipeline_status
        assert len(deserialized.products) == len(res.products)
        assert len(deserialized.emails) == len(res.emails)
        assert len(deserialized.locations_list) == len(res.locations_list)
        assert deserialized.identity.reconciliation_state == res.identity.reconciliation_state


# ============================================================================
# J. EXPLICIT PIPELINE STATUS CALCULATION TESTS (Task 1 / F-01)
# ============================================================================

class TestPipelineStatusCalculation:

    def test_status_all_succeed(self):
        """All extractors succeeding returns COMPLETED."""
        statuses = {
            "metadata": ExtractorStatus(extractor_name="metadata", status="SUCCESS"),
            "technology": ExtractorStatus(extractor_name="technology", status="SUCCESS"),
            "contact": ExtractorStatus(extractor_name="contact", status="SUCCESS"),
        }
        assert BusinessProfilePipeline.calculate_pipeline_status(statuses) == PipelineExecutionStatus.COMPLETED

    def test_status_single_failure(self):
        """Single extractor failure returns PARTIAL_SUCCESS."""
        statuses = {
            "metadata": ExtractorStatus(extractor_name="metadata", status="FAILED", error_message="Crash"),
            "technology": ExtractorStatus(extractor_name="technology", status="SUCCESS"),
        }
        assert BusinessProfilePipeline.calculate_pipeline_status(statuses) == PipelineExecutionStatus.PARTIAL_SUCCESS

    def test_status_multiple_failures_with_success(self):
        """Multiple failures with at least one success returns PARTIAL_SUCCESS."""
        statuses = {
            "metadata": ExtractorStatus(extractor_name="metadata", status="FAILED"),
            "technology": ExtractorStatus(extractor_name="technology", status="FAILED"),
            "contact": ExtractorStatus(extractor_name="contact", status="SUCCESS"),
        }
        assert BusinessProfilePipeline.calculate_pipeline_status(statuses) == PipelineExecutionStatus.PARTIAL_SUCCESS

    def test_status_all_meaningful_fail(self):
        """All meaningful extractors failing returns FAILED."""
        statuses = {
            "metadata": ExtractorStatus(extractor_name="metadata", status="FAILED"),
            "technology": ExtractorStatus(extractor_name="technology", status="FAILED"),
            "contact": ExtractorStatus(extractor_name="contact", status="FAILED"),
        }
        assert BusinessProfilePipeline.calculate_pipeline_status(statuses) == PipelineExecutionStatus.FAILED

    def test_status_skipped_subsystems_ignored(self):
        """Intentionally skipped subsystems do not cause failure."""
        statuses = {
            "metadata": ExtractorStatus(extractor_name="metadata", status="SUCCESS"),
            "optional_enrichment": ExtractorStatus(extractor_name="optional_enrichment", status="SKIPPED"),
        }
        assert BusinessProfilePipeline.calculate_pipeline_status(statuses) == PipelineExecutionStatus.COMPLETED

    def test_status_empty_statuses_returns_completed(self):
        """Empty statuses dictionary returns COMPLETED."""
        assert BusinessProfilePipeline.calculate_pipeline_status({}) == PipelineExecutionStatus.COMPLETED

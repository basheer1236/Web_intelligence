"""
tests/test_milestone4_4_4_9c_remediation.py
Milestone 4.4.4.9C: Targeted Remediation & Security Regression Tests.

Validates:
- Task A: Apex <-> WWW Canonical Origin Boundary Verification & SSRF/Host Boundary Security.
- Task B: Stale Lease Recovery, Fencing Token Validation, and Retry-Chain Attempt Accounting.
- Task C: Deterministic HTTP 406 Error Classification (PERMANENT).
- Task D: Profile-Level Multi-Section Confidence Aggregation.
- Task E: Template Placeholder Filtering for Contacts and Physical Locations.
- Task F: Indian International Phone Parsing and Concatenation/Extension Splitting.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
from unittest.mock import MagicMock
import uuid
import pytest

from app.agent import WebsiteIntelligenceAgent
from app.core.error_classifier import (
    ErrorClassification,
    classify_error,
    classify_http_status,
    is_retryable,
)
from app.db.contracts import (
    ContactItem,
    IndustryItem,
    JobFencingToken,
    LocationItem,
    OfferingItem,
    TechnologyStackItem,
    validate_url_against_canonical_origin,
)
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.extractors.location_extractor import LocationExtractor
from app.intelligence.models import (
    ExtractedValue,
    PageArtifact,
)
from app.intelligence.orchestrator import _calculate_profile_confidence


# ============================================================================
# TASK A: APEX <-> WWW CANONICAL ORIGIN BOUNDARY CORRECTION
# ============================================================================

class TestTaskAOriginBoundaryValidation:
    """Rigorous security regression tests for validate_url_against_canonical_origin."""

    def test_legitimate_exact_match(self):
        """Standard matching canonical origin and target URL."""
        origin = "https://aarviengineering.in"
        assert validate_url_against_canonical_origin("https://aarviengineering.in/", origin) is True
        assert validate_url_against_canonical_origin("https://aarviengineering.in/contact", origin) is True
        assert validate_url_against_canonical_origin("https://aarviengineering.in/about/team?ref=nav", origin) is True

    def test_legitimate_apex_origin_with_www_page_url(self):
        """Confirmed pilot defect: canonical origin has apex, crawler fetched www."""
        origin = "https://aarviengineering.in"
        url = "https://www.aarviengineering.in/"
        assert validate_url_against_canonical_origin(url, origin) is True
        assert validate_url_against_canonical_origin("https://www.aarviengineering.in/products", origin) is True

    def test_legitimate_www_origin_with_apex_page_url(self):
        """Reverse equivalence: canonical origin has www, crawler fetched apex."""
        origin = "https://www.example.com"
        url = "https://example.com/contact-us"
        assert validate_url_against_canonical_origin(url, origin) is True

    def test_reject_arbitrary_subdomains(self):
        """Security Guardrail: subdomains other than www must be strictly rejected."""
        origin = "https://example.com"
        assert validate_url_against_canonical_origin("https://api.example.com/data", origin) is False
        assert validate_url_against_canonical_origin("https://admin.example.com/", origin) is False
        assert validate_url_against_canonical_origin("https://mail.example.com/", origin) is False
        assert validate_url_against_canonical_origin("https://staging.example.com/", origin) is False
        assert validate_url_against_canonical_origin("https://dev.www.example.com/", origin) is False

    def test_reject_prefix_and_suffix_collisions(self):
        """Security Guardrail: domain suffix/prefix hijacking must be strictly rejected."""
        origin = "https://example.com"
        assert validate_url_against_canonical_origin("https://example.com.attacker.com/steal", origin) is False
        assert validate_url_against_canonical_origin("https://notexample.com/", origin) is False
        assert validate_url_against_canonical_origin("https://example.com:8443/data", origin) is False

    def test_reject_userinfo_credentials(self):
        """Security Guardrail: URLs with embedded credentials must be rejected."""
        origin = "https://example.com"
        assert validate_url_against_canonical_origin("https://user:password@example.com/", origin) is False
        assert validate_url_against_canonical_origin("https://admin@example.com/dashboard", origin) is False

    def test_reject_scheme_downgrade(self):
        """Security Guardrail: HTTP downgrade when origin is HTTPS must be rejected."""
        origin = "https://example.com"
        assert validate_url_against_canonical_origin("http://example.com/insecure", origin) is False
        assert validate_url_against_canonical_origin("http://www.example.com/", origin) is False

    def test_reject_malformed_and_empty(self):
        """Fail-closed on invalid inputs or malformed URLs."""
        assert validate_url_against_canonical_origin("", "https://example.com") is False
        assert validate_url_against_canonical_origin("https://example.com", "") is False
        assert validate_url_against_canonical_origin("not a url", "https://example.com") is False
        assert validate_url_against_canonical_origin("https://exa mple.com", "https://example.com") is False


# ============================================================================
# TASK B: STALE LEASE RECOVERY & RETRY ATTEMPT ACCOUNTING
# ============================================================================

class TestTaskBStaleLeaseAndRetryAccounting:
    """Verifies stale lease recovery and monotonic retry attempt accounting."""

    def test_stale_lease_recovery_in_create_or_attach(self):
        """When an active job has status RUNNING and lease expired, it is transitioned to FAILED and fresh job created."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        stale_job_id = str(uuid.uuid4())
        mock_cur.fetchone.side_effect = [
            {
                "id": stale_job_id,
                "exhibitor_id": "eid-test",
                "request_type": "NORMAL",
                "status": "RUNNING",
                "request_sequence": 1,
                "worker_id": "worker-dead",
                "lease_token": str(uuid.uuid4()),
                "lease_expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),  # expired 5 min ago
                "canonical_origin": "https://example.com",
            },
            None,  # No queued forced job
            {"seq": 2},  # Next sequence for new job
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token, action = writer.create_or_attach_enrichment_job(
            exhibitor_id="eid-test",
            request_type="NORMAL",
            target_url="https://example.com",
            canonical_origin="https://example.com",
            parent_job_id=stale_job_id,
            config={"retry_attempt": 1},
        )

        assert action == "CREATED"
        # Verify stale job was failed with LEASE_TIMEOUT in DB
        executed_sqls = [call[0][0] for call in mock_cur.execute.call_args_list]
        assert any("UPDATE website_intel.enrichment_jobs" in sql and "status = 'FAILED'" in sql for sql in executed_sqls)
        assert any("INSERT INTO website_intel.enrichment_errors" in sql and "LEASE_TIMEOUT" in sql for sql in executed_sqls)

    def test_get_failed_enrichment_jobs_includes_stale_running(self):
        """Verifies get_failed_enrichment_jobs queries both FAILED and expired RUNNING jobs."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        stale_jid = str(uuid.uuid4())
        mock_cur.fetchall.return_value = [
            {
                "id": stale_jid,
                "exhibitor_id": "eid-stale",
                "target_url": "https://example.com",
                "canonical_origin": "https://example.com",
                "config": {"retry_attempt": 0},
                "status": "RUNNING",
                "retry_attempt": 0,
                "error_code": "LEASE_TIMEOUT",
                "error_stage": "CRAWLING",
                "error_message": "Job lease expired while in RUNNING state without completion",
                "retryable": True,
            }
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        jobs = writer.get_failed_enrichment_jobs()
        assert len(jobs) == 1
        assert jobs[0]["error_code"] == "LEASE_TIMEOUT"
        assert jobs[0]["retryable"] is True

        query_sql = mock_cur.execute.call_args[0][0]
        assert "lease_expires_at < clock_timestamp()" in query_sql

    def test_retry_attempt_chain_accounting(self):
        """Verifies retry_failed_jobs propagates parent_job_id and incremented retry_attempt in config."""
        mock_writer = MagicMock()
        jid = str(uuid.uuid4())
        mock_writer.get_failed_enrichment_jobs.return_value = [
            {
                "id": jid,
                "exhibitor_id": "eid-chain",
                "target_url": "https://example.com",
                "canonical_origin": "https://example.com",
                "config": {"retry_attempt": 1},
                "retry_attempt": 1,
                "error_code": "LEASE_TIMEOUT",
                "retryable": True,
            }
        ]

        agent = WebsiteIntelligenceAgent(repository_writer=mock_writer)
        agent.enrich_exhibitor = MagicMock(return_value={"status": "COMPLETED", "job_id": "child-jid"})

        summary = agent.retry_failed_jobs(max_attempts=3, base_backoff_seconds=0.0)

        assert summary.retried_jobs == 1
        assert summary.successful_jobs == 1
        agent.enrich_exhibitor.assert_called_once_with(
            exhibitor_id="eid-chain",
            request_type="NORMAL",
            operation_id=f"retry-{jid}-attempt-2",
            parent_job_id=jid,
            config={"retry_attempt": 2},
        )


# ============================================================================
# TASK C: DETERMINISTIC HTTP 406 PERMANENT CLASSIFICATION
# ============================================================================

class TestTaskCHttp406Classification:
    """Verifies that HTTP 406 (Not Acceptable) is classified strictly as PERMANENT."""

    def test_http_406_status_classification(self):
        assert classify_http_status(406) == ErrorClassification.PERMANENT

    def test_http_406_error_code_classification(self):
        assert classify_error(error_code="HTTP_406") == ErrorClassification.PERMANENT
        assert classify_error(error_code="http_406") == ErrorClassification.PERMANENT

    def test_http_406_not_retryable(self):
        assert is_retryable(error_code="HTTP_406") is False


# ============================================================================
# TASK D: PROFILE-LEVEL CONFIDENCE AGGREGATION
# ============================================================================

class TestTaskDConfidenceAggregation:
    """Verifies multi-section aggregate confidence score computation."""

    def test_aggregate_confidence_with_unknown_business_orientation(self):
        """When business orientation confidence is 0.0 (UNKNOWN), aggregate score reflects child entities."""
        profile = MagicMock()
        profile.business_overview = MagicMock(value="Overview text", confidence=0.90)
        profile.business_orientation_confidence = 0.0  # UNKNOWN

        identity = MagicMock()
        identity.website_declared_name = MagicMock(value="Acme Corp", confidence=0.95)

        techs = [
            TechnologyStackItem(technology_name="WordPress", category="CMS", confidence_score=0.90),
            TechnologyStackItem(technology_name="Google Analytics", category="Analytics", confidence_score=0.80),
        ]
        contacts = [
            ContactItem(contact_type="EMAIL", contact_value="info@acme.com", confidence_score=0.85),
            ContactItem(contact_type="PHONE", contact_value="+1-800-222-3333", confidence_score=0.85),
        ]
        locations = [
            LocationItem(raw_address="100 Technology Dr, San Jose, CA", confidence_score=0.95),
        ]
        industries = [
            IndustryItem(vertical_id="TECH", vertical_name="Technology", confidence_score=0.80),
        ]

        score = _calculate_profile_confidence(
            profile=profile,
            identity=identity,
            final_technologies=techs,
            final_contacts=contacts,
            final_locations=locations,
            final_industries=industries,
            final_products=None,
        )

        # Expected average: (0.95 + 0.90 + 0.85 + 0.85 + 0.95 + 0.80) / 6 = 5.30 / 6 = 0.88
        assert score == 0.88
        assert score > 0.0

    def test_aggregate_confidence_empty_profile(self):
        """Completely empty profile returns 0.00."""
        score = _calculate_profile_confidence(
            profile=None,
            identity=None,
            final_technologies=None,
            final_contacts=None,
            final_locations=None,
            final_industries=None,
            final_products=None,
        )
        assert score == 0.0


# ============================================================================
# TASK E: PLACEHOLDER & TEMPLATE DATA FILTERING
# ============================================================================

class TestTaskEPlaceholderFiltering:
    """Verifies rejection of CMS / theme placeholder data for contacts and locations."""

    def test_reject_dummy_email_domains(self):
        """Rejects dummy email addresses from template themes."""
        assert ContactExtractor._clean_and_validate_email("user@yourdomain.com") is None
        assert ContactExtractor._clean_and_validate_email("info@domainname.com") is None
        assert ContactExtractor._clean_and_validate_email("sales@companyname.com") is None
        assert ContactExtractor._clean_and_validate_email("test@mysite.com") is None
        # Legitimate email passes
        assert ContactExtractor._clean_and_validate_email("contactus@aerolam.com") == "contactus@aerolam.com"

    def test_reject_placeholder_phone_numbers(self):
        """Confirmed pilot defect: +1-800-555-5555 from unedited WordPress template must be rejected."""
        norm, ptype, ext = ContactExtractor._clean_and_validate_phone("+1-800-555-5555")
        assert norm is None

        norm, ptype, ext = ContactExtractor._clean_and_validate_phone("555-5555")
        assert norm is None

        norm, ptype, ext = ContactExtractor._clean_and_validate_phone("123-456-7890")
        assert norm is None

    def test_reject_placeholder_locations_in_json_ld(self):
        """Confirmed pilot defect: 'Your City, Your Country' from unedited theme must be rejected."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h_loc_ph",
            json_ld_raw=[
                {
                    "@context": "https://schema.org",
                    "@type": "Organization",
                    "name": "Template Co",
                    "address": {
                        "@type": "PostalAddress",
                        "streetAddress": "Your Street Address",
                        "addressLocality": "Your City",
                        "addressCountry": "Your Country",
                    },
                }
            ],
        )
        res = LocationExtractor.extract_from_artifact(artifact)
        assert len(res.locations) == 0

    def test_reject_placeholder_locations_in_text(self):
        """Rejects regex matched text containing template placeholder addresses."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h_loc_ph_txt",
            page_type="contact",
            clean_body_text="Visit us at 123 Main St, Your City, CA 90210, Your Country for support.",
        )
        res = LocationExtractor.extract_from_artifact(artifact)
        assert len(res.locations) == 0


# ============================================================================
# TASK F: INDIAN INTERNATIONAL PHONE PARSING & CONCATENATION FIX
# ============================================================================

class TestTaskFPhoneParsingAndConcatenation:
    """Verifies proper parsing of Indian international numbers and separation of trailing extensions."""

    def test_indian_international_mobile_normal(self):
        """Normal +91 Indian mobile number."""
        norm, ptype, ext = ContactExtractor._clean_and_validate_phone("+91 90103 98514")
        assert norm == "+91-90103-98514"
        assert ptype == "mobile"
        assert ext is None

    def test_indian_international_phone_with_concatenated_trailing_digits(self):
        """Confirmed pilot defect: +91901039851430 must split into 10-digit base + ext 30."""
        norm, ptype, ext = ContactExtractor._clean_and_validate_phone("+91901039851430")
        assert norm == "+91-90103-98514"
        assert ptype == "mobile"
        assert ext == "30"

    def test_indian_international_landline(self):
        """Indian international landline (+91 22 22001234)."""
        norm, ptype, ext = ContactExtractor._clean_and_validate_phone("+912222001234")
        assert norm == "+91-2222-001234"
        assert ptype == "office"
        assert ext is None

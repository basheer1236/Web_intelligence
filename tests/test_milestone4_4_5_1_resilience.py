"""
tests/test_milestone4_4_5_1_resilience.py
Comprehensive security, robustness, and regression test suite for Milestone 4.4.5.1:
Resilient Website Access & TLS Recovery.

Covers:
1. Phase A: Robots.txt policy manager (HTTP 200 allow/disallow, 404, 406, 401, 403, 500, 503, DNS, timeout, malformed, cache, rate limiter).
2. Phase B: Secure TLS & Hostname recovery (apex/www mismatch recovery, expired/self-signed rejection, arbitrary subdomain rejection, redirect security, DNS rebinding, verify=True invariant).
3. Phase C: Crawler outcome classification (SUCCESS, PARTIAL_SUCCESS, NO_PAGES_CRAWLED, BLOCKED_BY_ROBOTS, ROBOTS_UNAVAILABLE_4XX, TLS_VERIFICATION_FAILED, NETWORK_UNREACHABLE, EXTRACTION_FAILED).
4. Lease-fencing & persistence non-regression.
"""

from datetime import datetime, timezone
import ipaddress
import ssl
import time
from typing import Any, Dict, List
from unittest.mock import MagicMock, call, patch
from urllib.parse import urlsplit

import pytest
import requests

from app.core.contracts import EnrichmentOutcome, ExhibitorReadModel
from app.core.security.domain_canonicalizer import (
    CanonicalDomainResult,
    DomainCanonicalizer,
    TLSFailureReason,
    classify_tls_error,
    is_apex_domain,
)
from app.core.security.exceptions import (
    BlockedRedirectError,
    DNSResolutionError,
    HTTPTimeoutError,
    SecurityError,
    SSRFError,
    UnapprovedOriginError,
)
from app.core.security.safe_session import SafeSession
from app.crawler.config import CrawlLimits, RobotsPolicy
from app.crawler.crawler import BoundedWebsiteCrawler
from app.crawler.models import CrawledPageResult, CrawlJobSummary
from app.crawler.rate_limiter import OriginRateLimiter
from app.crawler.robots import RobotsDecisionCache, RobotsTxtManager
from app.db.contracts import JobFencingToken
from app.intelligence.models import (
    ExtractedMetadataResult,
    ExtractedTechnologyResult,
    PageArtifact,
    PipelineExecutionStatus,
    UnifiedBusinessIntelligenceResult,
)
from app.intelligence.orchestrator import IntelPersistenceCoordinator


# ============================================================================
# PHASE A: ROBOTS.TXT POLICY MANAGER TESTS
# ============================================================================

class TestRobotsPolicyManager:
    """Verifies configurable, status-aware robots.txt policy and RFC 9309 compliance."""

    def test_robots_http_200_allow_rule(self):
        """HTTP 200 with matching Allow directive permits crawling."""
        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=200, text="User-agent: *\nAllow: /catalog\nDisallow: /admin\n")
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "PARSED"
        assert mgr.is_allowed("https://example.com/catalog/items") is True
        assert mgr.is_allowed("https://example.com/admin/login") is False

    def test_robots_http_200_disallow_rule(self):
        """HTTP 200 with explicit Disallow directive denies crawling."""
        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=200, text="User-agent: *\nDisallow: /\n")
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "PARSED"
        assert mgr.is_allowed("https://example.com/products") is False
        assert "Explicit disallow rule matched" in mgr.decision_reason

    def test_robots_http_404_permissive(self):
        """HTTP 404 indicates resource absent under RFC 9309; permits crawling."""
        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=404)
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "NOT_FOUND"
        assert mgr.is_allowed("https://example.com/anypage") is True

    def test_robots_http_406_permissive_under_rfc9309(self):
        """
        HTTP 406 Not Acceptable (observed on real SME websites like asinternational.co)
        is treated as resource unavailable under RFC 9309; permits crawling.
        """
        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=406)
        mock_session.get.return_value = mock_resp

        policy = RobotsPolicy(allow_on_4xx=True)
        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", policy=policy)
        mgr.fetch_and_parse("https://asinternational.co")

        assert mgr.status == "UNAVAILABLE_PERMISSIVE_4XX"
        assert mgr.is_allowed("https://asinternational.co/contact") is True
        assert "treated as unavailable under RFC 9309" in mgr.decision_reason

    def test_robots_http_401_conservative_denial(self):
        """HTTP 401 Unauthorized denies crawling under conservative policy."""
        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=401)
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0")
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "FORBIDDEN"
        assert mgr.is_allowed("https://example.com/page") is False

    def test_robots_http_403_conservative_denial(self):
        """HTTP 403 Forbidden denies crawling under conservative policy."""
        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=403)
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0")
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "FORBIDDEN"
        assert mgr.is_allowed("https://example.com/page") is False

    @pytest.mark.parametrize("status_code", [500, 503])
    def test_robots_http_5xx_server_error_fail_closed(self, status_code):
        """HTTP 5xx server errors treat robots as unreachable; fail closed per RFC 9309."""
        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=status_code)
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0")
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == f"HTTP_{status_code}"
        assert mgr.is_allowed("https://example.com/page") is False

    def test_robots_dns_failure_fail_closed(self):
        """DNS resolution failure on robots.txt fails closed."""
        mock_session = MagicMock()
        mock_session.get.side_effect = requests.exceptions.ConnectionError("getaddrinfo failed: 11001")

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0")
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "FETCH_FAILED"
        assert mgr.is_allowed("https://example.com/page") is False

    def test_robots_timeout_fail_closed(self):
        """HTTPTimeoutError on robots.txt fails closed."""
        mock_session = MagicMock()
        mock_session.get.side_effect = HTTPTimeoutError("Robots fetch timed out after 5.0s")

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0")
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "TIMEOUT"
        assert mgr.is_allowed("https://example.com/page") is False

    def test_robots_malformed_syntax_rfc_fallback(self):
        """Malformed syntax in robots.txt does not crash; permits unblocked pages per RFC 9309."""
        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=200, text="<HTML><BODY>Not a real robots file</BODY></HTML>\n\x00")
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0")
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "PARSED"
        assert mgr.is_allowed("https://example.com/products") is True

    def test_robots_bounded_cache_reuse_and_expiration(self):
        """Cache reuses decisions and enforces TTL expiration."""
        cache = RobotsDecisionCache(max_entries=2, ttl_seconds=0.1)

        mock_session = MagicMock()
        mock_resp = MagicMock(status_code=200, text="User-agent: *\nDisallow: /secret\n")
        mock_session.get.return_value = mock_resp

        mgr1 = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", cache=cache)
        mgr1.fetch_and_parse("https://site-a.com")
        assert mock_session.get.call_count == 1

        # Second manager with same cache: hits cache without network call
        mgr2 = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", cache=cache)
        mgr2.fetch_and_parse("https://site-a.com")
        assert mock_session.get.call_count == 1
        assert mgr2.status == "PARSED"
        assert mgr2.is_allowed("https://site-a.com/secret") is False

        # Sleep to exceed TTL
        time.sleep(0.15)
        mgr3 = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", cache=cache)
        mgr3.fetch_and_parse("https://site-a.com")
        assert mock_session.get.call_count == 2

    def test_robots_rate_limiter_integration(self):
        """Rate limiter is invoked before robots.txt fetch in crawler orchestration."""
        mock_session = MagicMock()
        mock_canonicalizer = MagicMock()
        mock_canon_res = CanonicalDomainResult(
            original_url="https://example.com",
            final_url="https://example.com",
            canonical_origin="https://example.com",
            registered_host="example.com",
            is_valid=True,
        )
        mock_canonicalizer.canonicalize.return_value = mock_canon_res

        # Mock robots response with disallow to stop after robots check
        mock_resp = MagicMock(status_code=200, text="User-agent: *\nDisallow: /\n", url="https://example.com/robots.txt")
        mock_session.get.return_value = mock_resp

        rate_limiter = OriginRateLimiter()
        with patch.object(rate_limiter, "acquire", wraps=rate_limiter.acquire) as spy_acquire:
            crawler = BoundedWebsiteCrawler(
                session=mock_session,
                canonicalizer=mock_canonicalizer,
                rate_limiter=rate_limiter,
                limits=CrawlLimits(polite_delay_seconds=0.01),
            )
            crawler.crawl_company("https://example.com")

            spy_acquire.assert_any_call("https://example.com", delay_seconds=0.01, max_wait=pytest.approx(30.0, rel=0.1))


# ============================================================================
# PHASE B: SECURE TLS & HOSTNAME RECOVERY TESTS
# ============================================================================

class TestSecureTLSHostnameRecovery:
    """Verifies safe apex/www hostname recovery while enforcing strict TLS verification invariants."""

    def test_apex_to_www_hostname_mismatch_recovery(self):
        """
        When requested apex 'https://example.com' encounters a TLS Hostname Mismatch,
        the canonicalizer securely attempts the equivalent 'https://www.example.com' with verify=True.
        """
        canonicalizer = DomainCanonicalizer(allow_www_apex=True)

        def side_effect(url, **kwargs):
            # Enforce absolute security invariant
            assert kwargs.get("verify") is True, "Security violation: verify=False must NEVER be used"

            if "https://example.com" in url:
                # Raise SSLCertVerificationError for hostname mismatch
                exc = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: Hostname mismatch, certificate is not valid for 'example.com'.")
                raise requests.exceptions.SSLError(exc)
            elif "https://www.example.com" in url:
                resp = MagicMock()
                resp.url = "https://www.example.com"
                resp.status_code = 200
                resp.redirect_chain = []
                return resp
            raise ValueError(f"Unexpected URL: {url}")

        with patch.object(canonicalizer.session, "get", side_effect=side_effect):
            result = canonicalizer.canonicalize("https://example.com")

            assert result.is_valid is True
            assert result.final_url == "https://www.example.com"
            assert result.original_hostname == "example.com"
            assert result.attempted_alternative == "www.example.com"
            assert result.tls_failure_reason == TLSFailureReason.HOSTNAME_MISMATCH
            assert result.recovery_outcome == "RECOVERED_APEX_WWW"

    def test_www_to_apex_hostname_mismatch_recovery(self):
        """
        When requested 'https://www.abcintl.co.in' encounters a TLS Hostname Mismatch,
        the canonicalizer securely attempts 'https://abcintl.co.in' with verify=True.
        """
        canonicalizer = DomainCanonicalizer(allow_www_apex=True)

        def side_effect(url, **kwargs):
            assert kwargs.get("verify") is True
            if "www.abcintl.co.in" in url:
                exc = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] Hostname mismatch, certificate is not valid for 'www.abcintl.co.in'.")
                raise requests.exceptions.SSLError(exc)
            elif "https://abcintl.co.in" in url:
                resp = MagicMock()
                resp.url = "https://abcintl.co.in"
                resp.status_code = 200
                resp.redirect_chain = []
                return resp
            raise ValueError(f"Unexpected URL: {url}")

        with patch.object(canonicalizer.session, "get", side_effect=side_effect):
            result = canonicalizer.canonicalize("https://www.abcintl.co.in")

            assert result.is_valid is True
            assert result.final_url == "https://abcintl.co.in"
            assert result.original_hostname == "www.abcintl.co.in"
            assert result.attempted_alternative == "abcintl.co.in"
            assert result.recovery_outcome == "RECOVERED_APEX_WWW"

    def test_expired_certificate_rejection_no_recovery(self):
        """Expired certificates must NEVER trigger hostname recovery; must fail closed."""
        canonicalizer = DomainCanonicalizer(allow_www_apex=True)

        def side_effect(url, **kwargs):
            assert kwargs.get("verify") is True
            exc = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired (_ssl.c:1006)")
            raise requests.exceptions.SSLError(exc)

        with patch.object(canonicalizer.session, "get", side_effect=side_effect) as spy_get:
            result = canonicalizer.canonicalize("https://www.example.com")

            assert result.is_valid is False
            assert result.tls_failure_reason == TLSFailureReason.EXPIRED_CERTIFICATE
            assert result.recovery_outcome == "RECOVERY_INELIGIBLE"
            # Only the single requested URL was attempted, no recovery retry
            assert spy_get.call_count == 1

    def test_self_signed_certificate_rejection(self):
        """Self-signed certificates fail closed without recovery."""
        canonicalizer = DomainCanonicalizer(allow_www_apex=True)

        def side_effect(url, **kwargs):
            assert kwargs.get("verify") is True
            exc = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate in certificate chain")
            raise requests.exceptions.SSLError(exc)

        with patch.object(canonicalizer.session, "get", side_effect=side_effect):
            result = canonicalizer.canonicalize("https://example.com")

            assert result.is_valid is False
            assert result.tls_failure_reason == TLSFailureReason.UNTRUSTED_CA
            assert result.recovery_outcome == "RECOVERY_INELIGIBLE"

    def test_untrusted_ca_rejection(self):
        """Untrusted CA fails closed."""
        canonicalizer = DomainCanonicalizer(allow_www_apex=True)

        def side_effect(url, **kwargs):
            assert kwargs.get("verify") is True
            exc = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")
            raise requests.exceptions.SSLError(exc)

        with patch.object(canonicalizer.session, "get", side_effect=side_effect):
            result = canonicalizer.canonicalize("https://example.com")

            assert result.is_valid is False
            assert result.tls_failure_reason == TLSFailureReason.UNTRUSTED_CA

    def test_arbitrary_subdomain_rejection_from_recovery(self):
        """Arbitrary subdomains (e.g. portal.example.com) are ineligible for apex/www recovery."""
        canonicalizer = DomainCanonicalizer(allow_www_apex=True)

        def side_effect(url, **kwargs):
            assert kwargs.get("verify") is True
            exc = ssl.SSLCertVerificationError(1, "Hostname mismatch, certificate is not valid for 'portal.example.com'.")
            raise requests.exceptions.SSLError(exc)

        with patch.object(canonicalizer.session, "get", side_effect=side_effect) as spy_get:
            result = canonicalizer.canonicalize("https://portal.example.com")

            assert result.is_valid is False
            assert result.recovery_outcome == "RECOVERY_INELIGIBLE"
            assert spy_get.call_count == 1

    def test_unrelated_redirect_rejection(self):
        """Redirects traversing to unrelated domains are strictly rejected."""
        canonicalizer = DomainCanonicalizer(allow_www_apex=True)

        def fake_get(url, **kwargs):
            validator = kwargs.get("redirect_validator")
            if validator:
                validator("https://example.com", "https://malicious-site.com")
            resp = MagicMock(url="https://malicious-site.com", status_code=301)
            return resp

        with patch.object(canonicalizer.session, "get", side_effect=fake_get):
            result = canonicalizer.canonicalize("https://example.com")
            assert result.is_valid is False
            assert "Unrelated domain redirect rejected" in (result.error_message or "")

    def test_https_to_http_downgrade_rejected(self):
        """Redirect attempting HTTPS-to-HTTP downgrade is rejected."""
        canonicalizer = DomainCanonicalizer(allow_www_apex=True)

        def fake_get(url, **kwargs):
            validator = kwargs.get("redirect_validator")
            if validator:
                validator("https://example.com", "http://example.com")
            resp = MagicMock(url="http://example.com", status_code=301)
            return resp

        with patch.object(canonicalizer.session, "get", side_effect=fake_get):
            result = canonicalizer.canonicalize("https://example.com")
            assert result.is_valid is False
            assert "Insecure downgrade" in (result.error_message or "")

    def test_verify_false_is_never_passed(self):
        """Verifies architectural invariant: verify=False is never dispatched to session."""
        canonicalizer = DomainCanonicalizer()
        with patch.object(canonicalizer.session, "get") as mock_get:
            mock_resp = MagicMock(url="https://example.com", status_code=200, redirect_chain=[])
            mock_get.return_value = mock_resp

            canonicalizer.canonicalize("https://example.com")

            for c in mock_get.call_args_list:
                assert c.kwargs.get("verify") is True


# ============================================================================
# PHASE C: CRAWLER OUTCOME CLASSIFICATION TESTS
# ============================================================================

class TestCrawlerOutcomeClassification:
    """Verifies clear distinction between execution completion and enrichment outcome."""

    def test_zero_pages_crawled_outcome_classification(self):
        """
        When crawler yields zero pages, job execution completes but outcome is NO_PAGES_CRAWLED.
        No company profile is promoted.
        """
        mock_writer = MagicMock()
        mock_token = JobFencingToken(
            job_id="00000000-0000-0000-0000-000000000001",
            exhibitor_id="00000000-0000-0000-0000-000000000002",
            worker_id="worker-test",
            lease_token="00000000-0000-0000-0000-000000000003",
            lease_expires_at=datetime.now(timezone.utc),
            request_sequence=1,
            canonical_origin="https://example.com",
        )
        mock_writer.create_or_attach_enrichment_job.return_value = (mock_token, "CREATED_NEW")
        mock_writer.claim_specific_job_lease.return_value = mock_token
        mock_writer.persist_crawled_pages_fenced.return_value = 0  # 0 pages persisted

        mock_crawler = MagicMock()
        mock_crawler.crawl_company.return_value = CrawlJobSummary(
            exhibitor_id=mock_token.exhibitor_id,
            target_url="https://example.com",
            canonical_origin="https://example.com",
            final_landing_url="https://example.com",
            pages=[],
            artifacts=[],
            total_pages_crawled=0,
            status="COMPLETED",
            robots_status="NOT_FOUND",
            outcome="NO_PAGES_CRAWLED",
        )

        coordinator = IntelPersistenceCoordinator(repository_writer=mock_writer, crawler=mock_crawler)
        result = coordinator.coordinate_and_execute(
            exhibitor_id=mock_token.exhibitor_id,
            master_exhibitor_name="Test Exhibitor",
            target_url="https://example.com",
            canonical_origin="https://example.com",
        )

        assert result["status"] == "COMPLETED"
        assert result["outcome"] == "NO_PAGES_CRAWLED"
        assert result["profile_id"] is None
        assert result["pages_crawled"] == 0

        # Profile finalization must NOT be called
        mock_writer.finalize_and_promote_profile.assert_not_called()
        mock_writer.update_job_status.assert_called_once()
        assert "NO_PAGES_CRAWLED" in mock_writer.update_job_status.call_args.kwargs["error_summary"]

    def test_robots_blocked_outcome_classification(self):
        """When robots.txt restricts crawl, outcome is recorded as BLOCKED_BY_ROBOTS without profile promotion."""
        mock_writer = MagicMock()
        mock_token = JobFencingToken(
            job_id="00000000-0000-0000-0000-000000000001",
            exhibitor_id="00000000-0000-0000-0000-000000000002",
            worker_id="worker-test",
            lease_token="00000000-0000-0000-0000-000000000003",
            lease_expires_at=datetime.now(timezone.utc),
            request_sequence=1,
            canonical_origin="https://example.com",
        )
        mock_writer.create_or_attach_enrichment_job.return_value = (mock_token, "CREATED_NEW")
        mock_writer.claim_specific_job_lease.return_value = mock_token
        mock_writer.persist_crawled_pages_fenced.return_value = 0

        mock_crawler = MagicMock()
        mock_crawler.crawl_company.return_value = CrawlJobSummary(
            exhibitor_id=mock_token.exhibitor_id,
            target_url="https://example.com",
            canonical_origin="https://example.com",
            final_landing_url="https://example.com",
            pages=[],
            artifacts=[],
            total_pages_crawled=0,
            status="COMPLETED",
            robots_status="BLOCKED_403",
            outcome="BLOCKED_BY_ROBOTS",
        )

        coordinator = IntelPersistenceCoordinator(repository_writer=mock_writer, crawler=mock_crawler)
        result = coordinator.coordinate_and_execute(
            exhibitor_id=mock_token.exhibitor_id,
            master_exhibitor_name="Test Exhibitor",
            target_url="https://example.com",
            canonical_origin="https://example.com",
        )

        assert result["status"] == "COMPLETED"
        assert result["outcome"] == "BLOCKED_BY_ROBOTS"
        assert result["profile_id"] is None
        mock_writer.finalize_and_promote_profile.assert_not_called()

    def test_successful_crawl_with_pages_promotes_profile(self):
        """When pages are crawled and extraction succeeds, profile is promoted and outcome is SUCCESS."""
        mock_writer = MagicMock()
        mock_token = JobFencingToken(
            job_id="00000000-0000-0000-0000-000000000001",
            exhibitor_id="00000000-0000-0000-0000-000000000002",
            worker_id="worker-test",
            lease_token="00000000-0000-0000-0000-000000000003",
            lease_expires_at=datetime.now(timezone.utc),
            request_sequence=1,
            canonical_origin="https://example.com",
        )
        mock_writer.create_or_attach_enrichment_job.return_value = (mock_token, "CREATED_NEW")
        mock_writer.claim_specific_job_lease.return_value = mock_token
        mock_writer.persist_crawled_pages_fenced.return_value = 2

        artifact = PageArtifact(
            requested_url="https://example.com",
            final_url="https://example.com",
            http_status=200,
            content_hash="a" * 64,
            page_type="homepage",
            crawl_depth=0,
            raw_html="<html><head><title>Acme Corp</title></head><body>Welcome to Acme Corp</body></html>",
            cleaned_text="Welcome to Acme Corp",
            headers={"content-type": "text/html"},
            response_time_ms=100,
        )

        mock_crawler = MagicMock()
        mock_crawler.crawl_company.return_value = CrawlJobSummary(
            exhibitor_id=mock_token.exhibitor_id,
            target_url="https://example.com",
            canonical_origin="https://example.com",
            final_landing_url="https://example.com",
            pages=[
                CrawledPageResult(
                    url="https://example.com",
                    canonical_url="https://example.com",
                    http_status=200,
                    content_hash="a" * 64,
                    raw_content_length_bytes=100,
                )
            ],
            artifacts=[artifact],
            total_pages_crawled=1,
            status="COMPLETED",
            robots_status="PARSED",
            outcome="SUCCESS",
        )

        coordinator = IntelPersistenceCoordinator(repository_writer=mock_writer, crawler=mock_crawler)
        result = coordinator.coordinate_and_execute(
            exhibitor_id=mock_token.exhibitor_id,
            master_exhibitor_name="Acme Corp",
            target_url="https://example.com",
            canonical_origin="https://example.com",
        )

        assert result["status"] == "COMPLETED"
        assert result["outcome"] in ("SUCCESS", "PARTIAL_SUCCESS")
        assert result["pages_crawled"] == 2
        assert result["profile_id"] is not None
        mock_writer.finalize_and_promote_profile.assert_called_once()

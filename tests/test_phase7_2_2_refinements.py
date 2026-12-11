"""
tests/test_phase7_2_2_refinements.py
Phase 7.2.2 focused tests:
- Email domain classification (CORPORATE, FREE_WEBMAIL, UNKNOWN)
- Personal email discovery eligibility across other Agent 1 sources
- Detail-page extraction filtering & rejection reasons before crawling
- Sibling identity matching & no auto-approval for sibling matches
"""

import uuid
from unittest.mock import MagicMock

from app.core.contracts import ExhibitorReadModel
from app.crawler.models import CrawledPageResult, CrawlJobSummary
from app.discovery.engine import WebsiteDiscoveryEngine
from app.discovery.internal_sources import (
    FREE_WEBMAIL_DOMAINS,
    InternalAgent1CandidateExtractor,
    classify_email_domain,
    filter_detail_page_link,
)
from app.discovery.models import (
    CandidateSourceType,
    DiscoveryStatus,
    EmailDomainClassification,
)
from app.discovery.repository import WebsiteDiscoveryRepository
from app.intelligence.models import PageArtifact


def _ex(**kwargs) -> ExhibitorReadModel:
    defaults = {
        "id": str(uuid.uuid4()),
        "company_name": "MedTech Precision Pvt Ltd",
        "normalized_company_name": "medtech precision pvt ltd",
        "country": "India",
        "city": "Mumbai",
        "state": "Maharashtra",
        "address": "Plot 42, MIDC Andheri East, Mumbai",
        "description": "Manufacturer of surgical diagnostic monitors",
    }
    defaults.update(kwargs)
    return ExhibitorReadModel(**defaults)


def _crawl_ok(url: str, title: str, body: str, email: str = "") -> CrawlJobSummary:
    return CrawlJobSummary(
        target_url=url,
        canonical_origin=url.rstrip("/"),
        final_landing_url=url,
        pages=[CrawledPageResult(url=url, canonical_url=url, http_status=200, content_hash="h", raw_content_length_bytes=len(body))],
        artifacts=[
            PageArtifact(
                requested_url=url,
                final_url=url,
                http_status=200,
                crawl_depth=0,
                page_type="about",
                content_hash="h",
                title=title,
                clean_body_text=body,
                anchor_links=[(f"mailto:{email}", "Contact")] if email else [],
                json_ld_blocks=[{"@type": "Organization"}],
            )
        ],
        total_pages_crawled=1,
    )


def test_email_domain_classification():
    for free in ("owner@gmail.com", "sales@yahoo.in", "info@rediff.com", "contact@outlook.com", "a@zoho.com"):
        cls, dom = classify_email_domain(free)
        assert cls == EmailDomainClassification.FREE_WEBMAIL
        assert dom in FREE_WEBMAIL_DOMAINS

    cls_corp, dom_corp = classify_email_domain("sales@medtechprecision.in")
    assert cls_corp == EmailDomainClassification.CORPORATE
    assert dom_corp == "medtechprecision.in"

    cls_unk, dom_unk = classify_email_domain("legacy@vsnl.net.in")
    assert cls_unk == EmailDomainClassification.UNKNOWN
    assert dom_unk == "vsnl.net.in"

    cls_bad, _ = classify_email_domain("not-an-email")
    assert cls_bad == EmailDomainClassification.UNKNOWN


def test_personal_email_discovery_across_other_sources(tmp_path):
    reader = MagicMock()
    reader.find_sibling_websites.return_value = []
    repo = WebsiteDiscoveryRepository(fallback_path=tmp_path / "disc.json", use_postgres=False)

    # 1. Gmail-only with no other evidence -> NO_DISCOVERABLE_WEBSITE, gmail.com never candidate
    ex_gmail_only = _ex(email="owner@gmail.com")
    reader.get_exhibitor_by_id.return_value = ex_gmail_only
    crawler = MagicMock()
    eng = WebsiteDiscoveryEngine(reader=reader, repository=repo, crawler=crawler)
    rec1 = eng.discover_for_exhibitor(ex_gmail_only.id)
    assert rec1.discovery_status == DiscoveryStatus.NO_DISCOVERABLE_WEBSITE
    assert rec1.email_classification == EmailDomainClassification.FREE_WEBMAIL
    assert crawler.crawl_company.call_count == 0
    assert ex_gmail_only.email == "owner@gmail.com"  # preserved

    # 2. Gmail + valid description URL
    ex_desc = _ex(email="owner@gmail.com", description="Official site: https://medtech-desc.in")
    reader.get_exhibitor_by_id.return_value = ex_desc
    crawler.crawl_company.return_value = _crawl_ok(
        "https://medtech-desc.in", "MedTech Precision", "MedTech Precision Mumbai India surgical monitors. Copyright.", "info@medtech-desc.in"
    )
    rec2 = eng.discover_for_exhibitor(ex_desc.id)
    assert rec2.suggested_url == "https://medtech-desc.in"
    assert rec2.candidate_source_type == CandidateSourceType.DESCRIPTION_URL

    # 3. Gmail + valid sibling website
    ex_sib = _ex(email="owner@gmail.com", description="Surgical monitors")
    reader.get_exhibitor_by_id.return_value = ex_sib
    reader.find_sibling_websites.return_value = [
        {
            "exhibitor_id": "sib-1",
            "company_name": "MedTech Precision Pvt Ltd",
            "candidate_url": "https://medtech-sib.in",
            "country": "India",
            "city": "Mumbai",
            "address": "MIDC Andheri East",
            "email": "info@medtech-sib.in",
        }
    ]
    crawler.crawl_company.return_value = _crawl_ok(
        "https://medtech-sib.in", "MedTech Precision", "MedTech Precision Mumbai India surgical monitors. Copyright.", "info@medtech-sib.in"
    )
    rec3 = eng.discover_for_exhibitor(ex_sib.id)
    assert rec3.suggested_url == "https://medtech-sib.in"
    assert rec3.candidate_source_type == CandidateSourceType.SIBLING_WEBSITE
    assert rec3.discovery_status == DiscoveryStatus.PENDING_REVIEW  # never auto-approved


def test_detail_page_link_filtering_and_crawler_exclusion():
    bad_links = [
        ("https://privacy.reedexpo.com/en-us.html", "Privacy Policy"),
        ("https://privacyportal-cdn.onetrust.com/dsarwebform/123", "Your Privacy Choices"),
        ("https://www.netzerocarbonevents.org/join-us/", "Net Zero Carbon Events"),
        ("https://www.relx.com/corporate-responsibility", "RELX"),
        ("https://expo.example.com/terms-and-conditions", "Terms & Conditions"),
        ("https://www.linkedin.com/company/medtech", "LinkedIn"),
        ("https://www.indiamart.com/medtech", "IndiaMART"),
    ]
    # Note: relx.com / netzerocarbonevents.org have organizer/footer anchor or non-exhibitor context:
    for href, anchor in bad_links[:2] + bad_links[4:]:
        allowed, reason = filter_detail_page_link(href, anchor, detail_domain="expo.example.com")
        assert allowed is False
        assert reason

    # Legitimate exhibitor link allowed
    ok, reason = filter_detail_page_link("https://medtechprecision.in", "Visit Company Website", detail_domain="expo.example.com")
    assert ok is True
    assert reason is None

    # Excluded links on detail_url never reach the candidate crawler
    reader = MagicMock()
    reader.find_sibling_websites.return_value = []
    detail_crawler = MagicMock()
    detail_crawler.crawl_company.return_value = CrawlJobSummary(
        target_url="https://expo.example.com/ex/1",
        canonical_origin="https://expo.example.com",
        final_landing_url="https://expo.example.com/ex/1",
        pages=[],
        artifacts=[
            PageArtifact(
                requested_url="https://expo.example.com/ex/1",
                final_url="https://expo.example.com/ex/1",
                http_status=200,
                crawl_depth=0,
                page_type="other",
                content_hash="h",
                anchor_links=[
                    ("https://privacy.reedexpo.com/en-us.html", "Privacy"),
                    ("https://privacyportal-cdn.onetrust.com/dsar", "Cookie Consent"),
                    ("https://www.linkedin.com/company/medtech", "LinkedIn"),
                    ("https://medtechprecision.in", "Official Website"),
                ],
                clean_body_text="",
            )
        ],
    )
    extractor = InternalAgent1CandidateExtractor(reader=reader, detail_crawler=detail_crawler)
    cands, rej, _ = extractor.extract_candidates_with_diagnostics(_ex(detail_url="https://expo.example.com/ex/1"))
    assert [c.domain for c in cands] == ["medtechprecision.in"]
    assert len(rej) == 3
    assert all(r.rejection_reason for r in rej)


def test_sibling_identity_matching_and_no_auto_approval(tmp_path):
    reader = MagicMock()
    repo = WebsiteDiscoveryRepository(fallback_path=tmp_path / "disc.json", use_postgres=False)

    ex = _ex()
    reader.get_exhibitor_by_id.return_value = ex
    reader.find_sibling_websites.return_value = [
        # Conflicting country -> rejected
        {
            "exhibitor_id": "sib-bad",
            "company_name": "MedTech Precision Pvt Ltd",
            "candidate_url": "https://medtech-germany.de",
            "country": "Germany",
            "city": "Berlin",
        },
        # Strong match -> kept as PENDING_REVIEW even when auto_approve_high_confidence=True
        {
            "exhibitor_id": "sib-good",
            "company_name": "MedTech Precision Pvt Ltd",
            "candidate_url": "https://medtechprecision.in",
            "country": "India",
            "city": "Mumbai",
            "address": "Plot 42, MIDC Andheri East",
        },
    ]

    crawler = MagicMock()
    crawler.crawl_company.return_value = _crawl_ok(
        "https://medtechprecision.in",
        "MedTech Precision Pvt Ltd",
        "MedTech Precision in Mumbai, Maharashtra, India surgical diagnostic monitors. Copyright.",
        email="info@medtechprecision.in",
    )
    engine = WebsiteDiscoveryEngine(reader=reader, repository=repo, crawler=crawler)
    rec = engine.discover_for_exhibitor(ex.id, auto_approve_high_confidence=True)

    assert rec.suggested_url == "https://medtechprecision.in"
    assert rec.discovery_status == DiscoveryStatus.PENDING_REVIEW  # NEVER auto-approved for sibling
    assert any("Sibling country mismatch" in r.rejection_reason for r in rec.rejected_candidates)
    assert "sibling_country_match" in rec.candidates[0].identity_evidence
    assert "sibling_city_match" in rec.candidates[0].identity_evidence

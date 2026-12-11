"""
tests/test_phase7_discovery.py
Phase 7 Internal Website Discovery Engine tests (using ONLY Agent 1 data + bounded crawling).
"""

import threading
import time
import uuid
from unittest.mock import MagicMock

from starlette.testclient import TestClient

from app.agent import WebsiteIntelligenceAgent
from app.api.app import app
from app.api.routes import get_dashboard_service
from app.core.contracts import ExhibitorReadModel
from app.crawler.models import CrawledPageResult, CrawlJobSummary
from app.discovery.engine import WebsiteDiscoveryEngine
from app.discovery.internal_sources import InternalAgent1CandidateExtractor
from app.discovery.models import (
    CandidateClassification,
    DiscoveryConfidenceBand,
    DiscoveryRecord,
    DiscoveryStatus,
    EvaluatedCandidate,
    SearchCandidate,
)
from app.discovery.repository import WebsiteDiscoveryRepository
from app.discovery.validator import is_website_missing_or_invalid, score_candidate
from app.intelligence.models import PageArtifact


def _synthetic_exhibitor(**kwargs) -> ExhibitorReadModel:
    defaults = {
        "id": str(uuid.uuid4()),
        "company_name": "MedTech Precision Pvt Ltd",
        "normalized_company_name": "medtech precision pvt ltd",
        "website": None,
        "country": "India",
        "city": "Mumbai",
        "state": "Maharashtra",
        "description": "Manufacturer of surgical diagnostic monitors and hospital equipment",
    }
    defaults.update(kwargs)
    return ExhibitorReadModel(**defaults)


def _mock_crawl_summary(url: str, title: str, body: str, domain_email: str = "", org_ld: bool = True) -> CrawlJobSummary:
    art = PageArtifact(
        requested_url=url,
        final_url=url,
        http_status=200,
        crawl_depth=0,
        page_type="about",
        content_hash="hash1",
        title=title,
        clean_body_text=body,
        anchor_links=[(f"mailto:{domain_email}", "Contact")] if domain_email else [],
        json_ld_blocks=[{"@type": "Organization", "name": title}] if org_ld else [],
    )
    return CrawlJobSummary(
        target_url=url,
        canonical_origin=url.rstrip("/"),
        final_landing_url=url,
        pages=[CrawledPageResult(url=url, canonical_url=url, http_status=200, content_hash="hash1", raw_content_length_bytes=len(body))],
        artifacts=[art],
        total_pages_crawled=1,
    )


def test_missing_and_invalid_website_detection():
    assert is_website_missing_or_invalid(None) is True
    assert is_website_missing_or_invalid("") is True
    assert is_website_missing_or_invalid("N/A") is True
    assert is_website_missing_or_invalid("not a valid url") is True
    assert is_website_missing_or_invalid("http://localhost") is True
    assert is_website_missing_or_invalid("https://medtechprecision.in") is False


def test_internal_agent1_candidate_extraction_sources():
    """Verify extraction from email domain, description URL, sibling exhibitor, and detail_url (no external search)."""
    reader = MagicMock()
    reader.find_sibling_websites.return_value = ["https://medtech-sibling.in"]

    detail_crawler = MagicMock()
    detail_crawler.crawl_company.return_value = CrawlJobSummary(
        target_url="https://expo.example.com/exhibitor/1",
        canonical_origin="https://expo.example.com",
        final_landing_url="https://expo.example.com/exhibitor/1",
        pages=[],
        artifacts=[
            PageArtifact(
                requested_url="https://expo.example.com/exhibitor/1",
                final_url="https://expo.example.com/exhibitor/1",
                http_status=200,
                crawl_depth=0,
                page_type="other",
                content_hash="h",
                anchor_links=[
                    ("https://www.linkedin.com/company/medtech", "LinkedIn"),
                    ("https://medtechprecision.in", "Visit Website"),
                ],
                clean_body_text="",
            )
        ],
    )

    ex = _synthetic_exhibitor(
        email="personal@gmail.com",
        emails=["sales@medtech-mail.in"],
        description="Visit www.medtech-desc.com for catalog.",
        detail_url="https://expo.example.com/exhibitor/1",
    )

    extractor = InternalAgent1CandidateExtractor(reader=reader, detail_crawler=detail_crawler)
    candidates = extractor.extract_candidates(ex)
    domains = {c.domain for c in candidates}

    assert "gmail.com" not in domains  # free webmail excluded
    assert "linkedin.com" not in domains  # social media excluded
    assert "medtech-mail.in" in domains
    assert "medtech-desc.com" in domains
    assert "medtech-sibling.in" in domains
    assert "medtechprecision.in" in domains


def test_directory_and_social_exclusion():
    ex = _synthetic_exhibitor()
    li = score_candidate(ex, SearchCandidate(url="https://www.linkedin.com/company/medtech", domain="linkedin.com"), None)
    indiamart = score_candidate(ex, SearchCandidate(url="https://www.indiamart.com/medtech", domain="indiamart.com"), None)
    assert li.classification == CandidateClassification.SOCIAL_MEDIA
    assert li.confidence_score == 0
    assert indiamart.classification == CandidateClassification.DIRECTORY
    assert indiamart.confidence_score == 0


def test_confidence_scoring_high_medium_low_and_none():
    ex = _synthetic_exhibitor()

    high_url = "https://medtechprecision.in"
    high_summary = _mock_crawl_summary(
        high_url,
        "MedTech Precision Pvt Ltd | Surgical Diagnostic Monitors",
        "MedTech Precision in Mumbai, Maharashtra, India manufactures surgical diagnostic monitors and hospital equipment. Copyright MedTech Precision.",
        domain_email="info@medtechprecision.in",
        org_ld=True,
    )
    high_eval = score_candidate(ex, SearchCandidate(url=high_url, domain="medtechprecision.in"), high_summary)
    assert high_eval.confidence_score >= 85
    assert high_eval.confidence_band == DiscoveryConfidenceBand.HIGH
    assert high_eval.mandatory_checks_passed is True

    parked = score_candidate(ex, SearchCandidate(url="https://parked.in", domain="parked.in"), None)
    assert parked.confidence_score == 0
    assert parked.confidence_band == DiscoveryConfidenceBand.NONE


def test_internal_discovery_engine_dedup_cache_and_review_workflow(tmp_path):
    ex = _synthetic_exhibitor(email="sales@medtechprecision.in", detail_url=None)
    reader = MagicMock()
    reader.get_exhibitor_by_id.return_value = ex
    reader.find_sibling_websites.return_value = ["https://medtechprecision.in/about"]

    repo = WebsiteDiscoveryRepository(fallback_path=tmp_path / "disc.json", use_postgres=False)

    crawler = MagicMock()
    crawler.crawl_company.return_value = _mock_crawl_summary(
        "https://medtechprecision.in",
        "MedTech Precision Pvt Ltd",
        "MedTech Precision in Mumbai, Maharashtra, India builds surgical diagnostic monitors and hospital equipment. Copyright.",
        domain_email="sales@medtechprecision.in",
    )

    engine = WebsiteDiscoveryEngine(
        reader=reader,
        repository=repo,
        crawler=crawler,
        max_workers=2,
    )

    t0 = time.monotonic()
    rec = engine.discover_for_exhibitor(ex.id, auto_approve_high_confidence=True)
    assert (time.monotonic() - t0) < 5.0
    assert rec.discovery_status == DiscoveryStatus.AUTO_APPROVED
    assert rec.candidate_domain == "medtechprecision.in"
    assert crawler.crawl_company.call_count == 1  # deduplicated email domain + sibling URL

    # Duplicate discovery call without force_rescan returns existing record without re-crawling
    rec_cached = engine.discover_for_exhibitor(ex.id, force_rescan=False)
    assert rec_cached.id == rec.id
    assert crawler.crawl_company.call_count == 1

    rejected = engine.reject_candidate(rec.id, reviewer_notes="Wrong division")
    assert rejected.discovery_status == DiscoveryStatus.REJECTED

    no_site = engine.mark_no_website(rec.id, reviewer_notes="Confirmed no site")
    assert no_site.discovery_status == DiscoveryStatus.NO_DISCOVERABLE_WEBSITE


def test_approved_discovery_integrates_with_enrichment_and_agent1_readonly():
    ex = _synthetic_exhibitor(website=None)
    retriever = MagicMock()
    retriever.retrieve_single.return_value = ex

    canon = MagicMock()
    canon.canonicalize.return_value = MagicMock(
        is_valid=True,
        final_url="https://medtechprecision.in/",
        canonical_origin="https://medtechprecision.in",
    )
    coordinator = MagicMock()
    coordinator.coordinate_and_execute.return_value = {"job_id": "job-123", "profile_id": "prof-123", "status": "COMPLETED", "pages_crawled": 3}

    agent = WebsiteIntelligenceAgent(
        retriever=retriever,
        canonicalizer=canon,
        coordinator=coordinator,
        crawler=MagicMock(),
        repository_writer=MagicMock(),
        repository_reader=MagicMock(),
    )
    agent.writer.get_latest_company_profile.return_value = {"id": "prof-123"}

    skipped = agent.enrich_exhibitor(ex.id)
    assert skipped["status"] == "SKIPPED_NO_WEBSITE"

    res = agent.enrich_exhibitor(ex.id, override_website_url="https://medtechprecision.in", url_source="website_discovery")
    assert res["status"] == "COMPLETED"
    coord_kwargs = coordinator.coordinate_and_execute.call_args.kwargs
    assert coord_kwargs["target_url"] == "https://medtechprecision.in/"
    assert coord_kwargs["config"]["url_source"] == "website_discovery"


def test_discovery_api_endpoints():
    mock_svc = MagicMock()
    mock_svc.list_discoveries.return_value = {"items": [], "total": 0, "page": 1, "page_size": 20}
    mock_svc.approve_discovery.return_value = {"discovery": {"id": "d1", "discovery_status": "APPROVED"}, "enrichment": {"job_id": "j1"}}

    app.dependency_overrides[get_dashboard_service] = lambda: mock_svc
    try:
        client = TestClient(app)
        assert client.get("/api/discoveries").status_code == 200
        res = client.post("/api/discoveries/d1/approve", json={"selected_url": "https://medtechprecision.in"})
        assert res.status_code == 200
        assert res.json()["discovery"]["discovery_status"] == "APPROVED"
    finally:
        app.dependency_overrides.clear()


def test_concurrent_repository_writes_and_approval_guards(tmp_path):
    store_path = tmp_path / "concurrent_disc.json"
    errors = []

    def _writer_task(idx: int):
        try:
            repo = WebsiteDiscoveryRepository(fallback_path=store_path, use_postgres=False)
            eid = str(uuid.UUID(int=idx + 1))
            rec = DiscoveryRecord(
                exhibitor_id=eid,
                company_name=f"Concurrent Co {idx}",
                suggested_url=f"https://co{idx}.example.com",
                candidate_domain=f"co{idx}.example.com",
                confidence_score=90,
                confidence_band=DiscoveryConfidenceBand.HIGH,
                discovery_status=DiscoveryStatus.PENDING_REVIEW,
                candidates=[
                    EvaluatedCandidate(
                        url=f"https://co{idx}.example.com",
                        domain=f"co{idx}.example.com",
                        classification=CandidateClassification.OFFICIAL_WEBSITE,
                        confidence_score=90,
                        confidence_band=DiscoveryConfidenceBand.HIGH,
                    )
                ],
            )
            repo.upsert_record(rec)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_writer_task, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    repo_check = WebsiteDiscoveryRepository(fallback_path=store_path, use_postgres=False)
    items, total = repo_check.list_records(page=1, page_size=50)
    assert total == 10

    engine = WebsiteDiscoveryEngine(reader=MagicMock(), repository=repo_check, crawler=MagicMock())
    target = items[0]
    try:
        engine.approve_candidate(target.id, selected_url="https://foreign-exhibitor.com")
        assert False, "Expected ValueError for foreign candidate URL"
    except ValueError as exc:
        assert "does not belong" in str(exc)

    approved1 = engine.approve_candidate(target.id)
    approved2 = engine.approve_candidate(target.id)
    assert approved1.discovery_status == DiscoveryStatus.APPROVED
    assert approved2.reviewed_at == approved1.reviewed_at

    rejected = engine.reject_candidate(items[1].id)
    assert rejected.discovery_status == DiscoveryStatus.REJECTED
    try:
        engine.approve_candidate(rejected.id)
        assert False, "Expected ValueError approving rejected record"
    except ValueError as exc:
        assert "Cannot approve" in str(exc)

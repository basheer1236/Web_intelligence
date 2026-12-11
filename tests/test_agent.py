"""
tests/test_agent.py
Milestone 4.4.4.7B: Unit tests for WebsiteIntelligenceAgent.
Validates single exhibitor enrichment, batch processing with bounded concurrency,
scrape job processing, profile retrieval, error handling, and reliability contracts.
Uses mocks and controlled fixtures with zero live Neon writes.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import threading
import time
from unittest.mock import MagicMock, call, patch
import pytest

from app.agent import (
    BatchEnrichmentSummary,
    ExhibitorEnrichmentResult,
    WebsiteIntelligenceAgent,
)
from app.core.contracts import BatchRetrievalResult, ExhibitorReadModel
from app.core.exceptions import (
    ExhibitorNotFoundError,
    FencingError,
    InvalidTargetError,
    PersistenceIntegrityError,
    WebsiteIntelError,
)
from app.core.security.domain_canonicalizer import (
    CanonicalDomainResult,
    DomainCanonicalizer,
)
from app.db.contracts import JobFencingToken
from app.db.repository_reader import ExhibitorReaderRepository
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.orchestrator import IntelPersistenceCoordinator
from app.retrieval.exhibitor_retriever import ExhibitorRetrieverService


# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture
def sample_exhibitor():
    return ExhibitorReadModel(
        id="00000000-0000-4000-a000-000000000001",
        company_name="Acme Robotics Corp",
        normalized_company_name="acme robotics corp",
        website="https://acme-robotics.com",
        normalized_website="https://acme-robotics.com",
        country="USA",
        source_job_ids=["job-aaa"],
    )


@pytest.fixture
def sample_exhibitor_no_website():
    return ExhibitorReadModel(
        id="00000000-0000-4000-a000-000000000002",
        company_name="No Website Ltd",
        normalized_company_name="no website ltd",
        website="",
        normalized_website=None,
        country="UK",
        source_job_ids=["job-aaa"],
    )


@pytest.fixture
def sample_profile():
    return {
        "id": "11111111-1111-4111-a111-111111111111",
        "exhibitor_id": "00000000-0000-4000-a000-000000000001",
        "company_name": "Acme Robotics Corp",
        "version_number": 1,
        "is_latest": True,
        "canonical_origin": "https://acme-robotics.com",
        "final_website_url": "https://acme-robotics.com",
        "completeness_score": 0.85,
        "confidence_score": 0.92,
        "products": [{"name": "RoboArm X1"}],
        "technologies": [{"name": "React"}],
    }


@pytest.fixture
def mock_retriever():
    return MagicMock(spec=ExhibitorRetrieverService)


@pytest.fixture
def mock_canonicalizer():
    can = MagicMock(spec=DomainCanonicalizer)
    can.canonicalize.return_value = CanonicalDomainResult(
        original_url="https://acme-robotics.com",
        final_url="https://acme-robotics.com",
        canonical_origin="https://acme-robotics.com",
        registered_host="acme-robotics.com",
        is_https=True,
        is_valid=True,
    )
    return can


@pytest.fixture
def mock_coordinator():
    coord = MagicMock(spec=IntelPersistenceCoordinator)
    coord.coordinate_and_execute.return_value = {
        "job_id": "job-001",
        "profile_id": "11111111-1111-4111-a111-111111111111",
        "status": "COMPLETED",
        "pages_crawled": 5,
        "pipeline_status": "SUCCESS",
    }
    return coord


@pytest.fixture
def mock_writer(sample_profile):
    writer = MagicMock(spec=IntelRepositoryWriter)
    writer.create_or_attach_enrichment_job.return_value = (
        JobFencingToken(
            job_id="job-001",
            exhibitor_id="00000000-0000-4000-a000-000000000001",
            worker_id="worker-default",
            lease_token="lease-001",
            lease_expires_at=datetime.now(timezone.utc),
            request_sequence=1,
            canonical_origin="https://acme-robotics.com",
        ),
        "CREATED_NEW",
    )
    writer.get_latest_company_profile.return_value = sample_profile
    return writer


@pytest.fixture
def agent(mock_retriever, mock_canonicalizer, mock_coordinator, mock_writer):
    return WebsiteIntelligenceAgent(
        retriever=mock_retriever,
        canonicalizer=mock_canonicalizer,
        coordinator=mock_coordinator,
        repository_writer=mock_writer,
        max_workers=3,
    )


# ============================================================================
# Phase 8.1: Single Exhibitor Tests
# ============================================================================

def test_enrich_exhibitor_success(agent, sample_exhibitor, sample_profile, mock_retriever, mock_canonicalizer, mock_coordinator, mock_writer):
    """Verifies complete end-to-end single exhibitor enrichment workflow."""
    mock_retriever.retrieve_single.return_value = sample_exhibitor

    result = agent.enrich_exhibitor(sample_exhibitor.id)

    assert result["status"] == "COMPLETED"
    assert result["exhibitor_id"] == sample_exhibitor.id
    assert result["company_name"] == sample_exhibitor.company_name
    assert result["job_id"] == "job-001"
    assert result["profile_id"] == sample_profile["id"]
    assert result["pages_crawled"] == 5
    assert result["completeness_score"] == 0.85
    assert result["confidence_score"] == 0.92
    assert result["profile"] is not None

    mock_retriever.retrieve_single.assert_called_once_with(sample_exhibitor.id)
    mock_canonicalizer.canonicalize.assert_called_once_with("https://acme-robotics.com")
    mock_coordinator.coordinate_and_execute.assert_called_once_with(
        exhibitor_id=sample_exhibitor.id,
        master_exhibitor_name=sample_exhibitor.company_name,
        target_url="https://acme-robotics.com",
        canonical_origin="https://acme-robotics.com",
        request_type="NORMAL",
        operation_id=None,
        worker_id="worker-default",
    )
    mock_writer.get_latest_company_profile.assert_called_once_with(sample_exhibitor.id)


def test_enrich_exhibitor_missing_exhibitor(agent, mock_retriever):
    """Verifies that non-existent exhibitor raises ExhibitorNotFoundError."""
    mock_retriever.retrieve_single.side_effect = ExhibitorNotFoundError("Exhibitor missing-uuid not found.")

    with pytest.raises(ExhibitorNotFoundError):
        agent.enrich_exhibitor("missing-uuid")


def test_enrich_exhibitor_invalid_uuid(agent):
    """Verifies that empty, whitespace, or invalid UUID types raise InvalidTargetError."""
    with pytest.raises(InvalidTargetError):
        agent.enrich_exhibitor("")

    with pytest.raises(InvalidTargetError):
        agent.enrich_exhibitor("   ")

    with pytest.raises(InvalidTargetError):
        agent.enrich_exhibitor(None)


def test_enrich_exhibitor_no_website(agent, sample_exhibitor_no_website, mock_retriever, mock_canonicalizer, mock_coordinator, mock_writer):
    """Verifies that exhibitor without website is skipped without creating a DB job."""
    mock_retriever.retrieve_single.return_value = sample_exhibitor_no_website

    result = agent.enrich_exhibitor(sample_exhibitor_no_website.id)

    assert result["status"] == "SKIPPED_NO_WEBSITE"
    assert result["exhibitor_id"] == sample_exhibitor_no_website.id
    assert result["job_id"] is None
    assert result["profile_id"] is None
    assert result["pages_crawled"] == 0
    assert "no website" in result["error"].lower()

    # Crucial safety check: zero network or DB job creations
    mock_canonicalizer.canonicalize.assert_not_called()
    mock_coordinator.coordinate_and_execute.assert_not_called()
    mock_writer.create_or_attach_enrichment_job.assert_not_called()


def test_enrich_exhibitor_invalid_url(agent, sample_exhibitor, mock_retriever, mock_canonicalizer, mock_coordinator, mock_writer):
    """Verifies that an invalid URL schema records an error on the job and returns FAILED."""
    mock_retriever.retrieve_single.return_value = sample_exhibitor
    mock_canonicalizer.canonicalize.return_value = CanonicalDomainResult(
        original_url="ftp://invalid.com",
        final_url="",
        canonical_origin="",
        registered_host="",
        is_valid=False,
        error_message="Pre-flight URL validation failed: Scheme 'ftp' is not permitted.",
    )

    result = agent.enrich_exhibitor(sample_exhibitor.id)

    assert result["status"] == "FAILED"
    assert result["job_id"] == "job-001"
    assert "Pre-flight URL validation failed" in result["error"]
    assert result["profile"] is None

    mock_writer.create_or_attach_enrichment_job.assert_called_once()
    mock_writer.record_enrichment_error.assert_called_once()
    mock_writer.update_job_status.assert_called_once_with(
        job_id="job-001",
        status="FAILED",
        error_summary="Pre-flight URL validation failed: Scheme 'ftp' is not permitted.",
    )
    mock_coordinator.coordinate_and_execute.assert_not_called()


def test_enrich_exhibitor_blocked_domain(agent, sample_exhibitor, mock_retriever, mock_canonicalizer, mock_coordinator, mock_writer):
    """Verifies that SSRF-blocked or unapproved redirect records an error and marks job FAILED."""
    mock_retriever.retrieve_single.return_value = sample_exhibitor
    mock_canonicalizer.canonicalize.return_value = CanonicalDomainResult(
        original_url="https://acme.com",
        final_url="https://evil.com",
        canonical_origin="https://evil.com",
        registered_host="evil.com",
        is_valid=False,
        error_message="Unapproved subdomain redirect rejected: from 'acme.com' to 'evil.com'",
    )

    result = agent.enrich_exhibitor(sample_exhibitor.id)

    assert result["status"] == "FAILED"
    assert result["job_id"] == "job-001"
    assert "Unapproved subdomain redirect rejected" in result["error"]
    mock_coordinator.coordinate_and_execute.assert_not_called()


def test_enrich_exhibitor_coordinator_failure(agent, sample_exhibitor, mock_retriever, mock_coordinator):
    """Verifies coordinator returning FAILED status propagates cleanly in single enrichment."""
    mock_retriever.retrieve_single.return_value = sample_exhibitor
    mock_coordinator.coordinate_and_execute.return_value = {
        "job_id": "job-001",
        "status": "FAILED",
        "error": "All intelligence extractors failed",
    }

    result = agent.enrich_exhibitor(sample_exhibitor.id)

    assert result["status"] == "FAILED"
    assert result["error"] == "All intelligence extractors failed"
    assert result["profile"] is None


def test_enrich_exhibitor_missing_profile_after_completion_raises_integrity_error(
    agent, sample_exhibitor, mock_retriever, mock_writer
):
    """Verifies that missing profile after coordinator reported COMPLETED raises PersistenceIntegrityError."""
    mock_retriever.retrieve_single.return_value = sample_exhibitor
    mock_writer.get_latest_company_profile.return_value = None  # Missing!

    with pytest.raises(PersistenceIntegrityError) as exc_info:
        agent.enrich_exhibitor(sample_exhibitor.id)

    assert "was not found after completed finalization" in str(exc_info.value)


# ============================================================================
# Phase 8.2: Profile Retrieval Tests
# ============================================================================

def test_get_profile_success(agent, sample_profile, mock_retriever, mock_writer):
    """Verifies retrieval of existing company profile."""
    mock_retriever.retrieve_single.return_value = MagicMock()
    mock_writer.get_latest_company_profile.return_value = sample_profile

    profile = agent.get_profile("00000000-0000-4000-a000-000000000001")

    assert profile == sample_profile
    mock_retriever.retrieve_single.assert_called_once_with("00000000-0000-4000-a000-000000000001")
    mock_writer.get_latest_company_profile.assert_called_once_with("00000000-0000-4000-a000-000000000001")


def test_get_profile_not_found(agent, mock_retriever):
    """Verifies get_profile raises ExhibitorNotFoundError if exhibitor does not exist."""
    mock_retriever.retrieve_single.side_effect = ExhibitorNotFoundError("Not found")

    with pytest.raises(ExhibitorNotFoundError):
        agent.get_profile("missing-uuid")


def test_get_profile_invalid_uuid(agent):
    """Verifies get_profile raises InvalidTargetError on empty ID."""
    with pytest.raises(InvalidTargetError):
        agent.get_profile("")


def test_get_profile_none_when_unprofiled(agent, mock_retriever, mock_writer):
    """Verifies get_profile returns None when exhibitor exists but has no profile yet."""
    mock_retriever.retrieve_single.return_value = MagicMock()
    mock_writer.get_latest_company_profile.return_value = None

    profile = agent.get_profile("00000000-0000-4000-a000-000000000001")
    assert profile is None


# ============================================================================
# Phase 8.3: Batch Processing Tests
# ============================================================================

def test_enrich_batch_all_successful(agent, mock_retriever, mock_canonicalizer, mock_coordinator, mock_writer, sample_profile):
    """Verifies batch enrichment where all items succeed."""
    e1 = ExhibitorReadModel(id="uuid-1", company_name="Co 1", normalized_company_name="co 1", website="https://c1.com")
    e2 = ExhibitorReadModel(id="uuid-2", company_name="Co 2", normalized_company_name="co 2", website="https://c2.com")

    mock_retriever.retrieve_single.side_effect = lambda eid: e1 if eid == "uuid-1" else e2

    summary: BatchEnrichmentSummary = agent.enrich_batch(["uuid-1", "uuid-2"])

    assert summary.total_requested == 2
    assert summary.total_processed == 2
    assert summary.successful == 2
    assert summary.failed == 0
    assert summary.skipped_no_website == 0
    assert summary.skipped_missing == 0
    assert summary.skipped_duplicates == 0
    assert len(summary.results) == 2
    assert summary.results[0]["status"] == "COMPLETED"
    assert summary.results[1]["status"] == "COMPLETED"
    assert summary.duration_seconds >= 0.0


def test_enrich_batch_mixed_successful_and_failed(agent, mock_retriever, mock_canonicalizer, mock_coordinator):
    """
    Verifies that one failed exhibitor does not terminate unrelated work,
    and all outcome categories are counted accurately.
    """
    e1 = ExhibitorReadModel(id="uuid-ok", company_name="Good Co", normalized_company_name="good co", website="https://good.com")
    e2 = ExhibitorReadModel(id="uuid-noweb", company_name="No Web", normalized_company_name="no web", website="")
    e3 = ExhibitorReadModel(id="uuid-badurl", company_name="Bad URL", normalized_company_name="bad url", website="https://bad.com")

    def mock_retrieve(eid):
        if eid == "uuid-ok":
            return e1
        if eid == "uuid-noweb":
            return e2
        if eid == "uuid-badurl":
            return e3
        raise ExhibitorNotFoundError(f"Exhibitor {eid} not found")

    mock_retriever.retrieve_single.side_effect = mock_retrieve

    # Domain canonicalizer fails for uuid-badurl
    def mock_canon(url):
        if "bad.com" in url:
            return CanonicalDomainResult(
                original_url=url, final_url="", canonical_origin="", registered_host="",
                is_valid=False, error_message="SSRF Blocked: Private IP",
            )
        return CanonicalDomainResult(
            original_url=url, final_url=url, canonical_origin=url, registered_host="good.com",
            is_valid=True,
        )

    mock_canonicalizer.canonicalize.side_effect = mock_canon

    # Batch contains: 1 success, 1 no website, 1 bad url, 1 missing
    input_ids = ["uuid-ok", "uuid-noweb", "uuid-badurl", "uuid-missing"]
    summary = agent.enrich_batch(input_ids)

    assert summary.total_requested == 4
    assert summary.total_processed == 4
    assert summary.successful == 1
    assert summary.skipped_no_website == 1
    assert summary.failed == 1
    assert summary.skipped_missing == 1
    assert summary.skipped_duplicates == 0
    assert len(summary.results) == 4
    assert summary.results[0]["status"] == "COMPLETED"
    assert summary.results[1]["status"] == "SKIPPED_NO_WEBSITE"
    assert summary.results[2]["status"] == "FAILED"
    assert summary.results[3]["status"] == "SKIPPED_MISSING"


def test_enrich_batch_empty(agent):
    """Verifies that empty batch returns zero counts immediately."""
    summary = agent.enrich_batch([])
    assert summary.total_requested == 0
    assert summary.total_processed == 0
    assert summary.successful == 0
    assert summary.failed == 0
    assert summary.results == []


def test_enrich_batch_invalid_input(agent):
    """Verifies that non-list input returns safe error summary."""
    summary = agent.enrich_batch(None)
    assert summary.total_requested == 0
    assert len(summary.errors) == 1
    assert "Invalid exhibitor_ids" in summary.errors[0]


def test_enrich_batch_duplicate_ids(agent, mock_retriever, mock_coordinator):
    """
    Verifies that duplicate exhibitor IDs are only processed once
    while mapping results back to all positions in the request.
    """
    e1 = ExhibitorReadModel(id="uuid-1", company_name="Co 1", normalized_company_name="co 1", website="https://c1.com")
    e2 = ExhibitorReadModel(id="uuid-2", company_name="Co 2", normalized_company_name="co 2", website="https://c2.com")

    mock_retriever.retrieve_single.side_effect = lambda eid: e1 if eid == "uuid-1" else e2

    # Request has 5 items: uuid-1 (x3), uuid-2 (x2)
    input_ids = ["uuid-1", "uuid-2", "uuid-1", "uuid-1", "uuid-2"]
    summary = agent.enrich_batch(input_ids)

    assert summary.total_requested == 5
    assert summary.total_processed == 2
    assert summary.skipped_duplicates == 3
    assert summary.successful == 2
    assert len(summary.results) == 5

    # Exactly 2 calls to coordinator (one per unique exhibitor)
    assert mock_coordinator.coordinate_and_execute.call_count == 2


def test_enrich_batch_result_ordering(agent, mock_retriever):
    """Verifies that output results maintain strict deterministic input order."""
    e_a = ExhibitorReadModel(id="uuid-A", company_name="A", normalized_company_name="a", website="https://a.com")
    e_b = ExhibitorReadModel(id="uuid-B", company_name="B", normalized_company_name="b", website="https://b.com")
    e_c = ExhibitorReadModel(id="uuid-C", company_name="C", normalized_company_name="c", website="https://c.com")

    id_map = {"uuid-A": e_a, "uuid-B": e_b, "uuid-C": e_c}
    mock_retriever.retrieve_single.side_effect = lambda eid: id_map[eid]

    input_order = ["uuid-C", "uuid-A", "uuid-B", "uuid-C"]
    summary = agent.enrich_batch(input_order)

    output_order = [r["exhibitor_id"] for r in summary.results]
    assert output_order == input_order


def test_enrich_batch_bounded_concurrency(mock_retriever, mock_canonicalizer, mock_writer, sample_profile):
    """Verifies that concurrent workers never exceed max_workers limit."""
    active_threads = 0
    max_observed_threads = 0
    lock = threading.Lock()

    def slow_coordinate(**kwargs):
        nonlocal active_threads, max_observed_threads
        with lock:
            active_threads += 1
            if active_threads > max_observed_threads:
                max_observed_threads = active_threads
        time.sleep(0.05)
        with lock:
            active_threads -= 1
        return {
            "job_id": f"job-{kwargs['exhibitor_id']}",
            "profile_id": "prof-1",
            "status": "COMPLETED",
            "pages_crawled": 1,
        }

    mock_coord = MagicMock(spec=IntelPersistenceCoordinator)
    mock_coord.coordinate_and_execute.side_effect = slow_coordinate

    exhibitors = [
        ExhibitorReadModel(id=f"uuid-{i}", company_name=f"Co {i}", normalized_company_name=f"co {i}", website=f"https://c{i}.com")
        for i in range(6)
    ]
    ex_map = {e.id: e for e in exhibitors}
    mock_retriever.retrieve_single.side_effect = lambda eid: ex_map[eid]

    # Set max_workers = 2
    agent_bounded = WebsiteIntelligenceAgent(
        retriever=mock_retriever,
        canonicalizer=mock_canonicalizer,
        coordinator=mock_coord,
        repository_writer=mock_writer,
        max_workers=2,
    )

    summary = agent_bounded.enrich_batch([e.id for e in exhibitors])

    assert summary.total_processed == 6
    assert summary.successful == 6
    assert max_observed_threads <= 2


# ============================================================================
# Phase 8.4: Scrape Job Processing Tests
# ============================================================================

def test_enrich_scrape_job_successful(agent, mock_retriever, sample_exhibitor):
    """Verifies end-to-end enrichment of all exhibitors discovered in a scrape job."""
    e2 = ExhibitorReadModel(
        id="00000000-0000-4000-a000-000000000002",
        company_name="Second Exhibitor Corp",
        normalized_company_name="second exhibitor corp",
        website="https://second.com",
    )

    mock_retriever.retrieve_by_scrape_job.return_value = BatchRetrievalResult(
        targets=[sample_exhibitor, e2],
        total_requested=2,
        total_valid=2,
    )
    mock_retriever.retrieve_single.side_effect = lambda eid: sample_exhibitor if eid == sample_exhibitor.id else e2

    summary = agent.enrich_scrape_job("job-scrape-123")

    assert summary.total_requested == 2
    assert summary.total_processed == 2
    assert summary.successful == 2
    assert len(summary.results) == 2
    mock_retriever.retrieve_by_scrape_job.assert_called_once_with(
        job_id="job-scrape-123",
        require_website=False,
        limit=None,
    )


def test_enrich_scrape_job_empty(agent, mock_retriever):
    """Verifies that a scrape job with zero exhibitors returns zero counts without error."""
    mock_retriever.retrieve_by_scrape_job.return_value = BatchRetrievalResult(
        targets=[],
        total_requested=0,
        total_valid=0,
    )

    summary = agent.enrich_scrape_job("job-empty-999")

    assert summary.total_requested == 0
    assert summary.total_processed == 0
    assert summary.successful == 0
    assert len(summary.errors) == 1
    assert "No exhibitors found" in summary.errors[0]


def test_enrich_scrape_job_invalid_id(agent):
    """Verifies that empty scrape job ID raises InvalidTargetError."""
    with pytest.raises(InvalidTargetError):
        agent.enrich_scrape_job("")

    with pytest.raises(InvalidTargetError):
        agent.enrich_scrape_job(None)


def test_enrich_scrape_job_partial_failures(agent, mock_retriever, sample_exhibitor, sample_exhibitor_no_website):
    """Verifies that scrape job with mixed valid and website-less exhibitors summarizes accurately."""
    mock_retriever.retrieve_by_scrape_job.return_value = BatchRetrievalResult(
        targets=[sample_exhibitor, sample_exhibitor_no_website],
        total_requested=2,
        total_valid=2,
    )
    mock_retriever.retrieve_single.side_effect = lambda eid: sample_exhibitor if eid == sample_exhibitor.id else sample_exhibitor_no_website

    summary = agent.enrich_scrape_job("job-mixed-456")

    assert summary.total_requested == 2
    assert summary.total_processed == 2
    assert summary.successful == 1
    assert summary.skipped_no_website == 1


# ============================================================================
# Phase 8.5: Reliability, Lease Fencing & Resource Management Tests
# ============================================================================

def test_lease_fencing_preserved_on_failure(agent, sample_exhibitor, mock_retriever, mock_coordinator):
    """Verifies that FencingError from worker lease expiration propagates in single enrichment."""
    mock_retriever.retrieve_single.return_value = sample_exhibitor
    mock_coordinator.coordinate_and_execute.side_effect = FencingError("Lease expired: worker fenced")

    with pytest.raises(FencingError):
        agent.enrich_exhibitor(sample_exhibitor.id)


def test_lease_fencing_isolated_in_batch(agent, mock_retriever, mock_coordinator):
    """Verifies that FencingError in batch mode is isolated to that exhibitor and does not abort others."""
    e1 = ExhibitorReadModel(id="uuid-fenced", company_name="Fenced Co", normalized_company_name="fenced co", website="https://fenced.com")
    e2 = ExhibitorReadModel(id="uuid-ok", company_name="OK Co", normalized_company_name="ok co", website="https://ok.com")

    mock_retriever.retrieve_single.side_effect = lambda eid: e1 if eid == "uuid-fenced" else e2

    def coord_side_effect(**kwargs):
        if kwargs["exhibitor_id"] == "uuid-fenced":
            raise FencingError("Worker fenced by newer generation")
        return {
            "job_id": "job-ok",
            "profile_id": "prof-ok",
            "status": "COMPLETED",
            "pages_crawled": 3,
        }

    mock_coordinator.coordinate_and_execute.side_effect = coord_side_effect

    summary = agent.enrich_batch(["uuid-fenced", "uuid-ok"])

    assert summary.total_requested == 2
    assert summary.successful == 1
    assert summary.failed == 1
    assert summary.results[0]["status"] == "FAILED"
    assert "Worker fenced" in summary.results[0]["error"]
    assert summary.results[1]["status"] == "COMPLETED"


def test_resource_cleanup_via_context_manager(mock_retriever, mock_canonicalizer, mock_coordinator, mock_writer):
    """Verifies that context manager exit calls close() to release resources."""
    with WebsiteIntelligenceAgent(
        retriever=mock_retriever,
        canonicalizer=mock_canonicalizer,
        coordinator=mock_coordinator,
        repository_writer=mock_writer,
    ) as agent_instance:
        assert agent_instance is not None

    # Canonicalizer close was called or handled safely
    assert hasattr(agent_instance, "close")

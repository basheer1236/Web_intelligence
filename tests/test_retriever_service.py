"""
tests/test_retriever_service.py
Unit tests for ExhibitorRetrieverService verifying single retrieval,
batch deduplication, multi-job source retention, and website filtering.
"""

from unittest.mock import MagicMock
import pytest

from app.core.contracts import ExhibitorReadModel
from app.core.exceptions import ExhibitorNotFoundError, InvalidTargetError
from app.db.repository_reader import ExhibitorReaderRepository
from app.retrieval.exhibitor_retriever import ExhibitorRetrieverService


@pytest.fixture
def sample_exhibitors():
    return [
        ExhibitorReadModel(
            id="uuid-1",
            company_name="Acme Corp",
            normalized_company_name="acme corp",
            website="https://acme.com",
            normalized_website="https://acme.com",
            country="USA",
            source_job_ids=["job-1"],
        ),
        ExhibitorReadModel(
            id="uuid-2",
            company_name="Beta Instruments",
            normalized_company_name="beta instruments",
            website="",  # No website!
            normalized_website=None,
            country="Germany",
            source_job_ids=["job-1"],
        ),
        ExhibitorReadModel(
            id="uuid-3",
            company_name="Gamma Solutions",
            normalized_company_name="gamma solutions",
            website="https://gamma.com",
            normalized_website="https://gamma.com",
            country="Japan",
            source_job_ids=["job-2"],
        ),
    ]


def test_retrieve_single_success(sample_exhibitors):
    """Verifies single exhibitor retrieval by UUID."""
    mock_repo = MagicMock(spec=ExhibitorReaderRepository)
    mock_repo.get_exhibitor_by_id.return_value = sample_exhibitors[0]

    service = ExhibitorRetrieverService(repository=mock_repo)
    exhibitor = service.retrieve_single("uuid-1")

    assert exhibitor.id == "uuid-1"
    assert exhibitor.company_name == "Acme Corp"
    assert exhibitor.has_website is True


def test_retrieve_single_not_found():
    """Verifies that non-existent UUID raises ExhibitorNotFoundError."""
    mock_repo = MagicMock(spec=ExhibitorReaderRepository)
    mock_repo.get_exhibitor_by_id.return_value = None

    service = ExhibitorRetrieverService(repository=mock_repo)
    with pytest.raises(ExhibitorNotFoundError):
        service.retrieve_single("unknown-uuid")


def test_retrieve_batch_by_ids_deduplication_and_filtering(sample_exhibitors):
    """
    Verifies batch retrieval:
    - Deduplicates input IDs (e.g. repeated uuid-1).
    - Accurately tracks skipped_no_website (uuid-2 has no website).
    - Accurately tracks skipped_missing (uuid-999 does not exist).
    """
    mock_repo = MagicMock(spec=ExhibitorReaderRepository)
    # Repository returns all found matching unique IDs
    mock_repo.get_exhibitors_by_ids.return_value = [sample_exhibitors[0], sample_exhibitors[1]]

    service = ExhibitorRetrieverService(repository=mock_repo)
    # Pass 4 IDs: uuid-1 (duplicated), uuid-2 (no website), uuid-999 (missing)
    input_ids = ["uuid-1", "uuid-1", "uuid-2", "uuid-999"]
    result = service.retrieve_batch_by_ids(input_ids, require_website=True)

    assert result.total_requested == 4
    assert result.skipped_duplicates == 1
    assert result.skipped_no_website == 1
    assert result.skipped_missing == 1
    assert result.total_valid == 1
    assert len(result.targets) == 1
    assert result.targets[0].id == "uuid-1"


def test_retrieve_multi_jobs_deduplicates_exhibitor_across_jobs(sample_exhibitors):
    """
    Verifies multi-job batch deduplication:
    When the same exhibitor (uuid-1) appeared in Job 1 and Job 2,
    it is included ONCE in targets, and BOTH Job 1 and Job 2 are preserved in source_job_ids.
    """
    mock_repo = MagicMock(spec=ExhibitorReaderRepository)

    # Job 1 has uuid-1 and uuid-2
    exhibitors_job_1 = [
        sample_exhibitors[0].model_copy(update={"source_job_ids": ["job-1"]}),
        sample_exhibitors[1].model_copy(update={"source_job_ids": ["job-1"]}),
    ]
    # Job 2 also has uuid-1 (exhibited again!) plus uuid-3
    exhibitors_job_2 = [
        sample_exhibitors[0].model_copy(update={"source_job_ids": ["job-2"]}),
        sample_exhibitors[2].model_copy(update={"source_job_ids": ["job-2"]}),
    ]

    def mock_get_by_job(job_id, filter_criteria=None):
        if job_id == "job-1":
            return [e for e in exhibitors_job_1 if not (filter_criteria.require_website and not e.has_website)]
        elif job_id == "job-2":
            return [e for e in exhibitors_job_2 if not (filter_criteria.require_website and not e.has_website)]
        return []

    mock_repo.get_exhibitors_by_scrape_job_id.side_effect = mock_get_by_job

    service = ExhibitorRetrieverService(repository=mock_repo)
    batch_result = service.retrieve_multi_jobs(["job-1", "job-2"], require_website=True)

    # Job 1 had uuid-1 (uuid-2 skipped due to no website)
    # Job 2 had uuid-1 and uuid-3
    # Total valid targets must be 2: uuid-1 and uuid-3
    assert batch_result.total_valid == 2
    target_ids = [t.id for t in batch_result.targets]
    assert "uuid-1" in target_ids
    assert "uuid-3" in target_ids

    # Verify uuid-1 retained BOTH source jobs!
    uuid_1_target = next(t for t in batch_result.targets if t.id == "uuid-1")
    assert "job-1" in uuid_1_target.source_job_ids
    assert "job-2" in uuid_1_target.source_job_ids
    assert batch_result.skipped_duplicates == 1

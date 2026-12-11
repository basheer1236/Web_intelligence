"""
tests/test_repository_reader.py
Unit tests for ExhibitorReaderRepository verifying read-only access,
junction table job retrieval, batch deduplication, and failure policies.
"""

from unittest.mock import MagicMock
import pytest

from app.config import DatabaseRole, FailurePolicy
from app.core.contracts import RetrievalFilter
from app.core.exceptions import (
    DatabaseConnectionError,
    InvalidTargetError,
    PermissionViolationError,
)
from app.db.repository_reader import ExhibitorReaderRepository


def test_get_exhibitor_by_id_success(mock_db_manager):
    """Verifies retrieval of a single exhibitor by UUID."""
    cursor = mock_db_manager._mock_cursor
    cursor.fetchone.return_value = {
        "id": "11111111-2222-3333-4444-555555555555",
        "company_name": "Apex Engineering",
        "normalized_company_name": "apex engineering",
        "website": "https://apex-eng.com",
        "normalized_website": "https://apex-eng.com",
        "country": "Germany",
        "city": "Stuttgart",
        "state": "Baden-Württemberg",
        "description": "Precision parts manufacturer",
        "booth": "Hall 3, Stand B22",
        "hall": "3",
        "detail_url": "https://expo.com/exhibitors/apex",
        "first_seen_job_id": "job-1",
        "last_seen_job_id": "job-2",
    }
    cursor.fetchall.return_value = [{"job_id": "job-1"}, {"job_id": "job-2"}]

    repo = ExhibitorReaderRepository(db_manager=mock_db_manager)
    exhibitor = repo.get_exhibitor_by_id("11111111-2222-3333-4444-555555555555")

    assert exhibitor is not None
    assert exhibitor.id == "11111111-2222-3333-4444-555555555555"
    assert exhibitor.company_name == "Apex Engineering"
    assert exhibitor.website == "https://apex-eng.com"
    assert exhibitor.has_website is True
    assert "job-1" in exhibitor.source_job_ids
    assert "job-2" in exhibitor.source_job_ids


def test_get_exhibitor_by_id_not_found(mock_db_manager):
    """Verifies that non-existent UUID returns None."""
    cursor = mock_db_manager._mock_cursor
    cursor.fetchone.return_value = None

    repo = ExhibitorReaderRepository(db_manager=mock_db_manager)
    exhibitor = repo.get_exhibitor_by_id("non-existent-uuid")
    assert exhibitor is None


def test_get_exhibitors_by_scrape_job_id_uses_junction(mock_db_manager):
    """
    Verifies that get_exhibitors_by_scrape_job_id queries scrape_job_exhibitors
    to capture all exhibitors present at the event.
    """
    cursor = mock_db_manager._mock_cursor
    cursor.fetchall.return_value = [
        {
            "id": "uuid-1",
            "company_name": "Alpha Corp",
            "website": "https://alpha.com",
            "normalized_website": "https://alpha.com",
            "country": "USA",
            "booth_at_job": "A10",
            "hall_at_job": "1",
            "job_id": "job-42",
            "first_seen_job_id": "job-10",  # First seen in an earlier job!
        },
        {
            "id": "uuid-2",
            "company_name": "Beta LLC",
            "website": "https://beta.com",
            "normalized_website": "https://beta.com",
            "country": "UK",
            "booth_at_job": "B20",
            "hall_at_job": "2",
            "job_id": "job-42",
            "first_seen_job_id": "job-42",
        },
    ]

    repo = ExhibitorReaderRepository(db_manager=mock_db_manager)
    exhibitors = repo.get_exhibitors_by_scrape_job_id("job-42")

    assert len(exhibitors) == 2
    assert exhibitors[0].id == "uuid-1"
    assert "job-10" in exhibitors[0].source_job_ids
    assert "job-42" in exhibitors[0].source_job_ids
    assert exhibitors[0].booth == "A10"

    # Verify query used scrape_job_exhibitors junction
    executed_sql = cursor.execute.call_args[0][0]
    assert "FROM exhibitor_scraper.scrape_job_exhibitors sje" in executed_sql
    assert "JOIN exhibitor_scraper.exhibitors e ON sje.exhibitor_id = e.id" in executed_sql


def test_get_exhibitors_by_ids_deduplicates_input_uuids(mock_db_manager):
    """Verifies that batch query deduplicates input UUIDs before database execution."""
    cursor = mock_db_manager._mock_cursor
    cursor.fetchall.return_value = [
        {"id": "uuid-1", "company_name": "Alpha Corp", "website": "https://alpha.com"},
        {"id": "uuid-2", "company_name": "Beta LLC", "website": "https://beta.com"},
    ]

    repo = ExhibitorReaderRepository(db_manager=mock_db_manager)
    # Pass duplicate UUIDs in input list
    input_ids = ["uuid-1", "uuid-2", "uuid-1", "uuid-2", "uuid-1"]
    results = repo.get_exhibitors_by_ids(input_ids)

    assert len(results) == 2
    # Verify the SQL parameter had deduplicated list
    param_list = cursor.execute.call_args[0][1][0]
    assert len(param_list) == 2
    assert set(param_list) == {"uuid-1", "uuid-2"}


def test_assert_read_only_blocks_mutations(mock_db_manager):
    """
    Verifies that the repository security guardrail blocks mutating SQL keywords,
    raising PermissionViolationError.
    """
    repo = ExhibitorReaderRepository(db_manager=mock_db_manager)

    with pytest.raises(PermissionViolationError, match="only permits SELECT queries"):
        repo._assert_read_only("INSERT INTO exhibitor_scraper.exhibitors VALUES (...)")

    with pytest.raises(PermissionViolationError, match="only permits SELECT queries"):
        repo._assert_read_only("UPDATE exhibitor_scraper.exhibitors SET company_name = 'X'")

    with pytest.raises(PermissionViolationError, match="only permits SELECT queries"):
        repo._assert_read_only("DELETE FROM exhibitor_scraper.exhibitors WHERE id = '1'")

    with pytest.raises(PermissionViolationError, match="only permits SELECT queries"):
        repo._assert_read_only("DROP TABLE exhibitor_scraper.exhibitors")

    with pytest.raises(PermissionViolationError, match="only permits SELECT queries"):
        repo._assert_read_only("TRUNCATE TABLE exhibitor_scraper.exhibitors")


def test_failure_policy_strict_raises(mock_db_manager, strict_settings):
    """Verifies that STRICT failure policy raises DatabaseConnectionError on SQL errors."""
    mock_db_manager.settings = strict_settings
    cursor = mock_db_manager._mock_cursor
    cursor.execute.side_effect = Exception("PostgreSQL connection terminated")

    repo = ExhibitorReaderRepository(db_manager=mock_db_manager, settings=strict_settings)
    with pytest.raises(DatabaseConnectionError):
        repo.get_exhibitor_by_id("some-uuid")


def test_failure_policy_lenient_returns_none(mock_db_manager, test_settings):
    """Verifies that LENIENT failure policy returns None/empty list on SQL errors without crashing."""
    mock_db_manager.settings = test_settings
    cursor = mock_db_manager._mock_cursor
    cursor.execute.side_effect = Exception("PostgreSQL connection terminated")

    repo = ExhibitorReaderRepository(db_manager=mock_db_manager, settings=test_settings)
    assert repo.get_exhibitor_by_id("some-uuid") is None
    assert repo.get_exhibitors_by_scrape_job_id("job-1") == []
    assert repo.get_exhibitors_by_ids(["uuid-1"]) == []

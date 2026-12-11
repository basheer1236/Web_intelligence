"""
tests/test_cli.py
Milestone 4.4.4.8B: Hermetic unit tests for Agent 2 CLI (app/main.py).
Validates argument parsing, command dispatching, error sanitization,
exit-code mapping, resource lifecycle teardown, and health-check diagnostics.
Uses 100% mocked fixtures with zero live database or network calls.
"""

import io
import json
from unittest.mock import MagicMock, patch
import pytest

from app.agent import BatchEnrichmentSummary, WebsiteIntelligenceAgent
from app.core.exceptions import (
    ExhibitorNotFoundError,
    InvalidTargetError,
    PersistenceIntegrityError,
    WebsiteIntelError,
)
from app.db.connection import DatabaseManager
from app.main import (
    EXIT_INVALID_ARGUMENTS,
    EXIT_RECORD_NOT_FOUND,
    EXIT_RUNTIME_FAILURE,
    EXIT_SUCCESS,
    build_parser,
    main,
    sanitize_output,
    validate_uuid,
)

VALID_UUID = "00000000-0000-4000-a000-000000000001"
VALID_UUID_2 = "00000000-0000-4000-a000-000000000002"
INVALID_UUID = "not-a-valid-uuid"


# ============================================================================
# 1. Argument Parsing & Validation Tests
# ============================================================================

def test_validate_uuid_success():
    """Verifies that a valid UUID is returned cleanly."""
    assert validate_uuid(VALID_UUID) == VALID_UUID


def test_validate_uuid_invalid():
    """Verifies that invalid UUID strings raise ValueError."""
    with pytest.raises(ValueError, match="must be a valid UUID format"):
        validate_uuid(INVALID_UUID)

    with pytest.raises(ValueError, match="must be a valid non-empty UUID string"):
        validate_uuid("")

    with pytest.raises(ValueError, match="must be a valid non-empty UUID string"):
        validate_uuid(None)


def test_no_subcommand_returns_exit_invalid_arguments(capsys):
    """Verifies running CLI with no subcommands prints help and exits with code 2."""
    code = main([])
    assert code == EXIT_INVALID_ARGUMENTS
    captured = capsys.readouterr()
    assert "usage:" in captured.err.lower() or "website-intel" in captured.err.lower()


def test_enrich_single_missing_required_argument(capsys):
    """Verifies enrich-single without --exhibitor-id fails argument parsing."""
    with pytest.raises(SystemExit) as exc_info:
        main(["enrich-single"])
    assert exc_info.value.code == 2


def test_enrich_single_invalid_uuid(capsys):
    """Verifies enrich-single with invalid UUID string returns EXIT_INVALID_ARGUMENTS."""
    code = main(["enrich-single", "--exhibitor-id", INVALID_UUID])
    assert code == EXIT_INVALID_ARGUMENTS
    captured = capsys.readouterr()
    assert "Invalid Exhibitor ID" in captured.err


def test_enrich_batch_empty_input(capsys):
    """Verifies enrich-batch without IDs exits with code 2."""
    with pytest.raises(SystemExit) as exc_info:
        main(["enrich-batch", "--exhibitor-ids"])
    assert exc_info.value.code == 2


def test_enrich_batch_invalid_uuid_item(capsys):
    """Verifies enrich-batch with one invalid UUID returns EXIT_INVALID_ARGUMENTS."""
    code = main(["enrich-batch", "--exhibitor-ids", VALID_UUID, "bad-id"])
    assert code == EXIT_INVALID_ARGUMENTS
    captured = capsys.readouterr()
    assert "Invalid Exhibitor ID at position 1" in captured.err


def test_enrich_scrape_job_invalid_uuid(capsys):
    """Verifies enrich-scrape-job with invalid UUID returns EXIT_INVALID_ARGUMENTS."""
    code = main(["enrich-scrape-job", "--scrape-job-id", INVALID_UUID])
    assert code == EXIT_INVALID_ARGUMENTS
    captured = capsys.readouterr()
    assert "Invalid Scrape Job ID" in captured.err


def test_get_profile_invalid_uuid(capsys):
    """Verifies get-profile with invalid UUID returns EXIT_INVALID_ARGUMENTS."""
    code = main(["get-profile", "--exhibitor-id", INVALID_UUID])
    assert code == EXIT_INVALID_ARGUMENTS
    captured = capsys.readouterr()
    assert "Invalid Exhibitor ID" in captured.err


# ============================================================================
# 2. Command Dispatch & Orchestrator Invocation Tests
# ============================================================================

def test_enrich_single_dispatch_success(capsys):
    """Verifies enrich-single calls agent.enrich_exhibitor() and formats output."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_exhibitor.return_value = {
        "exhibitor_id": VALID_UUID,
        "company_name": "Test Robotics",
        "status": "COMPLETED",
        "website_url": "https://test.com",
        "canonical_origin": "https://test.com",
        "job_id": "job-123",
        "profile_id": "prof-456",
        "pages_crawled": 3,
        "completeness_score": 0.85,
        "confidence_score": 0.9,
    }

    code = main(["enrich-single", "--exhibitor-id", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_SUCCESS
    mock_agent.enrich_exhibitor.assert_called_once_with(VALID_UUID)
    mock_agent.close.assert_called_once()
    captured = capsys.readouterr()
    assert "COMPLETED" in captured.out
    assert "Test Robotics" in captured.out
    assert "prof-456" in captured.out


def test_enrich_single_dispatch_json_flag(capsys):
    """Verifies enrich-single with --json outputs valid parseable JSON."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_exhibitor.return_value = {
        "exhibitor_id": VALID_UUID,
        "company_name": "JSON Corp",
        "status": "COMPLETED",
    }

    code = main(["enrich-single", "--exhibitor-id", VALID_UUID, "--json"], agent_factory=lambda: mock_agent)

    assert code == EXIT_SUCCESS
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["status"] == "COMPLETED"
    assert data["company_name"] == "JSON Corp"


def test_enrich_batch_dispatch_success(capsys):
    """Verifies enrich-batch calls agent.enrich_batch() and reports summary."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_batch.return_value = BatchEnrichmentSummary(
        total_requested=2,
        total_processed=2,
        successful=2,
        failed=0,
        skipped_no_website=0,
        skipped_missing=0,
        skipped_duplicates=0,
        results=[
            {"exhibitor_id": VALID_UUID, "status": "COMPLETED", "company_name": "Co 1"},
            {"exhibitor_id": VALID_UUID_2, "status": "COMPLETED", "company_name": "Co 2"},
        ],
        duration_seconds=1.23,
    )

    code = main(
        ["enrich-batch", "--exhibitor-ids", VALID_UUID, VALID_UUID_2, "--max-workers", "4"],
        agent_factory=lambda max_workers=3: mock_agent,
    )

    assert code == EXIT_SUCCESS
    mock_agent.enrich_batch.assert_called_once_with([VALID_UUID, VALID_UUID_2])
    mock_agent.close.assert_called_once()
    captured = capsys.readouterr()
    assert "Total Requested:    2" in captured.out
    assert "Successful:         2" in captured.out


def test_enrich_scrape_job_dispatch_success(capsys):
    """Verifies enrich-scrape-job calls agent.enrich_scrape_job()."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_scrape_job.return_value = BatchEnrichmentSummary(
        total_requested=10,
        total_processed=10,
        successful=9,
        failed=0,
        skipped_no_website=1,
        duration_seconds=5.43,
    )

    code = main(
        ["enrich-scrape-job", "--scrape-job-id", VALID_UUID, "--require-website", "--limit", "10"],
        agent_factory=lambda: mock_agent,
    )

    assert code == EXIT_SUCCESS
    mock_agent.enrich_scrape_job.assert_called_once_with(
        scrape_job_id=VALID_UUID,
        require_website=True,
        limit=10,
    )
    mock_agent.close.assert_called_once()


def test_get_profile_dispatch_success(capsys):
    """Verifies get-profile calls agent.get_profile() and renders record."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.get_profile.return_value = {
        "id": "prof-999",
        "exhibitor_id": VALID_UUID,
        "company_name": "Profile Co",
        "version_number": 1,
        "is_latest": True,
        "completeness_score": 0.85,
        "confidence_score": 0.92,
        "technologies": [{"technology_name": "Cloudflare", "category": "CDN", "confidence_score": 0.95}],
        "products": [{"name": "Sensor A"}],
        "contacts": [{"contact_type": "email", "contact_value": "info@test.com"}],
        "locations": [{"city": "Boston", "country": "USA"}],
    }

    code = main(["get-profile", "--exhibitor-id", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_SUCCESS
    mock_agent.get_profile.assert_called_once_with(VALID_UUID)
    mock_agent.close.assert_called_once()
    captured = capsys.readouterr()
    assert "Profile ID:         prof-999" in captured.out
    assert "Cloudflare" in captured.out
    assert "Sensor A" in captured.out


# ============================================================================
# 3. Error Handling & Exit Codes Tests
# ============================================================================

def test_enrich_single_exhibitor_not_found_returns_exit_code_3(capsys):
    """Verifies non-existent exhibitor returns EXIT_RECORD_NOT_FOUND (code 3)."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_exhibitor.side_effect = ExhibitorNotFoundError("Exhibitor not found.")

    code = main(["enrich-single", "--exhibitor-id", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_RECORD_NOT_FOUND
    captured = capsys.readouterr()
    assert "Not Found" in captured.err


def test_enrich_single_failed_status_returns_exit_code_1(capsys):
    """Verifies failed enrichment returns EXIT_RUNTIME_FAILURE (code 1)."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_exhibitor.return_value = {
        "exhibitor_id": VALID_UUID,
        "status": "FAILED",
        "error": "Domain blocked by SSRF guardrail",
    }

    code = main(["enrich-single", "--exhibitor-id", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_RUNTIME_FAILURE
    captured = capsys.readouterr()
    assert "FAILED" in captured.out


def test_enrich_single_unhandled_exception_returns_exit_code_1(capsys):
    """Verifies unexpected runtime exceptions return EXIT_RUNTIME_FAILURE (code 1)."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_exhibitor.side_effect = RuntimeError("Fatal socket crash")

    code = main(["enrich-single", "--exhibitor-id", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_RUNTIME_FAILURE
    captured = capsys.readouterr()
    assert "Fatal socket crash" in captured.err


def test_enrich_batch_partial_failures_returns_exit_code_1(capsys):
    """Verifies batch run with failures returns EXIT_RUNTIME_FAILURE (code 1)."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_batch.return_value = BatchEnrichmentSummary(
        total_requested=2,
        total_processed=2,
        successful=1,
        failed=1,
        results=[
            {"exhibitor_id": VALID_UUID, "status": "COMPLETED"},
            {"exhibitor_id": VALID_UUID_2, "status": "FAILED", "error": "Timeout"},
        ],
    )

    code = main(["enrich-batch", "--exhibitor-ids", VALID_UUID, VALID_UUID_2], agent_factory=lambda: mock_agent)

    assert code == EXIT_RUNTIME_FAILURE


def test_enrich_batch_all_missing_returns_exit_code_3(capsys):
    """Verifies batch where 100% of targets are missing returns EXIT_RECORD_NOT_FOUND (code 3)."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_batch.return_value = BatchEnrichmentSummary(
        total_requested=2,
        total_processed=2,
        successful=0,
        failed=0,
        skipped_missing=2,
    )

    code = main(["enrich-batch", "--exhibitor-ids", VALID_UUID, VALID_UUID_2], agent_factory=lambda: mock_agent)

    assert code == EXIT_RECORD_NOT_FOUND


def test_enrich_scrape_job_empty_returns_exit_code_3(capsys):
    """Verifies empty scrape job returns EXIT_RECORD_NOT_FOUND (code 3)."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_scrape_job.return_value = BatchEnrichmentSummary(
        total_requested=0,
        errors=["No exhibitors found for scrape job '00000000-0000-4000-a000-000000000001'."],
    )

    code = main(["enrich-scrape-job", "--scrape-job-id", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_RECORD_NOT_FOUND
    captured = capsys.readouterr()
    assert "Notice: No exhibitors found" in captured.err


def test_get_profile_none_returns_exit_code_3(capsys):
    """Verifies get-profile returning None returns EXIT_RECORD_NOT_FOUND (code 3)."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.get_profile.return_value = None

    code = main(["get-profile", "--exhibitor-id", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_RECORD_NOT_FOUND
    captured = capsys.readouterr()
    assert "Not Found: No company intelligence profile exists" in captured.err


# ============================================================================
# 4. Resource Lifecycle Teardown Tests
# ============================================================================

def test_resource_closed_on_unhandled_exception():
    """Verifies agent.close() is called even when enrich_exhibitor() raises an exception."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_exhibitor.side_effect = Exception("Catastrophic error")

    code = main(["enrich-single", "--exhibitor-id", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_RUNTIME_FAILURE
    mock_agent.close.assert_called_once()


def test_resource_closed_on_batch_exception():
    """Verifies agent.close() is called when enrich_batch() raises an unhandled exception."""
    mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
    mock_agent.enrich_batch.side_effect = Exception("DB pool crash")

    code = main(["enrich-batch", "--exhibitor-ids", VALID_UUID], agent_factory=lambda: mock_agent)

    assert code == EXIT_RUNTIME_FAILURE
    mock_agent.close.assert_called_once()


# ============================================================================
# 5. Sanitization Tests
# ============================================================================

def test_sanitize_output_masks_credentials():
    """Verifies password patterns are stripped from output strings."""
    raw = "Failed: host=db.internal user=app password=super_secret_pwd sslmode=require"
    sanitized = sanitize_output(raw)
    assert "super_secret_pwd" not in sanitized
    assert "password=***" in sanitized

    uri = "postgresql://user:secret123@db.neon.tech:5432/neondb"
    sanitized_uri = sanitize_output(uri)
    assert "secret123" not in sanitized_uri
    assert "***" in sanitized_uri


# ============================================================================
# 6. Health Check Tests (Hermetic with Mocks)
# ============================================================================

def test_health_check_healthy(capsys):
    """Verifies health-check reports HEALTHY with code 0 when all checks pass."""
    mock_db = MagicMock(spec=DatabaseManager)
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    
    # Cursor mock returns
    mock_cursor.fetchone.side_effect = [
        {"current_user": "website_intel_app", "current_database": "neondb", "version": "PG18"},
        {"c": 12},  # website_intel tables
        {"c": 4},   # exhibitor_scraper tables
    ]
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_conn.pgconn.ssl_in_use = True
    mock_db.connection.return_value.__enter__.return_value = mock_conn

    code = main(["health-check"], db_manager=mock_db)

    assert code == EXIT_SUCCESS
    captured = capsys.readouterr()
    assert "Overall Status:     HEALTHY" in captured.out
    assert "website_intel (12 tables)" in captured.out


def test_health_check_unhealthy_returns_exit_code_1(capsys):
    """Verifies health-check reports UNHEALTHY with code 1 when connection fails."""
    mock_db = MagicMock(spec=DatabaseManager)
    mock_db.connection.side_effect = Exception("Failed to connect password=secret to host:5432")

    code = main(["health-check"], db_manager=mock_db)

    assert code == EXIT_RUNTIME_FAILURE
    captured = capsys.readouterr()
    assert "Overall Status:     UNHEALTHY" in captured.out
    assert "secret" not in captured.out  # Must be sanitized!
    assert "password=***" in captured.out


def test_dashboard_subcommand_invokes_uvicorn():
    """Verifies that the dashboard subcommand starts uvicorn with correct parameters."""
    with patch("uvicorn.run") as mock_uvicorn_run:
        code = main(["dashboard", "--host", "127.0.0.1", "--port", "9090"])
        assert code == EXIT_SUCCESS
        mock_uvicorn_run.assert_called_once()
        args, kwargs = mock_uvicorn_run.call_args
        assert kwargs["host"] == "127.0.0.1"
        assert kwargs["port"] == 9090


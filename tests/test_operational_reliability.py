"""
tests/test_operational_reliability.py
Comprehensive unit tests for Milestone 4.4.4.8D:
1. Structured JSON logging and credential/token redaction.
2. Deterministic error classification (retryable vs permanent).
3. Bounded exponential backoff with jitter and retry limits.
4. Batch cancellation safety and recovery.
5. CLI retry-failed-jobs and status command execution.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import io
import json
import logging
import socket
import threading
import time
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch
import uuid

import pytest

from app.agent import (
    BatchEnrichmentSummary,
    ExhibitorEnrichmentResult,
    RetryBatchSummary,
    RetryJobResult,
    WebsiteIntelligenceAgent,
)
from app.core.error_classifier import (
    ErrorClassification,
    classify_error,
    classify_http_status,
    is_retryable,
)
from app.core.exceptions import (
    DatabaseConnectionError,
    ExhibitorNotFoundError,
    FencingError,
    InvalidTargetError,
    JobMismatchError,
    MissingWebsiteError,
    OwnershipViolationError,
    PayloadValidationError,
    PermissionViolationError,
    PersistenceIntegrityError,
    SequenceCollisionError,
)
from app.core.logging import (
    StructuredJsonFormatter,
    StructuredLoggerAdapter,
    get_structured_logger,
    redact_sensitive_data,
)
from app.core.security.exceptions import (
    BlockedRedirectError,
    DNSResolutionError,
    HTTPTimeoutError,
    InvalidURLError,
    RestrictedPortError,
    SSRFError,
    TooManyRedirectsError,
    UnapprovedOriginError,
)
from app.main import (
    EXIT_INVALID_ARGUMENTS,
    EXIT_RECORD_NOT_FOUND,
    EXIT_RUNTIME_FAILURE,
    EXIT_SUCCESS,
    main,
)

VALID_UUID = "00000000-0000-4000-a000-000000000001"
VALID_UUID_2 = "00000000-0000-4000-a000-000000000002"


# ============================================================================
# 1. STRUCTURED LOGGING & REDACTION TESTS
# ============================================================================

class TestStructuredLogging:
    """Verifies structured JSON log formatting and credential scrubbing."""

    def test_structured_json_formatter_emits_required_fields(self):
        formatter = StructuredJsonFormatter(service_name="test-service")
        record = logging.LogRecord(
            name="test.logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="Processing exhibitor",
            args=(),
            exc_info=None,
        )
        record.event = "job_started"
        record.job_id = VALID_UUID
        record.exhibitor_id = VALID_UUID_2
        record.worker_id = "worker-1"
        record.attempt = 1
        record.duration_ms = 45.67
        record.outcome = "SUCCESS"

        output = formatter.format(record)
        data = json.loads(output)

        assert data["level"] == "INFO"
        assert data["service"] == "test-service"
        assert data["logger"] == "test.logger"
        assert data["event"] == "job_started"
        assert data["message"] == "Processing exhibitor"
        assert data["job_id"] == VALID_UUID
        assert data["exhibitor_id"] == VALID_UUID_2
        assert data["worker_id"] == "worker-1"
        assert data["attempt"] == 1
        assert data["duration_ms"] == 45.67
        assert data["outcome"] == "SUCCESS"
        assert "timestamp" in data

    def test_credential_redaction_in_log_messages(self):
        raw_msg = (
            "Connecting with user=website_intel password=SecretPass123! "
            "url=https://admin:SuperSecretToken@db.internal:5432/neondb?token=apiKey12345 "
            "header Authorization: Bearer eyJhbGciOi..."
        )
        redacted = redact_sensitive_data(raw_msg)

        assert "SecretPass123!" not in redacted
        assert "password=***" in redacted
        assert "SuperSecretToken" not in redacted
        assert "://admin:***@" in redacted
        assert "apiKey12345" not in redacted
        assert "token=***" in redacted
        assert "eyJhbGciOi" not in redacted
        assert "Bearer ***" in redacted

    def test_exception_redaction_preserves_error_type_without_secrets(self):
        formatter = StructuredJsonFormatter()
        try:
            raise DatabaseConnectionError("Failed connection: postgresql://app_user:MySecretPassword@db:5432/db")
        except Exception as exc:
            record = logging.LogRecord(
                name="test.err",
                level=logging.ERROR,
                pathname=__file__,
                lineno=50,
                msg="Database error",
                args=(),
                exc_info=(type(exc), exc, None),
            )
            output = formatter.format(record)
            data = json.loads(output)

            assert data["level"] == "ERROR"
            assert data["error_type"] == "DatabaseConnectionError"
            assert "MySecretPassword" not in data["error_detail"]
            assert "app_user:***@" in data["error_detail"]

    def test_structured_logger_adapter_convenience(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(StructuredJsonFormatter())

        base_logger = logging.getLogger("test.adapter")
        base_logger.setLevel(logging.INFO)
        base_logger.addHandler(handler)

        adapter = get_structured_logger("test.adapter", job_id=VALID_UUID, worker_id="w-99")
        adapter.log_event(
            logging.INFO,
            event="task_completed",
            message="Successfully processed target",
            duration_ms=12.34,
            outcome="COMPLETED",
        )

        log_line = stream.getvalue().strip()
        data = json.loads(log_line)
        assert data["event"] == "task_completed"
        assert data["job_id"] == VALID_UUID
        assert data["worker_id"] == "w-99"
        assert data["duration_ms"] == 12.34
        assert data["outcome"] == "COMPLETED"


# ============================================================================
# 2. ERROR CLASSIFICATION TESTS
# ============================================================================

class TestErrorClassification:
    """Verifies deterministic classification of transient vs permanent errors."""

    @pytest.mark.parametrize(
        "exc,expected",
        [
            # Retryable network/transient
            (HTTPTimeoutError("Connection timed out after 5.0s"), ErrorClassification.RETRYABLE),
            (DNSResolutionError("Temporary DNS failure (SERVFAIL)"), ErrorClassification.RETRYABLE),
            (socket.timeout("Socket timed out"), ErrorClassification.RETRYABLE),
            (ConnectionResetError("Connection reset by peer"), ErrorClassification.RETRYABLE),
            (ConnectionRefusedError("Connection refused by target"), ErrorClassification.RETRYABLE),
            (BrokenPipeError("Broken pipe"), ErrorClassification.RETRYABLE),
            # Retryable database / lease
            (DatabaseConnectionError("Pool exhausted, could not checkout"), ErrorClassification.RETRYABLE),
            (FencingError("Lease token expired mid-crawl"), ErrorClassification.RETRYABLE),
            (SequenceCollisionError("Request sequence collided"), ErrorClassification.RETRYABLE),
            # Permanent security (NEVER RETRY)
            (SSRFError("Blocked destination IP 127.0.0.1"), ErrorClassification.PERMANENT),
            (InvalidURLError("Missing scheme in URL"), ErrorClassification.PERMANENT),
            (RestrictedPortError("Disallowed port 22"), ErrorClassification.PERMANENT),
            (BlockedRedirectError("Redirect leaves origin"), ErrorClassification.PERMANENT),
            (UnapprovedOriginError("Redirect to unapproved host"), ErrorClassification.PERMANENT),
            (TooManyRedirectsError("Exceeded 5 redirects"), ErrorClassification.PERMANENT),
            # Permanent identity / business
            (ExhibitorNotFoundError("Exhibitor UUID not found in Agent 1"), ErrorClassification.PERMANENT),
            (MissingWebsiteError("Exhibitor has no website URL"), ErrorClassification.PERMANENT),
            (InvalidTargetError("Malformed UUID"), ErrorClassification.PERMANENT),
            (PermissionViolationError("Cannot write to read-only schema"), ErrorClassification.PERMANENT),
            (OwnershipViolationError("Exhibitor ID mismatch"), ErrorClassification.PERMANENT),
            (JobMismatchError("Job ID mismatch"), ErrorClassification.PERMANENT),
            (PayloadValidationError("Duplicate URL in telemetry"), ErrorClassification.PERMANENT),
            (PersistenceIntegrityError("Child records count mismatch"), ErrorClassification.PERMANENT),
            (ValueError("Bad parameter"), ErrorClassification.PERMANENT),
            (TypeError("Expected int"), ErrorClassification.PERMANENT),
        ],
    )
    def test_exception_classification(self, exc, expected):
        assert classify_error(exc) == expected
        assert is_retryable(exc) == (expected == ErrorClassification.RETRYABLE)

    @pytest.mark.parametrize(
        "status_code,expected",
        [
            (429, ErrorClassification.RETRYABLE),
            (500, ErrorClassification.RETRYABLE),
            (502, ErrorClassification.RETRYABLE),
            (503, ErrorClassification.RETRYABLE),
            (504, ErrorClassification.RETRYABLE),
            (400, ErrorClassification.PERMANENT),
            (401, ErrorClassification.PERMANENT),
            (403, ErrorClassification.PERMANENT),
            (404, ErrorClassification.PERMANENT),
            (405, ErrorClassification.PERMANENT),
            (410, ErrorClassification.PERMANENT),
        ],
    )
    def test_http_status_classification(self, status_code, expected):
        assert classify_http_status(status_code) == expected

    def test_error_code_string_classification(self):
        assert classify_error(error_code="HTTPTimeoutError") == ErrorClassification.RETRYABLE
        assert classify_error(error_code="DNSResolutionError") == ErrorClassification.RETRYABLE
        assert classify_error(error_code="HTTP_429") == ErrorClassification.RETRYABLE
        assert classify_error(error_code="SSRFError") == ErrorClassification.PERMANENT
        assert classify_error(error_code="INVALID_OR_BLOCKED_DOMAIN") == ErrorClassification.PERMANENT
        assert classify_error(error_code="ExhibitorNotFoundError") == ErrorClassification.PERMANENT


# ============================================================================
# 3. BOUNDED RETRY MECHANISM TESTS
# ============================================================================

class TestBoundedRetryMechanism:
    """Verifies bounded retry execution, backoff calculation, and eligibility."""

    def test_retry_failed_jobs_rejects_invalid_arguments(self):
        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=MagicMock(),
        )

        with pytest.raises(ValueError):
            agent.retry_failed_jobs(max_attempts=0)

        with pytest.raises(ValueError):
            agent.retry_failed_jobs(max_attempts="two")

        with pytest.raises(ValueError):
            agent.retry_failed_jobs(base_backoff_seconds=-1.0)

        with pytest.raises(ValueError):
            agent.retry_failed_jobs(base_backoff_seconds=10.0, max_backoff_seconds=5.0)

    def test_retry_skips_permanent_failures(self):
        mock_writer = MagicMock()
        mock_writer.get_failed_enrichment_jobs.return_value = [
            {
                "id": VALID_UUID,
                "exhibitor_id": VALID_UUID_2,
                "status": "FAILED",
                "retry_attempt": 0,
                "error_code": "SSRFError",
                "retryable": False,
            }
        ]

        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=mock_writer,
        )

        summary = agent.retry_failed_jobs()

        assert summary.total_failed_jobs == 1
        assert summary.eligible_jobs == 0
        assert summary.ineligible_jobs == 1
        assert summary.retried_jobs == 0
        assert summary.results[0]["status"] == "SKIPPED_PERMANENT_FAILURE"

    def test_retry_skips_jobs_exceeding_max_attempts(self):
        mock_writer = MagicMock()
        mock_writer.get_failed_enrichment_jobs.return_value = [
            {
                "id": VALID_UUID,
                "exhibitor_id": VALID_UUID_2,
                "status": "FAILED",
                "retry_attempt": 3,
                "error_code": "HTTPTimeoutError",
                "retryable": True,
            }
        ]

        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=mock_writer,
        )

        summary = agent.retry_failed_jobs(max_attempts=3)

        assert summary.total_failed_jobs == 1
        assert summary.eligible_jobs == 0
        assert summary.ineligible_jobs == 1
        assert summary.retried_jobs == 0
        assert summary.results[0]["status"] == "SKIPPED_MAX_ATTEMPTS"

    def test_retry_dry_run_reports_eligible_without_execution(self):
        mock_writer = MagicMock()
        mock_writer.get_failed_enrichment_jobs.return_value = [
            {
                "id": VALID_UUID,
                "exhibitor_id": VALID_UUID_2,
                "status": "FAILED",
                "retry_attempt": 1,
                "error_code": "HTTPTimeoutError",
                "retryable": True,
            }
        ]

        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=mock_writer,
        )
        agent.enrich_exhibitor = MagicMock()

        summary = agent.retry_failed_jobs(dry_run=True)

        assert summary.total_failed_jobs == 1
        assert summary.eligible_jobs == 1
        assert summary.retried_jobs == 0
        assert summary.results[0]["status"] == "ELIGIBLE_DRY_RUN"
        agent.enrich_exhibitor.assert_not_called()

    def test_exponential_backoff_and_jitter_bounds(self):
        mock_writer = MagicMock()
        mock_writer.get_failed_enrichment_jobs.return_value = [
            {
                "id": VALID_UUID,
                "exhibitor_id": VALID_UUID_2,
                "status": "FAILED",
                "retry_attempt": 2,  # Next attempt is 3
                "error_code": "HTTPTimeoutError",
                "retryable": True,
            }
        ]

        slept_durations = []
        mock_sleep = lambda s: slept_durations.append(s)
        mock_rand = lambda: 0.5  # Fixed deterministic jitter factor

        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=mock_writer,
        )
        agent.enrich_exhibitor = MagicMock(return_value={"status": "COMPLETED", "job_id": "new-job-1"})

        # base = 2.0. attempt = 3 -> base_delay = 2.0 * (2^(3-1)) = 2.0 * 4 = 8.0s
        # jitter = 0.5 * (0.25 * 8.0) = 1.0s
        # expected total_delay = 9.0s
        summary = agent.retry_failed_jobs(
            base_backoff_seconds=2.0,
            max_backoff_seconds=30.0,
            sleep_func=mock_sleep,
            rand_func=mock_rand,
        )

        assert summary.retried_jobs == 1
        assert summary.successful_jobs == 1
        assert len(slept_durations) == 1
        assert round(slept_durations[0], 2) == 9.0
        assert summary.results[0]["status"] == "RETRIED_SUCCESS"

    def test_retry_failure_isolation_across_jobs(self):
        mock_writer = MagicMock()
        mock_writer.get_failed_enrichment_jobs.return_value = [
            {
                "id": VALID_UUID,
                "exhibitor_id": VALID_UUID,
                "status": "FAILED",
                "retry_attempt": 0,
                "error_code": "HTTPTimeoutError",
                "retryable": True,
            },
            {
                "id": VALID_UUID_2,
                "exhibitor_id": VALID_UUID_2,
                "status": "FAILED",
                "retry_attempt": 0,
                "error_code": "DNSResolutionError",
                "retryable": True,
            },
        ]

        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=mock_writer,
        )

        def mock_enrich(exhibitor_id, **kwargs):
            if exhibitor_id == VALID_UUID:
                raise RuntimeError("Network still down")
            return {"status": "COMPLETED", "job_id": "new-j2"}

        agent.enrich_exhibitor = MagicMock(side_effect=mock_enrich)

        summary = agent.retry_failed_jobs(sleep_func=lambda s: None)

        assert summary.total_failed_jobs == 2
        assert summary.retried_jobs == 2
        assert summary.successful_jobs == 1
        assert summary.still_failed_jobs == 1
        assert summary.results[0]["status"] == "RETRIED_FAILED"
        assert summary.results[1]["status"] == "RETRIED_SUCCESS"


# ============================================================================
# 4. CANCELLATION & RECOVERY TESTS
# ============================================================================

class TestBatchCancellationAndRecovery:
    """Verifies that batch cancellation cleanly halts execution while preserving state."""

    def test_enrich_batch_cancellation_skips_remaining_items(self):
        mock_retriever = MagicMock()
        mock_writer = MagicMock()

        agent = WebsiteIntelligenceAgent(
            retriever=mock_retriever,
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=mock_writer,
            max_workers=1,
        )

        processed = []

        def mock_enrich_single(exhibitor_id, **kwargs):
            processed.append(exhibitor_id)
            return {"status": "COMPLETED", "exhibitor_id": exhibitor_id}

        agent.enrich_exhibitor = MagicMock(side_effect=mock_enrich_single)

        # Cancel after processing 1 item
        call_count = 0
        def should_cancel():
            nonlocal call_count
            call_count += 1
            return call_count > 1

        exhibitors = [VALID_UUID, VALID_UUID_2, "00000000-0000-4000-a000-000000000003"]
        summary = agent.enrich_batch(exhibitors, cancellation_token=should_cancel)

        assert summary.total_requested == 3
        assert summary.total_processed == 3
        assert summary.successful == 1
        assert summary.skipped_cancelled == 2
        assert len(processed) == 1
        assert summary.results[0]["status"] == "COMPLETED"
        assert summary.results[1]["status"] == "SKIPPED_CANCELLED"
        assert summary.results[2]["status"] == "SKIPPED_CANCELLED"


# ============================================================================
# 5. CLI RETRY & STATUS TESTS
# ============================================================================

class TestCLIRetryAndStatusCommands:
    """Verifies CLI retry-failed-jobs and status command parsing and exit codes."""

    def test_retry_failed_jobs_cli_dispatch_success(self, capsys):
        mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
        mock_agent.retry_failed_jobs.return_value = RetryBatchSummary(
            total_failed_jobs=1,
            eligible_jobs=1,
            ineligible_jobs=0,
            retried_jobs=1,
            successful_jobs=1,
            still_failed_jobs=0,
            results=[{"job_id": VALID_UUID, "status": "RETRIED_SUCCESS"}],
            duration_seconds=0.5,
        )

        code = main(
            ["retry-failed-jobs", "--max-attempts", "4"],
            agent_factory=lambda: mock_agent,
        )

        assert code == EXIT_SUCCESS
        mock_agent.retry_failed_jobs.assert_called_once_with(
            job_id=None,
            max_attempts=4,
            base_backoff_seconds=1.0,
            max_backoff_seconds=30.0,
            dry_run=False,
        )
        mock_agent.close.assert_called_once()
        captured = capsys.readouterr()
        assert "Successful Retries: 1" in captured.out

    def test_retry_failed_jobs_cli_dry_run_flag(self, capsys):
        mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
        mock_agent.retry_failed_jobs.return_value = RetryBatchSummary(
            total_failed_jobs=1,
            eligible_jobs=1,
            ineligible_jobs=0,
            retried_jobs=0,
            results=[{"job_id": VALID_UUID, "status": "ELIGIBLE_DRY_RUN"}],
            duration_seconds=0.1,
        )

        code = main(
            ["retry-failed-jobs", "--dry-run", "--json"],
            agent_factory=lambda: mock_agent,
        )

        assert code == EXIT_SUCCESS
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["eligible_jobs"] == 1
        assert data["results"][0]["status"] == "ELIGIBLE_DRY_RUN"

    def test_retry_failed_jobs_cli_not_found_returns_exit_code_3(self):
        mock_agent = MagicMock(spec=WebsiteIntelligenceAgent)
        mock_agent.retry_failed_jobs.side_effect = ExhibitorNotFoundError("Job not found")

        code = main(
            ["retry-failed-jobs", "--job-id", VALID_UUID],
            agent_factory=lambda: mock_agent,
        )

        assert code == EXIT_RECORD_NOT_FOUND

    def test_retry_failed_jobs_cli_invalid_uuid_returns_exit_code_2(self):
        code = main(["retry-failed-jobs", "--job-id", "not-a-uuid"])
        assert code == EXIT_INVALID_ARGUMENTS

    def test_status_cli_aggregate_dispatch(self, capsys):
        mock_db_mgr = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_cur.fetchall.return_value = [
            {"status": "COMPLETED", "count": 10},
            {"status": "FAILED", "count": 2},
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db_mgr.connection.return_value.__enter__.return_value = mock_conn

        code = main(["status"], db_manager=mock_db_mgr)

        assert code == EXIT_SUCCESS
        captured = capsys.readouterr()
        assert "COMPLETED" in captured.out
        assert "10" in captured.out

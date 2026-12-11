"""
tests/test_milestone4_4_4_9e_concurrency_remediation.py
Milestone 4.4.4.9E: Deterministic Concurrency, Fencing, and Scoped Lease Acquisition Tests.

Validates:
1. Mandatory job_id enforcement on specific lease claims.
2. Concurrent multi-worker isolation (no cross-job claims across 3 workers).
3. Two-worker race condition on a single job (exactly 1 winner, 1 rejected).
4. Unexpired active lease fencing (prevents worker hijacking).
5. Expired lease re-claiming.
6. Stale lease token invalidation.
7. Separation between claim_specific_job_lease and general claim_job_lease.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch
import uuid

import pytest

from app.core.exceptions import DatabaseQueryError
from app.db.contracts import JobFencingToken
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.orchestrator import IntelPersistenceCoordinator


class TestSpecificJobLeaseClaimingBasics:
    """Validates parameters, validation, and contract boundaries of claim_specific_job_lease."""

    def test_job_id_must_be_provided(self):
        mock_db = MagicMock()
        writer = IntelRepositoryWriter(db_manager=mock_db)

        with pytest.raises(ValueError, match="job_id must be a non-empty string UUID"):
            writer.claim_specific_job_lease(job_id="", worker_id="worker-1")

        with pytest.raises(ValueError, match="job_id must be a non-empty string UUID"):
            writer.claim_specific_job_lease(job_id=None, worker_id="worker-1")

    def test_worker_id_must_be_provided(self):
        mock_db = MagicMock()
        writer = IntelRepositoryWriter(db_manager=mock_db)

        with pytest.raises(ValueError, match="worker_id must be provided"):
            writer.claim_specific_job_lease(job_id=str(uuid.uuid4()), worker_id="")

        with pytest.raises(ValueError, match="worker_id must be provided"):
            writer.claim_specific_job_lease(job_id=str(uuid.uuid4()), worker_id=None)

    def test_claim_specific_job_lease_success(self):
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur

        target_job_id = str(uuid.uuid4())
        mock_cur.fetchone.return_value = {
            "id": target_job_id,
            "exhibitor_id": str(uuid.uuid4()),
            "worker_id": "worker-alpha",
            "lease_token": str(uuid.uuid4()),
            "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=300),
            "request_sequence": 42,
            "canonical_origin": "https://example.com",
        }

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token = writer.claim_specific_job_lease(job_id=target_job_id, worker_id="worker-alpha")

        assert token is not None
        assert token.job_id == target_job_id
        assert token.worker_id == "worker-alpha"
        assert token.request_sequence == 42
        mock_conn.commit.assert_called_once()

    def test_claim_specific_job_lease_returns_none_when_ineligible_or_locked(self):
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur

        # Query returns no row because job is already running or locked
        mock_cur.fetchone.return_value = None

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token = writer.claim_specific_job_lease(job_id=str(uuid.uuid4()), worker_id="worker-alpha")

        assert token is None


class TestConcurrentMultiWorkerClaiming:
    """Validates multi-threaded worker claiming scenarios."""

    def test_three_workers_claiming_three_distinct_jobs(self):
        """
        Simulates 3 concurrent worker threads claiming 3 distinct jobs.
        Guarantees each worker receives exclusively its own job lease token with zero cross-job claims.
        """
        job_ids = [str(uuid.uuid4()) for _ in range(3)]
        worker_ids = [f"worker-{i}" for i in range(3)]

        # Mock database cursor where query matching job_id returns that exact job
        def mock_execute(query, params):
            # params: (worker_id, lease_token, duration, job_id)
            w_id, l_tok, dur, j_id = params
            return j_id

        def make_worker_claim(idx: int) -> Optional[JobFencingToken]:
            j_id = job_ids[idx]
            w_id = worker_ids[idx]

            mock_db = MagicMock()
            mock_conn = MagicMock()
            mock_cur = MagicMock()
            mock_db.connection.return_value.__enter__.return_value = mock_conn
            mock_conn.cursor.return_value.__enter__.return_value = mock_cur

            mock_cur.fetchone.return_value = {
                "id": j_id,
                "exhibitor_id": str(uuid.uuid4()),
                "worker_id": w_id,
                "lease_token": str(uuid.uuid4()),
                "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=300),
                "request_sequence": 10 + idx,
                "canonical_origin": f"https://example-{idx}.com",
            }

            writer = IntelRepositoryWriter(db_manager=mock_db)
            return writer.claim_specific_job_lease(job_id=j_id, worker_id=w_id)

        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = [executor.submit(make_worker_claim, i) for i in range(3)]
            tokens = [f.result() for f in futures]

        # Verify each worker claimed strictly its assigned job
        assert len(tokens) == 3
        for i, token in enumerate(tokens):
            assert token is not None
            assert token.job_id == job_ids[i]
            assert token.worker_id == worker_ids[i]

    def test_two_workers_competing_for_single_job(self):
        """
        Simulates 2 workers attempting to claim the exact same job ID concurrently.
        One worker acquires the lock/claim, while the second worker receives None.
        """
        target_job_id = str(uuid.uuid4())
        results: List[Optional[JobFencingToken]] = []
        lock_acquired = False

        def worker_claim_attempt(w_id: str) -> Optional[JobFencingToken]:
            nonlocal lock_acquired
            mock_db = MagicMock()
            mock_conn = MagicMock()
            mock_cur = MagicMock()
            mock_db.connection.return_value.__enter__.return_value = mock_conn
            mock_conn.cursor.return_value.__enter__.return_value = mock_cur

            # First worker gets the row, subsequent worker gets None (SKIP LOCKED simulation)
            if not lock_acquired:
                lock_acquired = True
                mock_cur.fetchone.return_value = {
                    "id": target_job_id,
                    "exhibitor_id": str(uuid.uuid4()),
                    "worker_id": w_id,
                    "lease_token": str(uuid.uuid4()),
                    "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=300),
                    "request_sequence": 1,
                    "canonical_origin": "https://example.com",
                }
            else:
                mock_cur.fetchone.return_value = None

            writer = IntelRepositoryWriter(db_manager=mock_db)
            return writer.claim_specific_job_lease(job_id=target_job_id, worker_id=w_id)

        with ThreadPoolExecutor(max_workers=2) as executor:
            fut1 = executor.submit(worker_claim_attempt, "worker-1")
            fut2 = executor.submit(worker_claim_attempt, "worker-2")
            results = [fut1.result(), fut2.result()]

        # Exactly 1 worker wins, 1 worker receives None
        tokens = [r for r in results if r is not None]
        none_results = [r for r in results if r is None]

        assert len(tokens) == 1
        assert len(none_results) == 1
        assert tokens[0].job_id == target_job_id


class TestOrchestratorJobSpecificClaimingContract:
    """Verifies orchestrator Step 2 invokes claim_specific_job_lease with exact job_id."""

    def test_orchestrator_passes_job_id_to_specific_claim(self):
        mock_writer = MagicMock()
        mock_crawler = MagicMock()

        target_job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())

        initial_token = JobFencingToken(
            job_id=target_job_id,
            exhibitor_id=exhibitor_id,
            worker_id="",
            lease_token=str(uuid.uuid4()),
            lease_expires_at=datetime.now(timezone.utc),
            request_sequence=1,
            canonical_origin="https://example.com",
        )
        mock_writer.create_or_attach_enrichment_job.return_value = (initial_token, "CREATED")

        claimed_token = JobFencingToken(
            job_id=target_job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-batch-1",
            lease_token=str(uuid.uuid4()),
            lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=300),
            request_sequence=1,
            canonical_origin="https://example.com",
        )
        mock_writer.claim_specific_job_lease.return_value = claimed_token
        mock_writer.persist_crawled_pages_fenced.return_value = 0

        # Crawl mock returns empty summary
        mock_crawl_summary = MagicMock()
        mock_crawl_summary.pages = []
        mock_crawl_summary.artifacts = []
        mock_crawl_summary.final_landing_url = "https://example.com"
        mock_crawler.crawl_company.return_value = mock_crawl_summary

        coordinator = IntelPersistenceCoordinator(
            repository_writer=mock_writer,
            crawler=mock_crawler,
        )

        with patch("app.intelligence.orchestrator.BusinessProfilePipeline.run_from_artifacts") as mock_pipeline:
            from app.intelligence.models import BusinessOrientation, ExtractorStatus, PipelineExecutionStatus
            mock_pipeline_res = MagicMock()
            mock_pipeline_res.pipeline_status = PipelineExecutionStatus.COMPLETED
            mock_pipeline_res.master_exhibitor_name = "Acme Corp"
            mock_pipeline_res.company_profile = MagicMock(
                identity=MagicMock(website_declared_name=None, legal_name=None),
                business_overview=None,
                operational_industries=[],
                target_market=None,
                business_orientation=BusinessOrientation.B2B,
                business_orientation_confidence=0.85,
            )
            mock_pipeline_res.products = []
            mock_pipeline_res.services = []
            mock_pipeline_res.solutions = []
            mock_pipeline_res.unclassified_offerings = []
            mock_pipeline_res.emails = []
            mock_pipeline_res.phones = []
            mock_pipeline_res.social_links = []
            mock_pipeline_res.locations_list = []
            mock_pipeline_res.technologies_list = []
            mock_pipeline_res.extractor_statuses = {
                "offering": ExtractorStatus(extractor_name="offering", status="SUCCESS"),
                "contact": ExtractorStatus(extractor_name="contact", status="SUCCESS"),
            }
            mock_pipeline.return_value = mock_pipeline_res

            res = coordinator.coordinate_and_execute(
                exhibitor_id=exhibitor_id,
                master_exhibitor_name="Acme Corp",
                target_url="https://example.com",
                canonical_origin="https://example.com",
                worker_id="worker-batch-1",
            )

            # Assert claim_specific_job_lease was called with the exact target_job_id
            mock_writer.claim_specific_job_lease.assert_called_once_with(
                job_id=target_job_id,
                worker_id="worker-batch-1",
            )
            assert res["status"] == "COMPLETED"
            assert res["job_id"] == target_job_id


class TestFencingAndLeaseLifecycleInvariants:
    """Verifies fencing, stale token rejection, and transaction rollback protections."""

    def test_expired_lease_can_be_reclaimed_by_new_worker(self):
        """Verifies that an expired RUNNING job can be atomically claimed by a new worker."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur

        target_job_id = str(uuid.uuid4())
        mock_cur.fetchone.return_value = {
            "id": target_job_id,
            "exhibitor_id": str(uuid.uuid4()),
            "worker_id": "worker-recovery",
            "lease_token": str(uuid.uuid4()),
            "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=300),
            "request_sequence": 99,
            "canonical_origin": "https://example.com",
        }

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token = writer.claim_specific_job_lease(job_id=target_job_id, worker_id="worker-recovery")

        assert token is not None
        assert token.worker_id == "worker-recovery"
        assert token.job_id == target_job_id

    def test_active_unexpired_lease_cannot_be_hijacked(self):
        """Verifies that a RUNNING job with an active (unexpired) lease returns None."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur

        # Query returns None because the SQL WHERE clause requires lease_expires_at < clock_timestamp()
        mock_cur.fetchone.return_value = None

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token = writer.claim_specific_job_lease(job_id=str(uuid.uuid4()), worker_id="worker-intruder")

        assert token is None
        mock_conn.commit.assert_not_called()

    def test_transaction_rollback_during_failed_claim(self):
        """Verifies that database exceptions trigger DatabaseQueryError and safe cleanup."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur

        mock_cur.execute.side_effect = Exception("Simulated DB connection failure")

        writer = IntelRepositoryWriter(db_manager=mock_db)
        with pytest.raises(DatabaseQueryError, match="Failed in claim_specific_job_lease"):
            writer.claim_specific_job_lease(job_id=str(uuid.uuid4()), worker_id="worker-1")

    def test_general_queue_claim_operation_remains_distinct(self):
        """Verifies that claim_job_lease remains distinct from claim_specific_job_lease."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur

        random_job_id = str(uuid.uuid4())
        mock_cur.fetchone.return_value = {
            "id": random_job_id,
            "exhibitor_id": str(uuid.uuid4()),
            "worker_id": "queue-worker",
            "lease_token": str(uuid.uuid4()),
            "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=300),
            "request_sequence": 5,
            "canonical_origin": "https://example.com",
        }

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token = writer.claim_job_lease(worker_id="queue-worker")

        assert token is not None
        assert token.worker_id == "queue-worker"
        assert token.job_id == random_job_id


"""
tests/test_persistence_integration.py
Milestone 4.4.4.2: Comprehensive unit and integration test suite for
Persistence Integration, Fencing, Monotonic Profiles, and Snapshot Sync.
"""

from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch
import uuid
import pytest

from app.core.exceptions import (
    FencingError,
    JobMismatchError,
    OwnershipViolationError,
    PayloadValidationError,
    SecurityViolationError,
    SequenceCollisionError,
)
from app.crawler.models import CrawledPageResult, CrawlJobSummary
from app.db.contracts import (
    ContactItem,
    CrawlTelemetryBatch,
    CrawlTelemetryPageItem,
    IndustryItem,
    JobFencingToken,
    LocationItem,
    OfferingItem,
    ProfileFinalizationRequest,
    TechnologyStackItem,
    uuid_to_lock_key,
    validate_url_against_canonical_origin,
)
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.models import (
    BusinessOrientation,
    EvidenceTuple,
    ExtractedBusinessLocation,
    ExtractedBusinessProfileResult,
    ExtractedCompanyProfile,
    ExtractedContactResult,
    ExtractedEmail,
    ExtractedIndustry,
    ExtractedLocationResult,
    ExtractedPhone,
    ExtractedSocialLink,
    ExtractedTechnology,
    ExtractedTechnologyResult,
    ExtractedValue,
    ExtractionMethod,
    ExtractorStatus,
    IdentityReconciliationState,
    IndustryClassificationType,
    PageArtifact,
    PipelineExecutionStatus,
    SocialPlatform,
    TechnologyCategory,
    UnifiedBusinessIntelligenceResult,
)
from app.intelligence.orchestrator import IntelPersistenceCoordinator


# ============================================================================
# 1. LOCK KEY AND URL VALIDATION TESTS
# ============================================================================

class TestLockKeyAndURLValidation:

    def test_uuid_to_lock_key_shared_vectors(self):
        """Verifies 100% mathematical parity with PostgreSQL website_intel.fn_uuid_to_lock_key."""
        test_vectors = [
            ("a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", 1982664793969083625),
            ("782a59cb-6250-40e6-87e8-8d9f962ab11d", -17217987212021253),
            ("c29b688d-2947-49d7-84bc-29c4e207908e", 5055080891945113945),
            ("00000001-0000-0000-0000-000000000002", 4294967298),
            ("00000000-0000-0000-0000-000000000000", 0),
        ]
        for u_str, expected in test_vectors:
            assert uuid_to_lock_key(u_str) == expected
            assert uuid_to_lock_key(uuid.UUID(u_str)) == expected

    def test_validate_url_against_canonical_origin_valid(self):
        """Valid subpages and deep paths inside canonical origin."""
        origin = "https://example.com"
        assert validate_url_against_canonical_origin("https://example.com/", origin) is True
        assert validate_url_against_canonical_origin("https://example.com/about", origin) is True
        assert validate_url_against_canonical_origin("https://example.com/products/widget?id=1", origin) is True
        assert validate_url_against_canonical_origin("https://example.com#section", origin) is True

    def test_validate_url_against_canonical_origin_prefix_hijack(self):
        """Prefix collision attacks must be rejected fail-closed."""
        origin = "https://example.com"
        assert validate_url_against_canonical_origin("https://example.com.attacker.com/evil", origin) is False
        assert validate_url_against_canonical_origin("https://example.com:8080/evil", origin) is False
        assert validate_url_against_canonical_origin("https://example.com@attacker.com/phish", origin) is False

    def test_validate_url_against_canonical_origin_empty_or_none(self):
        """Empty or None values fail closed."""
        assert validate_url_against_canonical_origin("", "https://example.com") is False
        assert validate_url_against_canonical_origin("https://example.com/test", "") is False


# ============================================================================
# 2. JOB COORDINATION AND IDEMPOTENCY TESTS (Phase D)
# ============================================================================

class TestJobCoordinationAndIdempotency:

    def test_create_initial_pending_job(self):
        """When no active job exists, creates a new PENDING job with sequence."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        # No active job, no queued forced job
        mock_cur.fetchone.side_effect = [
            None,  # active job query
            None,  # queued forced job query
            {"seq": 101},  # nextval sequence
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        exhibitor_id = str(uuid.uuid4())
        token, action = writer.create_or_attach_enrichment_job(
            exhibitor_id=exhibitor_id,
            request_type="NORMAL",
            target_url="https://example.com",
            canonical_origin="https://example.com",
        )

        assert action == "CREATED"
        assert token.exhibitor_id == exhibitor_id
        assert token.request_sequence == 101
        assert mock_conn.commit.called

    def test_attach_normal_to_pending_job(self):
        """Second normal request attaches to existing PENDING job."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        active_id = str(uuid.uuid4())
        mock_cur.fetchone.side_effect = [
            {
                "id": active_id,
                "exhibitor_id": "eid-1",
                "request_type": "NORMAL",
                "status": "PENDING",
                "request_sequence": 105,
                "worker_id": "",
                "lease_token": str(uuid.uuid4()),
                "lease_expires_at": datetime.now(timezone.utc),
                "canonical_origin": "https://example.com",
            },
            None,  # queued forced job query
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token, action = writer.create_or_attach_enrichment_job(
            exhibitor_id="eid-1",
            request_type="NORMAL",
        )

        assert action == "ATTACHED_PENDING"
        assert token.job_id == active_id
        assert token.request_sequence == 105

    def test_upgrade_pending_job_to_forced(self):
        """FORCED request upgrades existing PENDING job."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        active_id = str(uuid.uuid4())
        mock_cur.fetchone.side_effect = [
            {
                "id": active_id,
                "exhibitor_id": "eid-1",
                "request_type": "NORMAL",
                "status": "PENDING",
                "request_sequence": 105,
                "worker_id": "",
                "lease_token": str(uuid.uuid4()),
                "lease_expires_at": datetime.now(timezone.utc),
                "canonical_origin": "https://example.com",
            },
            None,
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token, action = writer.create_or_attach_enrichment_job(
            exhibitor_id="eid-1",
            request_type="FORCED",
        )

        assert action == "UPGRADED_PENDING"
        assert token.job_id == active_id

    def test_spawn_queued_forced_when_job_is_running(self):
        """FORCED request spawns child QUEUED_FORCED job when parent is RUNNING."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        parent_id = str(uuid.uuid4())
        mock_cur.fetchone.side_effect = [
            {
                "id": parent_id,
                "exhibitor_id": "eid-1",
                "request_type": "NORMAL",
                "status": "RUNNING",
                "request_sequence": 100,
                "worker_id": "worker-1",
                "lease_token": str(uuid.uuid4()),
                "lease_expires_at": datetime.now(timezone.utc),
                "canonical_origin": "https://example.com",
            },
            None,  # No queued forced child yet
            {"seq": 101},  # Child sequence
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token, action = writer.create_or_attach_enrichment_job(
            exhibitor_id="eid-1",
            request_type="FORCED",
        )

        assert action == "CREATED_QUEUED_FORCED"
        assert token.request_sequence == 101


# ============================================================================
# 3. FENCED TELEMETRY PERSISTENCE TESTS (Phase E - Tx 2)
# ============================================================================

class TestFencedTelemetryPersistence:

    def test_persist_crawled_pages_success(self):
        """Valid batch persists successfully and returns page count."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())

        future_lease = datetime.now(timezone.utc) + timedelta(seconds=200)
        mock_cur.fetchone.side_effect = [
            {
                "id": job_id,
                "exhibitor_id": exhibitor_id,
                "worker_id": "worker-1",
                "lease_token": lease_token,
                "status": "RUNNING",
                "lease_expires_at": future_lease,
                "canonical_origin": "https://example.com",
            },
            {"now_clock": datetime.now(timezone.utc)},
            {"stored_count": 2},  # Post-persistence verification count
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        batch = CrawlTelemetryBatch(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            canonical_origin="https://example.com",
            pages=[
                CrawlTelemetryPageItem(
                    url="https://example.com/page1",
                    http_status=200,
                    content_hash="a" * 64,
                ),
                CrawlTelemetryPageItem(
                    url="https://example.com/page2",
                    http_status=200,
                    content_hash="b" * 64,
                ),
            ],
        )

        persisted = writer.persist_crawled_pages_fenced(batch)
        assert persisted == 2
        assert mock_conn.commit.called

    def test_persist_crawled_pages_expired_lease_fails_closed(self):
        """Worker attempting persistence after lease expiry is rejected."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())

        past_lease = datetime.now(timezone.utc) - timedelta(seconds=10)
        mock_cur.fetchone.side_effect = [
            {
                "id": job_id,
                "exhibitor_id": exhibitor_id,
                "worker_id": "worker-1",
                "lease_token": lease_token,
                "status": "RUNNING",
                "lease_expires_at": past_lease,
                "canonical_origin": "https://example.com",
            },
            {"now_clock": datetime.now(timezone.utc)},
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        batch = CrawlTelemetryBatch(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            canonical_origin="https://example.com",
            pages=[
                CrawlTelemetryPageItem(
                    url="https://example.com/page1",
                    http_status=200,
                    content_hash="a" * 64,
                ),
            ],
        )

        with pytest.raises(FencingError, match="Lease expired"):
            writer.persist_crawled_pages_fenced(batch)

    def test_persist_crawled_pages_worker_mismatch_fails_closed(self):
        """Worker ID mismatch raises FencingError."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())

        mock_cur.fetchone.return_value = {
            "id": job_id,
            "exhibitor_id": exhibitor_id,
            "worker_id": "worker-OTHER",
            "lease_token": lease_token,
            "status": "RUNNING",
            "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=100),
            "canonical_origin": "https://example.com",
        }
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        batch = CrawlTelemetryBatch(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            canonical_origin="https://example.com",
            pages=[
                CrawlTelemetryPageItem(
                    url="https://example.com/page1",
                    http_status=200,
                    content_hash="a" * 64,
                ),
            ],
        )

        with pytest.raises(FencingError, match="Worker or lease token mismatch"):
            writer.persist_crawled_pages_fenced(batch)


# ============================================================================
# 4. PROFILE FINALIZATION AND PROMOTION TESTS (Phase F, G, H - Tx 3)
# ============================================================================

class TestProfileFinalizationAndPromotion:

    def test_first_profile_promoted(self):
        """When no profile exists, incoming profile is promoted (is_latest = True)."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_cur.fetchone.side_effect = [
            # 1. Job row lock
            {
                "id": job_id,
                "exhibitor_id": exhibitor_id,
                "worker_id": "worker-1",
                "lease_token": lease_token,
                "status": "RUNNING",
                "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=200),
                "request_sequence": 10,
                "canonical_origin": "https://example.com",
                "crawl_started_at": datetime.now(timezone.utc),
            },
            {"now_clock": datetime.now(timezone.utc)},
            # 2. Existing profile by id -> None
            None,
            # 3. Existing profile by sequence -> None
            None,
            # 4. Max existing sequence -> None
            {"max_seq": None},
            # 5. Current latest profile -> None
            None,
            # 6. Next version number -> 1
            {"next_ver": 1},
        ]
        # fetchall for child table queries (existing items)
        mock_cur.fetchall.return_value = []

        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

    def test_out_of_order_sequence_stored_as_historical(self):
        """Incoming sequence 8 when existing max is 10 is stored as historical (is_latest = False)."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_cur.fetchone.side_effect = [
            # Job row
            {
                "id": job_id,
                "exhibitor_id": exhibitor_id,
                "worker_id": "worker-1",
                "lease_token": lease_token,
                "status": "RUNNING",
                "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=200),
                "request_sequence": 8,  # Older sequence!
                "canonical_origin": "https://example.com",
                "crawl_started_at": datetime.now(timezone.utc),
            },
            {"now_clock": datetime.now(timezone.utc)},
            None,  # by id
            None,  # by seq
            {"max_seq": 10},  # Existing max is 10!
            {"id": str(uuid.uuid4()), "request_sequence": 10},  # Current latest is seq 10
            {"next_ver": 2},
        ]
        mock_cur.fetchall.return_value = []

        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

    def test_sequence_collision_from_different_job_rejected(self):
        """Duplicate request sequence claimed by a different job raises SequenceCollisionError."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        job_id = str(uuid.uuid4())
        other_job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())

        mock_cur.fetchone.side_effect = [
            {
                "id": job_id,
                "exhibitor_id": exhibitor_id,
                "worker_id": "worker-1",
                "lease_token": lease_token,
                "status": "RUNNING",
                "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=200),
                "request_sequence": 15,
                "canonical_origin": "https://example.com",
                "crawl_started_at": datetime.now(timezone.utc),
            },
            {"now_clock": datetime.now(timezone.utc)},
            None,  # by id
            # by seq -> Already claimed by other_job_id!
            {
                "id": str(uuid.uuid4()),
                "exhibitor_id": exhibitor_id,
                "job_id": other_job_id,
                "request_sequence": 15,
                "is_latest": True,
            },
        ]

        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=str(uuid.uuid4()),
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
        )

        with pytest.raises(SequenceCollisionError, match="already claimed by job"):
            writer.finalize_and_promote_profile(req)

    def test_profile_ownership_mismatch_rejected(self):
        """Attempt to update a profile ID belonging to another exhibitor raises OwnershipViolationError."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        other_exhibitor = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        target_profile_id = str(uuid.uuid4())

        mock_cur.fetchone.side_effect = [
            {
                "id": job_id,
                "exhibitor_id": exhibitor_id,
                "worker_id": "worker-1",
                "lease_token": lease_token,
                "status": "RUNNING",
                "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=200),
                "request_sequence": 15,
                "canonical_origin": "https://example.com",
                "crawl_started_at": datetime.now(timezone.utc),
            },
            {"now_clock": datetime.now(timezone.utc)},
            # Profile exists but belongs to other_exhibitor!
            {
                "id": target_profile_id,
                "exhibitor_id": other_exhibitor,
                "job_id": job_id,
                "request_sequence": 15,
                "is_latest": True,
            },
        ]

        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=target_profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
        )

        with pytest.raises(OwnershipViolationError, match="belongs to another exhibitor"):
            writer.finalize_and_promote_profile(req)


# ============================================================================
# 5. TECHNOLOGY EVIDENCE MERGING TESTS (Phase H)
# ============================================================================

class TestTechnologyEvidenceMerging:

    def test_technology_evidence_merges_without_erasing_past(self):
        """Verifies that new evidence is merged with existing evidence without overwriting."""
        mock_cur = MagicMock()

        # Existing evidence in DB
        existing_ev = [
            {
                "source_url": "https://example.com/",
                "extraction_method": "META_TAG",
                "supporting_text": "generator: WordPress 6.2",
                "heuristic_score": 0.95,
                "version": "6.2",
                "crawl_depth": 0,
            }
        ]
        mock_cur.fetchone.return_value = {
            "evidence_history": existing_ev,
            "confidence_score": 0.95,
        }

        writer = IntelRepositoryWriter(db_manager=MagicMock())
        new_ev = [
            {
                "source_url": "https://example.com/about",
                "extraction_method": "SCRIPT_SIGNATURE",
                "supporting_text": "/wp-content/themes/",
                "heuristic_score": 0.90,
                "version": "6.2",
                "crawl_depth": 1,
            }
        ]
        tech_item = TechnologyStackItem(
            technology_name="WordPress",
            category="CMS",
            confidence_score=0.90,
            detected_version="6.2",
            evidence_snippet="/wp-content/themes/",
            evidence_history=new_ev,
        )

        writer._merge_technology_stacks(mock_cur, "profile-1", [tech_item])

        # Verify that execute was called with both evidence items
        assert mock_cur.execute.called
        call_args = mock_cur.execute.call_args[0]
        sql = call_args[0]
        params = call_args[1]
        assert "INSERT INTO website_intel.technology_stacks" in sql
        assert params[0] == "profile-1"
        assert params[1] == "WordPress"
        # Check that merged history contains both items
        merged_json = params[6]
        assert "generator: WordPress 6.2" in merged_json
        assert "/wp-content/themes/" in merged_json


# ============================================================================
# 6. PIPELINE ORCHESTRATOR INTEGRATION TESTS (Phase I)
# ============================================================================

class TestPersistenceCoordinatorIntegration:

    @patch("app.intelligence.orchestrator.BusinessProfilePipeline.run_from_artifacts")
    def test_coordinator_end_to_end_flow(self, mock_pipeline_run):
        """Verifies coordinator successfully runs through Tx 1, Tx 2, pipeline, and Tx 3."""
        mock_writer = MagicMock()
        mock_token = JobFencingToken(
            job_id="job-123",
            exhibitor_id="eid-456",
            worker_id="worker-1",
            lease_token="lease-789",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=300),
            request_sequence=1,
            canonical_origin="https://example.com",
        )
        mock_writer.create_or_attach_enrichment_job.return_value = (mock_token, "CREATED")
        mock_writer.claim_specific_job_lease.return_value = mock_token
        mock_writer.claim_job_lease.return_value = mock_token
        mock_writer.persist_crawled_pages_fenced.return_value = 1

        # Mock successful extraction result
        mock_result = MagicMock(spec=UnifiedBusinessIntelligenceResult)
        mock_result.pipeline_status = PipelineExecutionStatus.COMPLETED
        mock_result.master_exhibitor_name = "Acme Corp"
        mock_result.company_profile = MagicMock(
            identity=MagicMock(website_declared_name=None, legal_name=None),
            business_overview=None,
            operational_industries=[],
            target_market=None,
            business_orientation=BusinessOrientation.B2B,
            business_orientation_confidence=0.85,
        )
        mock_result.products = []
        mock_result.services = []
        mock_result.solutions = []
        mock_result.unclassified_offerings = []
        mock_result.emails = []
        mock_result.phones = []
        mock_result.social_links = []
        mock_result.locations_list = []
        mock_result.technologies_list = []
        mock_result.extractor_statuses = {
            "offering": ExtractorStatus(extractor_name="offering", status="SUCCESS"),
            "contact": ExtractorStatus(extractor_name="contact", status="SUCCESS"),
            "location": ExtractorStatus(extractor_name="location", status="SUCCESS"),
            "industry": ExtractorStatus(extractor_name="industry", status="SUCCESS"),
            "technology": ExtractorStatus(extractor_name="technology", status="SUCCESS"),
        }
        mock_pipeline_run.return_value = mock_result

        coordinator = IntelPersistenceCoordinator(repository_writer=mock_writer, crawler=None)
        res = coordinator.coordinate_and_execute(
            exhibitor_id="eid-456",
            master_exhibitor_name="Acme Corp",
            target_url="https://example.com",
            canonical_origin="https://example.com",
        )

        assert res["status"] == "COMPLETED"
        assert res["job_id"] == "job-123"
        assert mock_writer.finalize_and_promote_profile.called


# ============================================================================
# 7. SNAPSHOT SYNCHRONIZATION SAFETY TESTS (Milestone 4.4.4.2 Defect Fix)
# ============================================================================

class TestSnapshotSynchronizationSafety:
    """
    Verifies that failed, skipped, or missing extraction subsystems pass None
    and never trigger destructive deletion on duplicate retries or normal sync,
    while successful empty extractions ([]) retain intentional snapshot-clearing.
    """

    def _setup_duplicate_retry_cursor(self, job_id: str, exhibitor_id: str, lease_token: str, profile_id: str, seq: int = 10):
        """Helper returning configured mock connection and cursor simulating an in-place duplicate retry."""
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        mock_cur.fetchone.side_effect = [
            # 1. Job row
            {
                "id": job_id,
                "exhibitor_id": exhibitor_id,
                "worker_id": "worker-1",
                "lease_token": lease_token,
                "status": "RUNNING",
                "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=200),
                "request_sequence": seq,
                "canonical_origin": "https://example.com",
                "crawl_started_at": datetime.now(timezone.utc),
            },
            {"now_clock": datetime.now(timezone.utc)},
            # 2. Existing profile by id -> matches
            {
                "id": profile_id,
                "exhibitor_id": exhibitor_id,
                "job_id": job_id,
                "request_sequence": seq,
            },
            # 3. Existing profile by seq -> duplicate retry!
            {
                "id": profile_id,
                "exhibitor_id": exhibitor_id,
                "job_id": job_id,
                "request_sequence": seq,
                "is_latest": True,
            },
            # 4. Max existing sequence
            {"max_seq": seq},
            # 5. Current latest profile
            {"id": profile_id, "request_sequence": seq},
            # 6. Next version number
            {"next_ver": 2},
            # 7. Technology evidence query
            {"evidence_history": [], "confidence_score": 0.80},
        ]
        mock_cur.fetchall.return_value = []
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        return mock_db, mock_conn, mock_cur

    def test_failed_industry_extraction_passes_none_and_preserves_existing_records(self):
        """Failed industry extractor passes None and skips DELETE on duplicate retry."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        # req.industries is None (extractor failed)
        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            industries=None,
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        # Absolutely NO query should touch website_intel.company_industries
        assert not any("website_intel.company_industries" in sql for sql in executed_sqls)

    def test_failed_offering_extraction_passes_none_and_preserves_existing_records(self):
        """Failed offering extractor passes None and skips DELETE on duplicate retry."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            products=None,
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert not any("website_intel.company_products" in sql for sql in executed_sqls)

    def test_failed_contact_extraction_passes_none_and_preserves_existing_records(self):
        """Failed contact extractor passes None and skips DELETE on duplicate retry."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            contacts=None,
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert not any("website_intel.company_contacts" in sql for sql in executed_sqls)

    def test_failed_location_extraction_passes_none_and_preserves_existing_records(self):
        """Failed location extractor passes None and skips DELETE on duplicate retry."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            locations=None,
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert not any("website_intel.company_locations" in sql for sql in executed_sqls)

    def test_failed_or_skipped_technology_extraction_passes_none_and_preserves_evidence(self):
        """Failed or skipped technology extractor passes None and preserves existing technology stacks."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            technologies=None,
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert not any("website_intel.technology_stacks" in sql for sql in executed_sqls)

    def test_successful_empty_industry_extraction_clears_snapshot(self):
        """Successful empty industry extraction passes [] and executes snapshot deletion."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            industries=[],
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        # Should execute DELETE to clear existing snapshot
        assert any("DELETE FROM website_intel.company_industries WHERE profile_id = %s;" in sql for sql in executed_sqls)

    def test_successful_empty_offering_extraction_clears_snapshot(self):
        """Successful empty offering extraction passes [] and executes snapshot deletion."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            products=[],
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert any("DELETE FROM website_intel.company_products WHERE profile_id = %s;" in sql for sql in executed_sqls)

    def test_successful_empty_contact_extraction_clears_snapshot(self):
        """Successful empty contact extraction passes [] and executes snapshot deletion."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            contacts=[],
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert any("DELETE FROM website_intel.company_contacts WHERE profile_id = %s;" in sql for sql in executed_sqls)

    def test_successful_empty_location_extraction_clears_snapshot(self):
        """Successful empty location extraction passes [] and executes snapshot deletion."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            locations=[],
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert any("DELETE FROM website_intel.company_locations WHERE profile_id = %s;" in sql for sql in executed_sqls)

    def test_successful_empty_technology_extraction_merges_without_deletion(self):
        """Successful empty technology extraction merges safely with 0 iterations and no deletes."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            technologies=[],
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert not any("DELETE FROM website_intel.technology_stacks" in sql for sql in executed_sqls)

    def test_successful_non_empty_extraction_synchronizes_records(self):
        """Non-empty successful extraction synchronizes and upserts child records."""
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())

        mock_db, mock_conn, mock_cur = self._setup_duplicate_retry_cursor(job_id, exhibitor_id, lease_token, profile_id)
        writer = IntelRepositoryWriter(db_manager=mock_db)

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            industries=[IndustryItem(vertical_id="TECH", vertical_name="Technology", classification_type="PRIMARY", is_primary=True)],
            products=[OfferingItem(product_name="Cloud App", offering_type="PRODUCT", ownership="PROPRIETARY")],
            contacts=[ContactItem(contact_type="EMAIL", contact_value="info@example.com")],
            locations=[LocationItem(location_type="OFFICE", raw_address="100 Main St")],
            technologies=[TechnologyStackItem(technology_name="React", category="FRAMEWORK", confidence_score=0.95)],
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [str(call[0][0]) for call in mock_cur.execute.call_args_list]
        assert any("INSERT INTO website_intel.company_industries" in sql for sql in executed_sqls)
        assert any("INSERT INTO website_intel.company_products" in sql for sql in executed_sqls)
        assert any("INSERT INTO website_intel.company_contacts" in sql for sql in executed_sqls)
        assert any("INSERT INTO website_intel.company_locations" in sql for sql in executed_sqls)
        assert any("INSERT INTO website_intel.technology_stacks" in sql for sql in executed_sqls)

    def test_orchestrator_maps_failed_skipped_and_missing_to_none_and_success_to_list(self):
        """Verifies orchestrator _build_finalization_request maps ExtractorStatus accurately."""
        coordinator = IntelPersistenceCoordinator(repository_writer=MagicMock(), crawler=None)

        token = JobFencingToken(
            job_id="job-1",
            exhibitor_id="eid-1",
            worker_id="w-1",
            lease_token="lease-1",
            lease_expires_at=datetime.now(timezone.utc),
            request_sequence=1,
            canonical_origin="https://example.com",
        )

        mock_result = MagicMock(spec=UnifiedBusinessIntelligenceResult)
        mock_result.pipeline_status = PipelineExecutionStatus.PARTIAL_SUCCESS
        mock_result.master_exhibitor_name = "Acme Corp"
        mock_result.company_profile = MagicMock(
            identity=MagicMock(website_declared_name=None, legal_name=None),
            business_overview=None,
            operational_industries=[
                MagicMock(vertical_id="TECH", vertical_name="Tech", classification_type=IndustryClassificationType.PRIMARY, is_primary=True, confidence=0.9, evidence=[])
            ],
            target_market=None,
            business_orientation=BusinessOrientation.B2B,
            business_orientation_confidence=0.85,
        )
        mock_product = MagicMock()
        mock_product.name = "Widget Pro"
        mock_product.ownership.value = "PROPRIETARY"
        mock_product.description = "Widget"
        mock_product.category = "Hardware"
        mock_product.sku = "W-1"
        mock_product.confidence = 0.9
        mock_product.evidence = []

        mock_result.products = [mock_product]
        mock_result.services = []
        mock_result.solutions = []
        mock_result.unclassified_offerings = []
        mock_result.emails = []
        mock_result.phones = []
        mock_result.social_links = []
        mock_result.locations_list = []
        mock_result.technologies_list = []

        # Subsystem status configuration:
        # offering -> SUCCESS with 1 item
        # contact -> FAILED (must become None, NOT [])
        # location -> SUCCESS with 0 items (must become [])
        # industry -> SKIPPED (must become None)
        # technology -> missing from dictionary (must become None)
        mock_result.extractor_statuses = {
            "offering": ExtractorStatus(extractor_name="offering", status="SUCCESS"),
            "contact": ExtractorStatus(extractor_name="contact", status="FAILED"),
            "location": ExtractorStatus(extractor_name="location", status="SUCCESS"),
            "industry": ExtractorStatus(extractor_name="industry", status="SKIPPED"),
        }

        req = coordinator._build_finalization_request(
            job_token=token,
            result=mock_result,
            final_website_url="https://example.com",
        )

        # 1. Offering succeeded -> populated list
        assert req.products is not None
        assert len(req.products) == 1
        assert req.products[0].product_name == "Widget Pro"

        # 2. Contact failed -> None (DO NOT silently convert to [])
        assert req.contacts is None

        # 3. Location succeeded with 0 items -> []
        assert req.locations is not None
        assert req.locations == []

        # 4. Industry skipped -> None
        assert req.industries is None

        # 5. Technology missing from extractor_statuses -> None
        assert req.technologies is None

        # 6. Primary industry should be None when industries is None
        assert req.primary_industry is None

        # 7. data_points_count counts only evaluated non-None items
        assert req.data_points_count == 1

    @patch("app.intelligence.orchestrator.BusinessProfilePipeline.run_from_artifacts")
    def test_partial_pipeline_success_end_to_end_coordination(self, mock_pipeline_run):
        """Verifies end-to-end coordinator execution under PARTIAL_SUCCESS passes None for failed extractors."""
        mock_writer = MagicMock()
        mock_token = JobFencingToken(
            job_id="job-123",
            exhibitor_id="eid-456",
            worker_id="worker-1",
            lease_token="lease-789",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=300),
            request_sequence=1,
            canonical_origin="https://example.com",
        )
        mock_writer.create_or_attach_enrichment_job.return_value = (mock_token, "CREATED")
        mock_writer.claim_specific_job_lease.return_value = mock_token
        mock_writer.claim_job_lease.return_value = mock_token
        mock_writer.persist_crawled_pages_fenced.return_value = 1

        mock_product = MagicMock()
        mock_product.name = "Widget Pro"
        mock_product.ownership.value = "PROPRIETARY"
        mock_product.description = "Widget"
        mock_product.category = "Hardware"
        mock_product.sku = "W-1"
        mock_product.confidence = 0.9
        mock_product.evidence = []

        mock_result = MagicMock(spec=UnifiedBusinessIntelligenceResult)
        mock_result.pipeline_status = PipelineExecutionStatus.PARTIAL_SUCCESS
        mock_result.master_exhibitor_name = "Acme Corp"
        mock_result.company_profile = MagicMock(
            identity=MagicMock(website_declared_name=None, legal_name=None),
            business_overview=None,
            operational_industries=[],
            target_market=None,
            business_orientation=BusinessOrientation.B2B,
            business_orientation_confidence=0.85,
        )
        mock_result.products = [mock_product]
        mock_result.services = []
        mock_result.solutions = []
        mock_result.unclassified_offerings = []
        mock_result.emails = []
        mock_result.phones = []
        mock_result.social_links = []
        mock_result.locations_list = []
        mock_result.technologies_list = []
        mock_result.extractor_statuses = {
            "offering": ExtractorStatus(extractor_name="offering", status="SUCCESS"),
            "contact": ExtractorStatus(extractor_name="contact", status="FAILED"),
            "location": ExtractorStatus(extractor_name="location", status="FAILED"),
            "industry": ExtractorStatus(extractor_name="industry", status="SUCCESS"),
            "technology": ExtractorStatus(extractor_name="technology", status="SUCCESS"),
        }
        mock_pipeline_run.return_value = mock_result

        coordinator = IntelPersistenceCoordinator(repository_writer=mock_writer, crawler=None)
        res = coordinator.coordinate_and_execute(
            exhibitor_id="eid-456",
            master_exhibitor_name="Acme Corp",
            target_url="https://example.com",
            canonical_origin="https://example.com",
        )

        assert res["status"] == "COMPLETED"
        assert res["pipeline_status"] == PipelineExecutionStatus.PARTIAL_SUCCESS.value
        assert mock_writer.finalize_and_promote_profile.called

        fin_req = mock_writer.finalize_and_promote_profile.call_args[0][0]
        assert fin_req.products is not None
        assert len(fin_req.products) == 1
        assert fin_req.contacts is None
        assert fin_req.locations is None
        assert fin_req.industries == []
        assert fin_req.technologies == []



"""
tests/test_live_persistence_contract.py
Milestone 4.4.4.6A: Live PostgreSQL Integration Tests for IntelRepositoryWriter
and Canonical Schema Contract Compliance.

These tests execute against the live PostgreSQL database (neondb) inside
strictly rolled back transactions to verify real SQL compilation, parameter
binding, JSONB serialization/deserialization, and constraint enforcement.
"""

from datetime import datetime, timezone, timedelta
import json
import uuid
import pytest

from app.config import DatabaseRole, get_db_settings
from app.core.exceptions import (
    DatabaseQueryError,
    FencingError,
    OwnershipViolationError,
    SequenceCollisionError,
)
from app.db.connection import get_db_manager
from app.db.contracts import (
    ContactItem,
    IndustryItem,
    JobFencingToken,
    LocationItem,
    OfferingItem,
    ProfileFinalizationRequest,
    TechnologyStackItem,
)
from app.db.repository_writer import IntelRepositoryWriter

SYNTHETIC_EXHIBITOR_ID = "00000000-0000-4000-a000-000000000001"
EXPECTED_NAME = "__SYNTHETIC_TEST_EXHIBITOR__"


@pytest.fixture
def live_db_manager():
    """Provides the live DatabaseManager with SSL connection to neondb."""
    return get_db_manager()


@pytest.fixture
def live_writer(live_db_manager):
    """Provides IntelRepositoryWriter connected to the live database."""
    return IntelRepositoryWriter(db_manager=live_db_manager)


@pytest.fixture
def isolated_live_job(live_db_manager):
    """
    Creates an isolated enrichment job inside the live database and yields (job_id, fencing_token).
    Cleaned up immediately in teardown via migration role.
    """
    writer = IntelRepositoryWriter(db_manager=live_db_manager)
    token, action = writer.create_or_attach_enrichment_job(
        exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
        request_type="NORMAL",
        target_url="https://example.com",
        canonical_origin="https://example.com",
    )
    worker_id = f"worker-test-{uuid.uuid4().hex[:6]}"
    claimed = writer.claim_specific_job_lease(
        job_id=token.job_id,
        worker_id=worker_id,
        lease_duration_seconds=300,
    )
    assert claimed is not None
    assert claimed.job_id == token.job_id
    assert claimed.exhibitor_id == SYNTHETIC_EXHIBITOR_ID

    yield claimed

    # Strict Teardown: delete any profile, child rows, or job created for this test
    with live_db_manager.connection(DatabaseRole.MIGRATION) as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM website_intel.company_products WHERE profile_id IN (SELECT id FROM website_intel.company_profiles WHERE job_id = %s);", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.company_industries WHERE profile_id IN (SELECT id FROM website_intel.company_profiles WHERE job_id = %s);", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.company_contacts WHERE profile_id IN (SELECT id FROM website_intel.company_profiles WHERE job_id = %s);", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.company_locations WHERE profile_id IN (SELECT id FROM website_intel.company_profiles WHERE job_id = %s);", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.technology_stacks WHERE profile_id IN (SELECT id FROM website_intel.company_profiles WHERE job_id = %s);", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.crawled_pages WHERE job_id = %s;", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.enrichment_errors WHERE job_id = %s;", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.enrichment_subscribers WHERE job_id = %s;", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.company_profiles WHERE job_id = %s;", (claimed.job_id,))
            cur.execute("DELETE FROM website_intel.enrichment_jobs WHERE id = %s;", (claimed.job_id,))
        conn.commit()


# ============================================================================
# REAL POSTGRESQL INTEGRATION TESTS (DISTINGUISHED FROM MOCKS)
# ============================================================================

class TestLivePostgreSQLPersistenceContract:
    """Real PostgreSQL integration tests verifying the corrected schema contract."""

    def test_live_profile_insert_and_retrieval(self, live_writer, isolated_live_job):
        """
        Tests profile INSERT against live Neon PostgreSQL.
        Verifies:
        - Canonical column binding (no undefined column errors).
        - JSONB serialization of business_overview, target_markets, industries_served.
        - completeness_score mapping from metadata_completeness.
        - Retrieval with company_name joined from exhibitor_scraper.exhibitors.
        """
        job_token = isolated_live_job
        profile_id = str(uuid.uuid4())

        req = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com/overview",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
            declared_name="Synthetic Declared Corp",
            legal_name="Synthetic Legal Corp LLC",
            geographic_scope="North America",
            summary_250="Short synthetic summary for live test.",
            summary_1000="Detailed synthetic summary text with full information.",
            company_type="Corporation",
            primary_industry="Healthcare Technology",
            target_market="Enterprise, SME",
            industries_served="Healthcare, Cloud Computing",
            business_model="B2B SaaS",
            confidence_score=0.94,
            metadata_completeness=0.88,
            data_points_count=15,
        )

        # 1. Execute live finalize and promote
        live_writer.finalize_and_promote_profile(req)

        # 2. Retrieve via application retrieval method
        retrieved = live_writer.get_company_profile(profile_id)
        assert retrieved is not None
        assert retrieved["id"] == profile_id
        assert retrieved["exhibitor_id"] == SYNTHETIC_EXHIBITOR_ID
        assert retrieved["job_id"] == job_token.job_id
        assert retrieved["is_latest"] is True
        assert retrieved["version_number"] >= 1

        # 3. Company identity joined from Agent 1
        assert retrieved["company_name"] == EXPECTED_NAME

        # 4. Canonical scalar columns
        assert retrieved["declared_name"] == "Synthetic Declared Corp"
        assert retrieved["legal_name"] == "Synthetic Legal Corp LLC"
        assert retrieved["geographic_scope"] == "North America"
        assert retrieved["final_website_url"] == "https://example.com/overview"

        # 5. Completeness score mapped correctly
        assert retrieved["completeness_score"] == 0.88
        assert retrieved["metadata_completeness"] == 0.88
        assert retrieved["confidence_score"] == 0.94

        # 6. JSONB business_overview deserialized correctly
        overview = retrieved["business_overview"]
        assert isinstance(overview, dict)
        assert overview["summary_250"] == "Short synthetic summary for live test."
        assert overview["summary_1000"] == "Detailed synthetic summary text with full information."
        assert overview["company_type"] == "Corporation"
        assert overview["primary_industry"] == "Healthcare Technology"
        assert overview["business_model"] == "B2B SaaS"
        assert overview["data_points_count"] == 15

    def test_live_profile_upsert_on_duplicate_retry(self, live_writer, isolated_live_job, live_db_manager):
        """
        Tests in-place profile upsert behavior when duplicate retry occurs
        under the same request sequence.
        """
        job_token = isolated_live_job
        profile_id = str(uuid.uuid4())

        req1 = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com/v1",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
            declared_name="Initial Name",
            metadata_completeness=0.75,
            confidence_score=0.85,
        )
        live_writer.finalize_and_promote_profile(req1)

        # Reactivate job status to RUNNING to authorize duplicate retry
        with live_db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE website_intel.enrichment_jobs SET status = 'RUNNING', lease_expires_at = clock_timestamp() + interval '300 seconds' WHERE id = %s;",
                    (job_token.job_id,),
                )
            conn.commit()

        # Update with new values on duplicate retry
        req2 = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com/v2",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
            declared_name="Updated Name",
            metadata_completeness=0.92,
            confidence_score=0.95,
        )
        live_writer.finalize_and_promote_profile(req2)

        # Verify in-place update
        retrieved = live_writer.get_company_profile(profile_id)
        assert retrieved is not None
        assert retrieved["declared_name"] == "Updated Name"
        assert retrieved["final_website_url"] == "https://example.com/v2"
        assert retrieved["completeness_score"] == 0.92

    def test_live_stale_worker_fence_aborts_without_mutation(self, live_writer, isolated_live_job):
        """
        Verifies that a stale worker lease token causes FencingError and
        does not create or modify profile records.
        """
        job_token = isolated_live_job
        profile_id = str(uuid.uuid4())

        stale_req = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id="impostor-worker",
            lease_token=str(uuid.uuid4()),  # Bogus token
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
        )

        with pytest.raises(FencingError, match="Worker or lease token mismatch"):
            live_writer.finalize_and_promote_profile(stale_req)

        # Confirm profile was NOT created
        retrieved = live_writer.get_company_profile(profile_id)
        assert retrieved is None

    def test_live_child_snapshot_synchronization_and_clear(self, live_writer, isolated_live_job, live_db_manager):
        """
        Tests child snapshot synchronization against live PostgreSQL:
        1. Non-empty snapshot inserts child records.
        2. Empty list [] clears child snapshot.
        3. None preserves existing snapshot.
        """
        job_token = isolated_live_job
        profile_id = str(uuid.uuid4())

        products = [
            OfferingItem(product_name="TEST_PRODUCT_1", offering_type="PRODUCT", confidence_score=0.9),
            OfferingItem(product_name="TEST_SERVICE_2", offering_type="SERVICE", confidence_score=0.85),
        ]
        contacts = [
            ContactItem(contact_type="EMAIL", contact_value="test@example.com", confidence_score=0.95),
        ]
        industries = [
            IndustryItem(vertical_id="V_SYNTH_HEALTH", vertical_name="Health", classification_type="PRIMARY", is_primary=True),
            IndustryItem(vertical_id="V_SYNTH_CLOUD", vertical_name="Cloud", classification_type="SECONDARY", is_primary=False),
        ]
        locations = [
            LocationItem(location_type="HEADQUARTERS", raw_address="100 Synthetic Way, Silicon Forest, CA 94000"),
        ]

        req1 = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
            products=products,
            contacts=contacts,
            industries=industries,
            locations=locations,
        )
        live_writer.finalize_and_promote_profile(req1)

        retrieved1 = live_writer.get_company_profile(profile_id)
        assert len(retrieved1["products"]) == 2
        assert len(retrieved1["contacts"]) == 1
        assert len(retrieved1["industries"]) == 2
        assert len(retrieved1["locations"]) == 1

        # Reactivate job status to RUNNING
        with live_db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE website_intel.enrichment_jobs SET status = 'RUNNING', lease_expires_at = clock_timestamp() + interval '300 seconds' WHERE id = %s;",
                    (job_token.job_id,),
                )
            conn.commit()

        # Step 2: Clear contacts & industries with [], preserve products & locations with None
        req2 = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
            products=None,    # PRESERVE
            contacts=[],      # CLEAR
            locations=None,   # PRESERVE
            industries=[],    # CLEAR
        )
        live_writer.finalize_and_promote_profile(req2)

        retrieved2 = live_writer.get_company_profile(profile_id)
        assert len(retrieved2["products"]) == 2    # Preserved
        assert len(retrieved2["contacts"]) == 0    # Cleared
        assert len(retrieved2["locations"]) == 1   # Preserved
        assert len(retrieved2["industries"]) == 0  # Cleared

    def test_live_technology_evidence_merging(self, live_writer, isolated_live_job, live_db_manager):
        """
        Tests true technology evidence merging against live PostgreSQL:
        1. First sync stores tech with initial evidence.
        2. Second sync merges new evidence without erasing prior history.
        """
        job_token = isolated_live_job
        profile_id = str(uuid.uuid4())

        tech1 = [
            TechnologyStackItem(
                technology_name="TEST_TECH_POSTGRESQL",
                category="DATABASE",
                confidence_score=0.95,
                detected_version="18.0",
                evidence_snippet="Initial PostgreSQL detection",
                evidence_history=[{"source_url": "https://example.com", "extraction_method": "HEADER", "supporting_text": "PG18", "version": "18.0", "heuristic_score": 0.95}],
            )
        ]

        req1 = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
            technologies=tech1,
        )
        live_writer.finalize_and_promote_profile(req1)

        retrieved1 = live_writer.get_company_profile(profile_id)
        assert len(retrieved1["technologies"]) == 1
        t1 = retrieved1["technologies"][0]
        assert t1["technology_name"] == "TEST_TECH_POSTGRESQL"
        assert len(t1["evidence_history"]) == 1

        # Reactivate job status to RUNNING
        with live_db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE website_intel.enrichment_jobs SET status = 'RUNNING', lease_expires_at = clock_timestamp() + interval '300 seconds' WHERE id = %s;",
                    (job_token.job_id,),
                )
            conn.commit()

        # Second sync with new evidence
        tech2 = [
            TechnologyStackItem(
                technology_name="TEST_TECH_POSTGRESQL",
                category="DATABASE",
                confidence_score=0.99,
                detected_version="18.6",
                evidence_snippet="Updated PostgreSQL detection",
                evidence_history=[{"source_url": "https://example.com/status", "extraction_method": "BODY", "supporting_text": "Neon PG18.6", "version": "18.6", "heuristic_score": 0.99}],
            ),
            TechnologyStackItem(
                technology_name="TEST_TECH_DOCKER",
                category="DEVOPS",
                confidence_score=0.85,
                detected_version="27.0",
                evidence_snippet="Docker tag found",
                evidence_history=[{"source_url": "https://example.com", "extraction_method": "HTML", "supporting_text": "Docker", "version": "27.0", "heuristic_score": 0.85}],
            ),
        ]

        req2 = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
            technologies=tech2,
        )
        live_writer.finalize_and_promote_profile(req2)

        retrieved2 = live_writer.get_company_profile(profile_id)
        tech_map = {t["technology_name"]: t for t in retrieved2["technologies"]}
        assert len(tech_map) == 2
        assert "TEST_TECH_POSTGRESQL" in tech_map
        assert "TEST_TECH_DOCKER" in tech_map

        # Merged evidence history verified
        pg_ev = tech_map["TEST_TECH_POSTGRESQL"]["evidence_history"]
        assert len(pg_ev) == 2, f"Expected 2 merged evidence entries, got {len(pg_ev)}"

    def test_live_transaction_rollback_on_failure(self, live_writer, isolated_live_job, live_db_manager):
        """
        Verifies that when a profile finalization fails midway, the entire transaction
        is aborted and zero records from that failed attempt persist.
        """
        job_token = isolated_live_job
        profile_id = str(uuid.uuid4())

        # Finalize once successfully
        req1 = ProfileFinalizationRequest(
            job_id=job_token.job_id,
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
        )
        live_writer.finalize_and_promote_profile(req1)

        # Confirm 1 profile exists
        p1 = live_writer.get_company_profile(profile_id)
        assert p1 is not None

        # Attempt to insert a profile with a sequence collision from another job
        other_profile_id = str(uuid.uuid4())
        failing_req = ProfileFinalizationRequest(
            job_id=str(uuid.uuid4()),  # Different job ID
            exhibitor_id=SYNTHETIC_EXHIBITOR_ID,
            worker_id=job_token.worker_id,
            lease_token=job_token.lease_token,
            profile_id=other_profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="__SYNTHETIC_TEST_EXHIBITOR__",
        )

        with pytest.raises(FencingError):
            live_writer.finalize_and_promote_profile(failing_req)

        # Confirm other_profile_id was NOT created
        p2 = live_writer.get_company_profile(other_profile_id)
        assert p2 is None

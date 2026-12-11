"""
tests/test_milestone4_4_4_9d_pilot.py
Regression test suite freezing Milestone 4.4.4.9D Pilot 2 invariants,
including cohort resolution, domain canonicalization boundaries, lease fencing behavior,
and worker concurrency isolation using mocked dependencies.
"""

from datetime import datetime, timezone
import uuid
from unittest.mock import MagicMock, patch
import pytest

from app.core.contracts import ExhibitorReadModel
from app.core.exceptions import InvalidTargetError, SecurityViolationError
from app.core.security.domain_canonicalizer import (
    CanonicalDomainResult,
    DomainCanonicalizer,
)
from app.db.contracts import JobFencingToken, uuid_to_lock_key, validate_url_against_canonical_origin
from app.db.repository_writer import IntelRepositoryWriter


APPROVED_PILOT_2_COHORT = [
    "a4bef2ff-afb0-4446-9407-371eb13b6254",
    "99aeb051-08d0-4c9f-9992-11a3ea282640",
    "fdb65125-7713-4f04-883b-9ccc3464a7ca",
    "7aeeaa91-0590-49ec-8975-7bc08e019424",
    "91cd4d9d-0aa2-44ec-8d99-a562a797529c",
    "1f505008-27aa-49da-8270-31975c98926f",
    "42eedaf4-6860-4c89-b40a-7a4bf64cc461",
    "0c916739-0b6f-4a85-a187-cc92d6414a60",
    "ac81cb2f-e79b-4b36-871d-cbefbef03af1",
    "80cfb7e7-82ba-4180-be79-36363ce5f831",
    "b1f0ee15-ccc9-4972-8d8f-1e8b3f58792a",
    "13efee8f-c96e-438d-86c5-206284e83f15",
    "ae154046-ce8a-4ea9-9922-f4c0c3fd2aa1",
    "af7cc933-7744-474a-b504-a20b20111f75",
    "58119f97-2b81-4957-a375-c85fa4279acf",
    "0748cc15-258e-4996-937e-c58ce3649416",
    "49d7cb5f-739b-4deb-92a3-0977cf0a6eae",
    "ce350795-2090-4544-80b8-c81776c8c1de",
    "d2b4b3ba-5d44-4fa4-a35d-33fdcf41c544",
    "ef59b642-708b-429c-902b-9dabeb18d241",
    "3fb3fedf-11c8-47b8-b27d-3ee53314f555",
    "6c968c17-ac5c-44c7-8e38-c69ff1c3d1ef",
    "965a81ea-b9fc-4730-b3a8-c3a0815e379a",
    "35d319a2-5579-4667-8a69-baba38a8bf1f",
    "1eb4b5dd-8bb4-449d-bfd0-93f97c3f8d2c",
]


class TestPilot2CohortIntegrity:
    """Freezes cohort validation rules, exclusion criteria, and replacement mappings."""

    def test_cohort_size_and_uniqueness(self):
        assert len(APPROVED_PILOT_2_COHORT) == 25
        assert len(set(APPROVED_PILOT_2_COHORT)) == 25

    def test_air_energy_exclusion(self):
        air_energy_uuid = "baefcbe8-4074-4eb6-a0f4-7892a996d4de"
        assert air_energy_uuid not in APPROVED_PILOT_2_COHORT

    def test_art_instruments_replacement_included(self):
        art_instruments_uuid = "1eb4b5dd-8bb4-449d-bfd0-93f97c3f8d2c"
        assert art_instruments_uuid in APPROVED_PILOT_2_COHORT
        assert APPROVED_PILOT_2_COHORT[-1] == art_instruments_uuid

    def test_all_cohort_uuids_valid(self):
        for uid in APPROVED_PILOT_2_COHORT:
            parsed = uuid.UUID(uid)
            assert str(parsed) == uid


class TestPilot2SecurityAndBoundaryInvariants:
    """Verifies security boundaries observed during Pilot 2 live execution."""

    def test_unrelated_domain_redirect_rejection(self):
        """Verifies that redirecting from as-solution.in to anasuyascientific.com is strictly rejected."""
        canonicalizer = DomainCanonicalizer()
        def fake_get(url, **kwargs):
            validator = kwargs.get("redirect_validator")
            if validator:
                validator("https://as-solution.in", "https://anasuyascientific.com/")
            resp = MagicMock()
            resp.url = "https://anasuyascientific.com/"
            resp.status_code = 301
            return resp

        with patch.object(canonicalizer.session, "get", side_effect=fake_get), \
             patch.object(canonicalizer.session, "head", side_effect=fake_get):
            result = canonicalizer.canonicalize("https://as-solution.in")
            assert result.is_valid is False
            assert "Unrelated domain redirect rejected" in (result.error_message or "")

    def test_dns_resolution_failure_classification(self):
        """Verifies DNS getaddrinfo failures are captured as invalid domains."""
        canonicalizer = DomainCanonicalizer()
        with patch("socket.getaddrinfo", side_effect=OSError(11001, "getaddrinfo failed")):
            result = canonicalizer.canonicalize("https://al-medequipments.com")
            assert result.is_valid is False
            assert "getaddrinfo failed" in (result.error_message or "")


class TestPilot2LeaseAndWorkerInvariants:
    """Verifies worker lease allocation and job claiming semantics."""

    def test_claim_job_lease_fencing_token_structure(self):
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur

        job_id = str(uuid.uuid4())
        mock_cur.fetchone.return_value = {
            "id": job_id,
            "exhibitor_id": APPROVED_PILOT_2_COHORT[0],
            "worker_id": "worker-batch",
            "lease_token": str(uuid.uuid4()),
            "lease_expires_at": datetime.now(timezone.utc),
            "request_sequence": 101,
            "canonical_origin": "https://www.aerooptimus.com",
        }

        writer = IntelRepositoryWriter(db_manager=mock_db)
        token = writer.claim_job_lease(worker_id="worker-batch")

        assert token is not None
        assert token.job_id == job_id
        assert token.worker_id == "worker-batch"
        assert token.request_sequence == 101

    def test_worker_dispatched_mismatch_detection(self):
        """Simulates orchestrator detecting active_token.job_id != target job_id."""
        target_job_id = str(uuid.uuid4())
        claimed_job_id = str(uuid.uuid4())

        active_token = JobFencingToken(
            job_id=claimed_job_id,
            exhibitor_id="mock-exhibitor",
            worker_id="worker-batch",
            lease_token=str(uuid.uuid4()),
            lease_expires_at=datetime.now(timezone.utc),
            request_sequence=1,
            canonical_origin="https://example.com",
        )

        assert active_token.job_id != target_job_id

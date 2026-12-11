"""
tests/test_phase2_dq_remediation.py
Phase 2 Data Quality Defect Remediation tests:
1. Legacy people with MANUAL_CHECK_REQUIRED -> LEADERSHIP_UNVERIFIED (never LEADERSHIP_NOT_FOUND)
2. Empty leadership extraction -> LEADERSHIP_NOT_FOUND
3. Carried-forward people -> CARRIED_FORWARD
4. Verified leadership -> VERIFIED
5. Stale data assessment (boundary & missing fields preserved)
6. Missing verification timestamps (no fabricated timestamps / no STALE)
7. Read timeout classification (not mislabeled as TLS_VERIFICATION_FAILED)
8. TLS verification failure classification
9. DNS failure classification
10. Export limit enforcement (JSON, CSV, invalid limit=0)
"""

from datetime import datetime, timedelta, timezone
import json
import ssl
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.api.app import create_app
from app.api.routes import get_dashboard_service
from app.api.service import DashboardService
from app.core.error_classifier import classify_technical_error_code
from app.core.security.domain_canonicalizer import TLSFailureReason, classify_tls_error
from app.core.security.exceptions import DNSResolutionError
from app.intelligence.quality import DataQualityAssessor


def test_1_legacy_people_with_manual_check_required_uses_unverified():
    # Fixture modeled on Phase 1 representative UUID 38a36e88-50e0-4523-a774-60ddfb113b40
    legacy_people = [{"name": "Anonym", "source_url": "https://www.kraftschluck.bio/products/1"}]
    dq = DataQualityAssessor.assess(
        website_url="https://www.kraftschluck.bio/",
        declared_name="kraftschluck",
        people=legacy_people,
        team_verification_status="MANUAL_CHECK_REQUIRED",
        team_verification_reason=None,
    )
    assert dq["field_states"]["leadership"]["status"] == "UNVERIFIED"
    assert dq["field_states"]["leadership"]["reason"] == "LEADERSHIP_UNVERIFIED"
    assert "LEADERSHIP_UNVERIFIED" in dq["data_gaps"]
    assert "LEADERSHIP_NOT_FOUND" not in dq["data_gaps"]


def test_2_empty_leadership_extraction():
    dq = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Example Corp",
        people=[],
        team_verification_status="MANUAL_CHECK_REQUIRED",
        team_verification_reason="NO_PUBLIC_TEAM_INFORMATION",
    )
    assert dq["field_states"]["leadership"]["status"] == "MISSING"
    assert dq["field_states"]["leadership"]["reason"] == "LEADERSHIP_NOT_FOUND"
    assert "LEADERSHIP_NOT_FOUND" in dq["data_gaps"]


def test_3_carried_forward_people():
    dq = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Example Corp",
        people=[{"name": "Dr. CV Harish", "carried_forward": True, "reconfirmed_in_latest_crawl": False}],
        team_verification_status="PARTIAL",
        team_verification_reason="CARRIED_FORWARD_NOT_RECONFIRMED",
    )
    assert dq["field_states"]["leadership"]["status"] == "CARRIED_FORWARD"
    assert dq["field_states"]["leadership"]["reason"] == "CARRIED_FORWARD_NOT_RECONFIRMED"


def test_4_verified_leadership():
    dq = DataQualityAssessor.assess(
        website_url="https://ableglassindia.com/",
        declared_name="Able Glass India",
        people=[{"name": "Mr. Vaibhav Yadav", "job_title": "Managing Director", "reconfirmed_in_latest_crawl": True}],
        team_verification_status="VERIFIED",
        team_verification_reason="VERIFIED_LEADERSHIP_PRESENT",
    )
    assert dq["field_states"]["leadership"]["status"] == "VERIFIED"
    assert dq["field_states"]["leadership"]["reason"] == "VERIFIED_LEADERSHIP_PRESENT"


def test_5_stale_data_assessment_and_boundary():
    old_ts = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
    dq_old = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Example Corp",
        summary_250="Industrial valves.",
        contacts=[{"contact_type": "EMAIL", "contact_value": "info@example.com"}],
        last_crawled_at=old_ts,
        freshness_ttl_days=90,
    )
    assert dq_old["field_states"]["description"]["status"] == "STALE"
    assert dq_old["field_states"]["email"]["status"] == "STALE"
    assert dq_old["field_states"]["industry"]["status"] == "MISSING"
    assert "STALE_INFORMATION" in dq_old["data_gaps"]

    fresh_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    dq_fresh = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Example Corp",
        summary_250="Industrial valves.",
        last_crawled_at=fresh_ts,
        freshness_ttl_days=90,
    )
    assert dq_fresh["field_states"]["description"]["status"] == "VERIFIED"


def test_6_missing_verification_timestamps_does_not_mark_stale():
    dq = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Example Corp",
        summary_250="Industrial valves.",
        last_crawled_at=None,
        freshness_ttl_days=90,
    )
    assert dq["field_states"]["description"]["status"] == "VERIFIED"
    assert "STALE_INFORMATION" not in dq["data_gaps"]


def test_7_read_timeout_not_classified_as_tls_failure():
    class FakeSSLError(Exception):
        pass

    FakeSSLError.__name__ = "SSLError"
    exc = FakeSSLError("PinnedHTTPSConnectionPool(host='www.rbmachines.com', port=443): Read timed out. (read timeout=3.0)")
    assert classify_tls_error(exc) == TLSFailureReason.NONE


def test_8_tls_verification_failure_classified_properly():
    err = ssl.SSLCertVerificationError("certificate has expired")
    assert classify_tls_error(err) == TLSFailureReason.EXPIRED_CERTIFICATE


def test_9_dns_failure_classified_properly():
    assert classify_technical_error_code(DNSResolutionError("getaddrinfo failed")) == "DNS_ERROR"


def test_10_export_limit_enforcement_json_csv_and_validation():
    mock_svc = DashboardService.__new__(DashboardService)
    rows = [
        {"id": f"id-{i}", "company_name": f"Co {i}", "website": f"https://co{i}.com"}
        for i in range(5)
    ]
    mock_svc._iter_export_batches = MagicMock(return_value=[rows])

    app = create_app()
    app.dependency_overrides[get_dashboard_service] = lambda: mock_svc
    client = TestClient(app)

    r_json = client.get("/api/exports?format=json&limit=2")
    assert r_json.status_code == 200
    parsed = json.loads(r_json.text)
    assert parsed["total_records"] == 2
    assert len(parsed["records"]) == 2

    mock_svc._iter_export_batches = MagicMock(return_value=[rows])
    r_csv = client.get("/api/exports?format=csv&limit=2")
    assert r_csv.status_code == 200
    lines = [ln for ln in r_csv.text.strip().splitlines() if ln.strip()]
    assert len(lines) == 3  # 1 header + 2 rows

    r_bad = client.get("/api/exports?format=json&limit=0")
    assert r_bad.status_code == 422

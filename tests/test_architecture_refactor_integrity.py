"""
tests/test_architecture_refactor_integrity.py
Tests for Agent 2 architectural refactoring:
- Stage 1: People carry-forward & provenance on re-enrichment
- Stage 2: DataQualityAssessor field states, gap codes, and completeness vs confidence
- Stage 3: Deterministic CAPTCHA, WAF/anti-bot, HTTP 401/403/429, SSL/DNS/timeout classification
- Stage 4-6: CompanyProfileResponse top-level Agent 3 contract fields
"""

from app.api.schemas import CompanyProfileResponse
from app.core.error_classifier import classify_technical_error_code, detect_access_challenge
from app.core.security.exceptions import DNSResolutionError, HTTPTimeoutError, TooManyRedirectsError
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.quality import DataQualityAssessor


def test_people_carry_forward_on_empty_re_enrichment():
    prior = {
        "people": [{
            "name": "Dr. CV Harish",
            "job_title": "Founder",
            "source_url": "https://kbondpolymers.in/",
            "last_verified_at": "2026-12-10T10:00:00Z",
            "evidence_history": [{"supporting_text": "Organization.founder"}],
        }]
    }
    merged, status, reason, notes = IntelRepositoryWriter._merge_people_for_promotion(
        prior_overview=prior,
        incoming_people=[],
        tv_status="MANUAL_CHECK_REQUIRED",
        tv_reason="NO_PUBLIC_TEAM_INFORMATION",
        tv_notes="No leaders found in latest crawl.",
        now_iso="2026-12-10T12:00:00Z",
    )
    assert len(merged) == 1
    assert merged[0]["name"] == "Dr. CV Harish"
    assert merged[0]["carried_forward"] is True
    assert merged[0]["reconfirmed_in_latest_crawl"] is False
    assert merged[0]["verification_state"] == "CARRIED_FORWARD"
    assert merged[0]["last_verified_at"] == "2026-12-10T10:00:00Z"
    assert status == "PARTIAL"
    assert reason == "CARRIED_FORWARD_NOT_RECONFIRMED"
    assert "Carried forward 1" in (notes or "")


def test_people_partial_merge_preserves_prior_and_marks_new_verified():
    prior = {
        "people": [
            {"name": "Dr. CV Harish", "job_title": "Founder", "source_url": "https://example.com/"},
            {"name": "Anita Deshmukh", "job_title": "CTO", "source_url": "https://example.com/team"},
        ]
    }
    incoming = [
        {"name": "Dr. CV Harish", "job_title": "Founder", "source_url": "https://example.com/"},
        {"name": "Vikram Kulkarni", "job_title": "CEO", "source_url": "https://example.com/about"},
    ]
    merged, status, _reason, _notes = IntelRepositoryWriter._merge_people_for_promotion(
        prior_overview=prior,
        incoming_people=incoming,
        tv_status="VERIFIED",
        tv_reason="VERIFIED_LEADERSHIP_PRESENT",
        tv_notes="Verified 2 leader(s).",
        now_iso="2026-12-10T12:00:00Z",
    )
    by_name = {p["name"]: p for p in merged}
    assert len(by_name) == 3
    assert by_name["Dr. CV Harish"]["carried_forward"] is False
    assert by_name["Dr. CV Harish"]["reconfirmed_in_latest_crawl"] is True
    assert by_name["Dr. CV Harish"]["verification_state"] == "VERIFIED"
    assert by_name["Vikram Kulkarni"]["verification_state"] == "VERIFIED"
    assert by_name["Anita Deshmukh"]["carried_forward"] is True
    assert by_name["Anita Deshmukh"]["reconfirmed_in_latest_crawl"] is False
    assert by_name["Anita Deshmukh"]["verification_state"] == "CARRIED_FORWARD"
    assert status == "VERIFIED"


def test_data_quality_assessor_distinguishes_missing_unavailable_and_carried_forward():
    dq_missing = DataQualityAssessor.assess(
        website_url="https://example.com",
        declared_name="Example Corp",
        summary_250="Industrial equipment manufacturer.",
        contacts=[{"contact_type": "EMAIL", "contact_value": "info@example.com"}],
        people=[{"name": "Dr. CV Harish", "carried_forward": True, "reconfirmed_in_latest_crawl": False}],
        team_verification_status="PARTIAL",
        team_verification_reason="CARRIED_FORWARD_NOT_RECONFIRMED",
    )
    assert dq_missing["field_states"]["leadership"]["status"] == "CARRIED_FORWARD"
    assert dq_missing["field_states"]["industry"]["status"] == "MISSING"
    assert "MISSING_INDUSTRY" in dq_missing["data_gaps"]

    dq_blocked = DataQualityAssessor.assess(
        website_url="https://blocked.example.com",
        declared_name="Blocked Corp",
        technical_issues=[{"code": "CAPTCHA_DETECTED", "url": "https://blocked.example.com/", "description": "Turnstile"}],
        team_verification_status="MANUAL_CHECK_REQUIRED",
        team_verification_reason="RELEVANT_PAGE_UNAVAILABLE",
    )
    assert dq_blocked["profile_status"] == "UNAVAILABLE"
    assert dq_blocked["field_states"]["description"]["status"] == "UNAVAILABLE"
    assert "CAPTCHA_DETECTED" in dq_blocked["manual_review_reasons"]


def test_detect_access_challenge_and_technical_error_codes():
    assert detect_access_challenge(200, '<div class="g-recaptcha"></div>', "https://ex.com")["code"] == "CAPTCHA_DETECTED"
    assert detect_access_challenge(200, '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>', "https://ex.com")["code"] == "CAPTCHA_DETECTED"
    assert detect_access_challenge(403, "<html><title>Attention Required! | Cloudflare</title></html>", "https://ex.com")["code"] == "ANTI_BOT_DETECTED"
    assert detect_access_challenge(401, "Unauthorized", "https://ex.com")["code"] == "HTTP_401"
    assert detect_access_challenge(403, "Forbidden", "https://ex.com")["code"] == "HTTP_403"
    assert detect_access_challenge(429, "Rate limited", "https://ex.com")["code"] == "HTTP_429"
    assert detect_access_challenge(200, "<html><body>Normal company page</body></html>", "https://ex.com") is None

    assert classify_technical_error_code(HTTPTimeoutError("Read timed out")) == "TIMEOUT"
    assert classify_technical_error_code(DNSResolutionError("DNS failed")) == "DNS_ERROR"
    assert classify_technical_error_code(TooManyRedirectsError("Loop")) == "REDIRECT_FAILURE"
    assert classify_technical_error_code(RuntimeError("SSL: CERTIFICATE_VERIFY_FAILED")) == "SSL_ERROR"


def test_company_profile_response_exposes_top_level_agent3_fields():
    model = CompanyProfileResponse(
        id="11111111-1111-4111-8111-111111111111",
        exhibitor_id="22222222-2222-4222-8222-222222222222",
        company_name="Acme Corp",
        team_verification_status="PARTIAL",
        team_verification_reason="CARRIED_FORWARD_NOT_RECONFIRMED",
        team_verification_notes="Carried forward 1 leader.",
        data_quality={"profile_status": "PARTIAL"},
        technical_issues=[{"code": "LOGIN_REQUIRED", "url": "https://acme.com/"}],
        manual_review_reasons=["CARRIED_FORWARD_NOT_RECONFIRMED", "LOGIN_REQUIRED"],
    )
    dumped = model.model_dump(mode="json")
    assert dumped["team_verification_status"] == "PARTIAL"
    assert dumped["team_verification_reason"] == "CARRIED_FORWARD_NOT_RECONFIRMED"
    assert dumped["data_quality"] == {"profile_status": "PARTIAL"}
    assert dumped["technical_issues"][0]["code"] == "LOGIN_REQUIRED"
    assert "LOGIN_REQUIRED" in dumped["manual_review_reasons"]

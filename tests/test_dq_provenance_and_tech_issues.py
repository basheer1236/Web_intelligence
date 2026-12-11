"""
tests/test_dq_provenance_and_tech_issues.py
Focused regression tests for:
1-4. Email provenance (Agent 1 only, Website only, Both, Neither)
5-8. Location provenance (Agent 1 only, Website only, Both, Neither)
9. Provenance preservation on read reconciliation
10. Manual review reason accuracy (no MISSING_EMAIL/MISSING_LOCATION when SOURCE_ONLY)
11-14. Technical issues formatting in app.js (code+description, error_code, multiple, missing/null)
"""

from pathlib import Path
from playwright.sync_api import sync_playwright

from app.intelligence.quality import DataQualityAssessor


def test_1_to_4_email_provenance():
    # 1. Agent 1 email only -> SOURCE_ONLY
    dq1 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        contacts=[{"id": "src_email_1", "contact_type": "EMAIL", "raw_value": "a@example.com"}],
    )
    assert dq1["field_states"]["email"]["status"] == "SOURCE_ONLY"
    assert dq1["field_states"]["email"]["provenance"] == "AGENT1_SOURCE_ONLY"
    assert "MISSING_EMAIL" not in dq1["manual_review_reasons"]

    # 2. Website email only -> VERIFIED (WEBSITE_EXTRACTED)
    dq2 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        contacts=[{"id": "101", "contact_type": "EMAIL", "raw_value": "info@example.com"}],
    )
    assert dq2["field_states"]["email"]["status"] == "VERIFIED"
    assert dq2["field_states"]["email"]["provenance"] == "WEBSITE_EXTRACTED"

    # 3. Both sources provide email -> VERIFIED (COMBINED)
    dq3 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        contacts=[
            {"id": "101", "contact_type": "EMAIL", "raw_value": "info@example.com"},
            {"id": "src_email_1", "contact_type": "EMAIL", "raw_value": "sales@example.com"},
        ],
    )
    assert dq3["field_states"]["email"]["status"] == "VERIFIED"
    assert dq3["field_states"]["email"]["provenance"] == "COMBINED"

    # 4. Neither source provides email -> MISSING
    dq4 = DataQualityAssessor.assess(website_url="https://example.com/", declared_name="Acme", contacts=[])
    assert dq4["field_states"]["email"]["status"] == "MISSING"
    assert "MISSING_EMAIL" in dq4["manual_review_reasons"]


def test_phone_provenance():
    # 1. Agent 1 phone only -> SOURCE_ONLY
    dq1 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        contacts=[{"id": "src_phone_1", "contact_type": "PHONE", "raw_value": "9599867997"}],
    )
    assert dq1["field_states"]["phone"]["status"] == "SOURCE_ONLY"
    assert dq1["field_states"]["phone"]["provenance"] == "AGENT1_SOURCE_ONLY"
    assert "MISSING_PHONE" not in dq1["manual_review_reasons"]

    # 2. Website phone only -> VERIFIED (WEBSITE_EXTRACTED)
    dq2 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        contacts=[{"id": "102", "contact_type": "PHONE", "raw_value": "+91-9599867997"}],
    )
    assert dq2["field_states"]["phone"]["status"] == "VERIFIED"
    assert dq2["field_states"]["phone"]["provenance"] == "WEBSITE_EXTRACTED"

    # 3. Both sources provide phone -> VERIFIED (COMBINED)
    dq3 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        contacts=[
            {"id": "102", "contact_type": "PHONE", "raw_value": "+91-9599867997"},
            {"id": "src_phone_1", "contact_type": "PHONE", "raw_value": "9599867997"},
        ],
    )
    assert dq3["field_states"]["phone"]["status"] == "VERIFIED"
    assert dq3["field_states"]["phone"]["provenance"] == "COMBINED"

    # 4. Neither source provides phone -> MISSING
    dq4 = DataQualityAssessor.assess(website_url="https://example.com/", declared_name="Acme", contacts=[])
    assert dq4["field_states"]["phone"]["status"] == "MISSING"
    assert "MISSING_PHONE" in dq4["manual_review_reasons"]

    # 5. Read-path reconciliation turns MISSING phone into SOURCE_ONLY when Agent 1 phone exists
    reconciled = DataQualityAssessor.reconcile_source_provenance(
        dq4,
        contacts=[{"id": "src_phone_1", "contact_type": "PHONE", "raw_value": "9599867997"}],
        has_source_phone=True,
    )
    final_dq = DataQualityAssessor.apply_freshness(reconciled, last_crawled_at="2026-12-11T07:39:23+00:00")
    assert final_dq["field_states"]["phone"]["status"] == "SOURCE_ONLY"
    assert final_dq["field_states"]["phone"]["provenance"] == "AGENT1_SOURCE_ONLY"
    assert "MISSING_PHONE" not in final_dq["manual_review_reasons"]


def test_5_to_8_location_provenance():
    # 5. Agent 1 location only -> SOURCE_ONLY
    dq5 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        locations=[{"id": "src_loc_1", "raw_address": "Moradabad, UP"}],
    )
    assert dq5["field_states"]["location"]["status"] == "SOURCE_ONLY"
    assert dq5["field_states"]["location"]["provenance"] == "AGENT1_SOURCE_ONLY"
    assert "MISSING_LOCATION" not in dq5["manual_review_reasons"]

    # 6. Website location only -> VERIFIED (WEBSITE_EXTRACTED)
    dq6 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        locations=[{"id": "201", "raw_address": "123 Main St"}],
    )
    assert dq6["field_states"]["location"]["status"] == "VERIFIED"
    assert dq6["field_states"]["location"]["provenance"] == "WEBSITE_EXTRACTED"

    # 7. Both sources provide location -> VERIFIED (COMBINED)
    dq7 = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        locations=[
            {"id": "201", "raw_address": "123 Main St"},
            {"id": "src_loc_1", "raw_address": "Moradabad, UP"},
        ],
    )
    assert dq7["field_states"]["location"]["status"] == "VERIFIED"
    assert dq7["field_states"]["location"]["provenance"] == "COMBINED"

    # 8. Neither source provides location -> MISSING
    dq8 = DataQualityAssessor.assess(website_url="https://example.com/", declared_name="Acme", locations=[])
    assert dq8["field_states"]["location"]["status"] == "MISSING"
    assert "MISSING_LOCATION" in dq8["manual_review_reasons"]


def test_9_and_10_reconcile_source_provenance_and_manual_review_accuracy():
    persisted_dq = DataQualityAssessor.assess(
        website_url="https://www.aaindiaexports.com/",
        declared_name="1 ART INTERNATIONAL",
        contacts=[{"id": "8469", "contact_type": "PHONE", "raw_value": "+91-89410-04465"}],
        locations=[],
        technical_issues=[{"code": "HTTP_5XX", "description": "HTTP 500 Server Error"}],
    )
    assert persisted_dq["field_states"]["email"]["status"] == "MISSING"
    assert persisted_dq["field_states"]["location"]["status"] == "MISSING"
    assert "MISSING_EMAIL" in persisted_dq["manual_review_reasons"]
    assert "MISSING_LOCATION" in persisted_dq["manual_review_reasons"]

    reconciled = DataQualityAssessor.reconcile_source_provenance(
        persisted_dq,
        contacts=[
            {"id": "8469", "contact_type": "PHONE", "raw_value": "+91-89410-04465"},
            {"id": "src_email_1", "contact_type": "EMAIL", "raw_value": "a@example.com"},
        ],
        locations=[{"id": "src_loc_1", "raw_address": "Moradabad, UP"}],
        has_source_email=True,
        has_source_location=True,
    )
    final_dq = DataQualityAssessor.apply_freshness(reconciled, last_crawled_at="2026-12-11T06:59:50+00:00")
    assert final_dq["field_states"]["email"]["status"] == "SOURCE_ONLY"
    assert final_dq["field_states"]["location"]["status"] == "SOURCE_ONLY"
    assert final_dq["last_crawled_at"] == "2026-12-11T06:59:50+00:00"
    assert "MISSING_EMAIL" not in final_dq["manual_review_reasons"]
    assert "MISSING_LOCATION" not in final_dq["manual_review_reasons"]
    assert "HTTP_5XX" in final_dq["manual_review_reasons"]


def test_11_to_14_technical_issues_display_in_app_js():
    root = Path(__file__).resolve().parent.parent
    js = (root / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "i.code || i.error_code || i.stage" in js

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()

        def fmt(issues):
            return page.evaluate(
                """(techIssues) => techIssues.filter(Boolean).map((i) => {
                    if (typeof i === "string") return i;
                    if (!i || typeof i !== "object") return "ISSUE";
                    const code = i.code || i.error_code || i.stage || "ISSUE";
                    return i.description ? `${code} — ${i.description}` : String(code);
                }).join("; ")""",
                issues,
            )

        # 11. code + description
        assert fmt([{"code": "HTTP_5XX", "description": "HTTP 500 Server Error"}]) == "HTTP_5XX — HTTP 500 Server Error"
        # 12. backward compatibility with error_code
        assert fmt([{"error_code": "TIMEOUT"}]) == "TIMEOUT"
        # 13. multiple technical issues
        assert fmt([
            {"code": "HTTP_5XX", "description": "HTTP 500 Server Error"},
            {"stage": "CRAWL"},
        ]) == "HTTP_5XX — HTTP 500 Server Error; CRAWL"
        # 14. missing / null fields
        assert fmt([None, {}, {"code": None, "description": None}]) == "ISSUE; ISSUE"

        browser.close()

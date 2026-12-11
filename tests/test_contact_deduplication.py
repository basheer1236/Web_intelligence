"""
tests/test_contact_deduplication.py
Comprehensive regression suite for Agent 2 contact normalization & deduplication
(ContactExtractor, contact_normalizer, DashboardService, RepositoryWriter, and frontend safeguard).
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
import uuid

from app.api.service import DashboardService
from app.db.contracts import ContactItem
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.extractors.contact_normalizer import (
    canonicalize_email,
    canonicalize_phone_key,
    canonicalize_social_url,
    canonicalize_website,
    website_comparison_key,
)
from app.intelligence.models import PageArtifact


# ==============================================================================
# 1. Email Normalization & Deduplication Tests (Cases 1-5)
# ==============================================================================


def test_email_canonicalization_and_url_decoding():
    assert canonicalize_email("%20info@laptopinstruments.com") == "info@laptopinstruments.com"
    assert canonicalize_email("  INFO@LAPTOPINSTRUMENTS.COM  ") == "info@laptopinstruments.com"
    assert canonicalize_email("mailto:%20Sales@LaptopInstruments.com?subject=Hi") == "sales@laptopinstruments.com"
    # Preserve legitimate Gmail dots and plus-tags without mutating
    assert canonicalize_email("first.last+sales@gmail.com") == "first.last+sales@gmail.com"


def test_extract_deduplicates_encoded_case_and_multipage_emails():
    art1 = PageArtifact(
        requested_url="https://laptopinstruments.com/",
        final_url="https://laptopinstruments.com/",
        http_status=200,
        content_hash="e1",
        anchor_links=[
            ("mailto:%20info@laptopinstruments.com", "Email"),
            ("mailto:sales@laptopinstruments.com", "Sales"),
        ],
    )
    art2 = PageArtifact(
        requested_url="https://laptopinstruments.com/contact",
        final_url="https://laptopinstruments.com/contact",
        http_status=200,
        page_type="contact",
        content_hash="e2",
        clean_body_text="Reach us at INFO@LAPTOPINSTRUMENTS.COM or support@laptopinstruments.com",
    )
    res = ContactExtractor.extract_from_artifacts([art1, art2])
    emails = {e.value: e for e in res.emails}
    assert set(emails.keys()) == {
        "info@laptopinstruments.com",
        "sales@laptopinstruments.com",
        "support@laptopinstruments.com",
    }
    assert len(emails["info@laptopinstruments.com"].source_pages) == 2
    assert len(emails["info@laptopinstruments.com"].evidence) == 2


# ==============================================================================
# 2. Phone Normalization & Deduplication Tests (Cases 6-11)
# ==============================================================================


def test_phone_canonicalization_india_context_vs_conflicting_cc_and_extensions():
    # Case 6 & 7: Indian number with/without +91 and different punctuation
    assert canonicalize_phone_key("+91-93709-17397", country_context="IN") == "919370917397"
    assert canonicalize_phone_key("93709-17397", country_context="IN") == "919370917397"
    assert canonicalize_phone_key("093709 17397", country_context="IN") == "919370917397"

    # Case 8: Conflicting explicit international country codes stay separate
    assert canonicalize_phone_key("+1-9876543210", country_context="IN") == "19876543210"
    assert canonicalize_phone_key("+91-9876543210", country_context="IN") == "919876543210"
    assert canonicalize_phone_key("+1-9876543210") != canonicalize_phone_key("+91-9876543210")

    # Case 9: Distinct extensions remain separate
    assert canonicalize_phone_key("+1-555-123-4567 ext 101") == "15551234567#ext=101"
    assert canonicalize_phone_key("+1-555-123-4567 ext 102") == "15551234567#ext=102"


def test_extract_deduplicates_indian_phone_across_pages_and_preserves_distinct():
    art1 = PageArtifact(
        requested_url="https://unitedfilter.in/",
        final_url="https://unitedfilter.in/",
        http_status=200,
        content_hash="p1",
        anchor_links=[("tel:+91-93709-17397", "Call")],
        clean_body_text="Office: +91 93709 17397",
    )
    art2 = PageArtifact(
        requested_url="https://unitedfilter.in/contact",
        final_url="https://unitedfilter.in/contact",
        http_status=200,
        page_type="contact",
        content_hash="p2",
        clean_body_text="Mobile: 93709-17397, Alternate: 98220-11223",
    )
    res = ContactExtractor.extract_from_artifacts([art1, art2])
    vals = [p.value for p in res.phones]
    assert len(vals) == 2
    assert "+91-93709-17397" in vals
    assert "98220-11223" in vals
    primary = next(p for p in res.phones if p.value == "+91-93709-17397")
    assert len(primary.source_pages) == 2
    assert len(primary.evidence) >= 2


# ==============================================================================
# 3. API Merge & Preview Consistency Tests (Cases 12-15)
# ==============================================================================


def _make_mock_db_manager(source_ex_row, profile_row, contact_rows):
    cur = MagicMock()
    cur.fetchone.side_effect = [source_ex_row, profile_row]
    cur.fetchall.side_effect = [
        [],  # technologies
        contact_rows,  # company_contacts
        [],  # locations
        [],  # industries
        [],  # products
        [],  # crawled_pages
    ]
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    db_mgr = MagicMock()
    db_mgr.connection.return_value.__enter__.return_value = conn
    return db_mgr


def test_dashboard_service_merges_source_contacts_canonically():
    ex_id = str(uuid.uuid4())
    pid = str(uuid.uuid4())
    source_ex = {
        "exhibitor_id": ex_id,
        "company_name": "United Filter Industries Pvt Ltd",
        "source_website": "https://unitedfilter.in",
        "source_category": None,
        "source_address": None,
        "source_city": "Pune",
        "source_state": "MH",
        "source_country": "India",
        "source_phone": "93709-17397",
        "source_email": "Info@UnitedFilter.in",
        "source_description": None,
        "source_booth": "A-1",
        "source_hall": "4",
        "source_products": None,
    }
    profile = {
        "id": pid,
        "exhibitor_id": ex_id,
        "job_id": str(uuid.uuid4()),
        "company_name": "United Filter Industries Pvt Ltd",
        "canonical_origin": "https://unitedfilter.in",
        "final_website_url": "https://unitedfilter.in",
        "declared_name": "United Filter Industries Pvt Ltd",
        "legal_name": "United Filter Industries Pvt Ltd",
        "geographic_scope": "India",
        "completeness_score": 0.9,
        "confidence_score": 0.9,
        "business_overview": {},
        "created_at": None,
    }
    contact_rows = [
        {"id": "1", "contact_type": "PHONE", "raw_value": "+91-93709-17397", "confidence_score": 0.95, "is_verified": True},
        {"id": "2", "contact_type": "EMAIL", "raw_value": "%20info@unitedfilter.in", "confidence_score": 0.95, "is_verified": True},
    ]
    svc = DashboardService(db_manager=_make_mock_db_manager(source_ex, profile, contact_rows))
    dossier = svc.get_company_profile(ex_id)
    assert dossier is not None
    contacts = dossier["contacts"]
    assert len(contacts) == 2
    by_type = {c["contact_type"]: c["raw_value"] for c in contacts}
    assert by_type["PHONE"] == "+91-93709-17397"
    assert by_type["EMAIL"] == "info@unitedfilter.in"


def test_dashboard_service_preserves_genuinely_different_source_contact():
    ex_id = str(uuid.uuid4())
    pid = str(uuid.uuid4())
    source_ex = {
        "exhibitor_id": ex_id,
        "company_name": "Laptop Instruments Pvt Ltd",
        "source_website": "https://laptopinstruments.com",
        "source_category": None,
        "source_address": None,
        "source_city": "Mumbai",
        "source_state": "MH",
        "source_country": "India",
        "source_phone": "98200-00001",
        "source_email": "director@laptopinstruments.com",
        "source_description": None,
        "source_booth": "B-2",
        "source_hall": "1",
        "source_products": None,
    }
    profile = {
        "id": pid,
        "exhibitor_id": ex_id,
        "job_id": str(uuid.uuid4()),
        "company_name": "Laptop Instruments Pvt Ltd",
        "canonical_origin": "https://laptopinstruments.com",
        "final_website_url": "https://laptopinstruments.com",
        "declared_name": "Laptop Instruments Pvt Ltd",
        "legal_name": "Laptop Instruments Pvt Ltd",
        "geographic_scope": "India",
        "completeness_score": 0.9,
        "confidence_score": 0.9,
        "business_overview": {},
        "created_at": None,
    }
    contact_rows = [
        {"id": "1", "contact_type": "EMAIL", "raw_value": "info@laptopinstruments.com", "confidence_score": 0.95, "is_verified": True},
    ]
    svc = DashboardService(db_manager=_make_mock_db_manager(source_ex, profile, contact_rows))
    dossier = svc.get_company_profile(ex_id)
    assert len(dossier["contacts"]) == 3
    vals = {c["raw_value"] for c in dossier["contacts"]}
    assert vals == {"info@laptopinstruments.com", "director@laptopinstruments.com", "98200-00001"}


def test_ad_hoc_preview_deduplicates_contacts(monkeypatch):
    fake_canon = SimpleNamespace(
        is_valid=True,
        canonical_origin="https://laptopinstruments.com",
        apex_domain="laptopinstruments.com",
        final_url="https://laptopinstruments.com",
        error_message=None,
    )
    fake_agent = MagicMock()
    fake_agent.canonicalizer.canonicalize.return_value = fake_canon
    fake_agent.crawler.crawl_company.return_value = SimpleNamespace(artifacts=[], pages_crawled=1)
    monkeypatch.setattr("app.api.service.WebsiteIntelligenceAgent", lambda *a, **kw: fake_agent)

    art1 = PageArtifact(
        requested_url="https://laptopinstruments.com/",
        final_url="https://laptopinstruments.com/",
        http_status=200,
        content_hash="a1",
        anchor_links=[("mailto:%20info@laptopinstruments.com", "Email"), ("tel:+91-93709-17397", "Call")],
    )
    art2 = PageArtifact(
        requested_url="https://laptopinstruments.com/contact",
        final_url="https://laptopinstruments.com/contact",
        http_status=200,
        content_hash="a2",
        clean_body_text="Email: info@laptopinstruments.com Phone: 93709-17397",
    )
    contact_res = ContactExtractor.extract_from_artifacts([art1, art2])
    fake_intel = SimpleNamespace(
        metadata=None,
        technologies=None,
        contacts=contact_res,
        locations=None,
        offerings=None,
    )
    monkeypatch.setattr(
        "app.intelligence.pipeline.BusinessProfilePipeline.run",
        lambda *a, **kw: fake_intel,
    )

    svc = DashboardService(db_manager=MagicMock())
    out = svc.analyze_url("https://laptopinstruments.com")
    assert out["status"] == "COMPLETED"
    ep = [c for c in out["contacts"] if c["contact_type"] in {"EMAIL", "PHONE"}]
    assert len(ep) == 2
    assert {c["raw_value"] for c in ep} == {"info@laptopinstruments.com", "+91-93709-17397"}


# ==============================================================================
# 4. Persistence Deduplication & Idempotency Tests (Cases 16-19)
# ==============================================================================


def test_sync_company_contacts_deduplicates_before_db_upsert_and_merges_evidence():
    writer = IntelRepositoryWriter(db_manager=MagicMock())
    cur = MagicMock()
    cur.fetchall.return_value = []
    pid = str(uuid.uuid4())

    contacts = [
        ContactItem(
            contact_type="EMAIL",
            contact_value="%20info@laptopinstruments.com",
            confidence_score=0.85,
            is_contact_page=False,
            evidence_history=[{"source_url": "https://laptopinstruments.com/"}],
        ),
        ContactItem(
            contact_type="EMAIL",
            contact_value="INFO@laptopinstruments.com",
            confidence_score=0.95,
            is_contact_page=True,
            evidence_history=[{"source_url": "https://laptopinstruments.com/contact"}],
        ),
        ContactItem(
            contact_type="PHONE",
            contact_value="93709-17397",
            confidence_score=0.85,
            evidence_history=[{"source_url": "https://laptopinstruments.com/"}],
        ),
        ContactItem(
            contact_type="PHONE",
            contact_value="+91-93709-17397",
            confidence_score=0.95,
            evidence_history=[{"source_url": "https://laptopinstruments.com/contact"}],
        ),
    ]

    writer._sync_company_contacts(cur, pid, contacts)

    insert_calls = [
        call for call in cur.execute.call_args_list
        if "INSERT INTO website_intel.company_contacts" in call.args[0]
    ]
    assert len(insert_calls) == 2
    values_inserted = {c.args[1][2] for c in insert_calls}
    assert values_inserted == {"info@laptopinstruments.com", "+91-93709-17397"}
    email_call = next(c for c in insert_calls if c.args[1][1] == "EMAIL")
    assert email_call.args[1][4] == 0.95
    assert email_call.args[1][5] is True
    assert "laptopinstruments.com/contact" in email_call.args[1][6]


def test_different_companies_can_retain_shared_contact_number():
    writer = IntelRepositoryWriter(db_manager=MagicMock())
    cur = MagicMock()
    cur.fetchall.return_value = []
    shared_phone = [ContactItem(contact_type="PHONE", contact_value="+91-22-22001234", confidence_score=0.9)]
    p1, p2 = str(uuid.uuid4()), str(uuid.uuid4())
    writer._sync_company_contacts(cur, p1, shared_phone)
    writer._sync_company_contacts(cur, p2, shared_phone)
    insert_calls = [
        call for call in cur.execute.call_args_list
        if "INSERT INTO website_intel.company_contacts" in call.args[0]
    ]
    assert len(insert_calls) == 2
    assert {c.args[1][0] for c in insert_calls} == {p1, p2}


# ==============================================================================
# 5. Social, Website & Frontend Safeguard Tests (Cases 20-21 + JS)
# ==============================================================================


def test_social_and_website_canonicalization_preserves_distinct_resources():
    s1 = canonicalize_social_url("https://www.linkedin.com/company/Acme-Corp/?trk=public_profile")
    s2 = canonicalize_social_url("https://linkedin.com/company/acme-corp/")
    assert s1 is not None and s2 is not None
    assert s1[1] == s2[1] == "https://www.linkedin.com/company/acme-corp"

    assert canonicalize_website("HTTP://Example.COM/products/?utm_source=chatgpt.com") == "http://example.com/products"
    assert website_comparison_key("http://www.example.com/about/") == website_comparison_key("https://example.com/about")
    assert website_comparison_key("https://example.com/about") != website_comparison_key("https://example.com/contact")


def test_frontend_js_contains_defensive_contact_dedup_safeguard():
    js_path = Path(r"C:\Users\RDGCC\website-intelligence-agent\app\static\js\app.js")
    js_text = js_path.read_text(encoding="utf-8")
    assert "canonicalContactDisplayKey" in js_text
    assert "dedupedContacts" in js_text
    assert "navigator.clipboard.writeText" in js_text


def test_indian_plus91_numbers_not_resliced_as_nanp_plus1():
    art = PageArtifact(
        requested_url="https://www.kishorexports.com/contact-us/",
        final_url="https://www.kishorexports.com/contact-us/",
        http_status=200,
        content_hash="kishor1",
        clean_body_text="282007 ( INDIA ) Ph. No. : +91 562-3005000 Mobile : +91 9719192233 Fax : +91 562 4049988",
    )
    res = ContactExtractor.extract_from_artifacts([art])
    phones = {p.value: p.phone_type for p in res.phones}
    assert phones == {
        "+91-5623-005000": "office",
        "+91-5624-049988": "office",
        "+91-97191-92233": "mobile",
    }
    assert not any(v.startswith("+1-") for v in phones)


def test_bare_10digit_indian_numbers_with_country_context_not_nanp():
    art = PageArtifact(
        requested_url="https://www.2scollection.com/contact",
        final_url="https://www.2scollection.com/contact",
        http_status=200,
        content_hash="2s1",
        clean_body_text="Tel: +91-93687-47717, Mob: 88810-47717, Landline: 591-241-0109",
    )
    res = ContactExtractor.extract_from_artifacts([art])
    phones = {p.value: p.phone_type for p in res.phones}
    assert phones.get("+91-93687-47717") == "mobile"
    assert phones.get("88810-47717") == "mobile"
    assert "+1-591-241-0109" not in phones
    assert not any(v.startswith("+1-") for v in phones)

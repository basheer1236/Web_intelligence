"""
tests/test_phase11_2_intelligence_improvements.py
Comprehensive unit & integration tests for Phase 11.2 deterministic business intelligence improvements:
- Step 1: Company description fallback hierarchy & boilerplate rejection
- Step 2: OfferingExtractor headings, lists, product/service pages, & expanded prose
- Step 3: Industry taxonomy expansion, multi-signal inputs, Agent 1 category, & cutting boards fix
- Step 4: DashboardService & UI industry visibility
- Step 5: Google Analytics (UA) vs Google Analytics 4 (G-) disambiguation
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import pathlib
from unittest.mock import MagicMock
import uuid

import pytest

from app.api.service import DashboardService
from app.intelligence.extractors.offering_extractor import OfferingExtractor
from app.intelligence.extractors.technology_extractor import TechnologyExtractor
from app.intelligence.models import (
    ExtractedProduct,
    ExtractedService,
    IndustryClassificationType,
    PageArtifact,
)
from app.intelligence.pipeline import BusinessProfilePipeline

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _artifact(
    url: str = "https://example.com/",
    page_type: str = "home",
    title: str = "Example Corp",
    meta_tags: dict = None,
    headings: list = None,
    clean_body_text: str = "",
    json_ld_blocks: list = None,
    script_sources: list = None,
    crawl_depth: int = 0,
) -> PageArtifact:
    return PageArtifact(
        requested_url=url,
        final_url=url,
        http_status=200,
        crawl_depth=crawl_depth,
        page_type=page_type,
        content_hash="abc123",
        title=title,
        meta_tags=meta_tags or {},
        headings=headings or [],
        clean_body_text=clean_body_text,
        json_ld_blocks=json_ld_blocks or [],
        script_sources=script_sources or [],
    )


# ============================================================================
# Step 1 — Company Description Extraction
# ============================================================================

def test_description_prefers_metadata_over_body_text():
    art = _artifact(
        meta_tags={"description": "Official meta description for MedWorks Imaging Systems."},
        clean_body_text="We build medical imaging devices and diagnostic equipment for hospitals worldwide.",
    )
    res = BusinessProfilePipeline.run_from_artifacts([art], "MedWorks")
    assert res.company_profile.business_overview.value == "Official meta description for MedWorks Imaging Systems."


def test_description_homepage_paragraph_fallback_rejects_cookie_and_nav():
    body = (
        "Home | Products | About Us | Contact Us\n"
        "We use cookies to improve your browsing experience and accept all GDPR consent.\n"
        "MedWorks Imaging Pvt Ltd designs and manufactures digital X-ray systems and mobile radiology units for hospitals.\n"
        "MedWorks Imaging Pvt Ltd designs and manufactures digital X-ray systems and mobile radiology units for hospitals.\n"
    )
    art = _artifact(page_type="home", clean_body_text=body)
    res = BusinessProfilePipeline.run_from_artifacts([art], "MedWorks Imaging")
    ov = res.company_profile.business_overview
    assert ov is not None
    assert "digital X-ray systems" in ov.value
    assert "cookies" not in ov.value.lower()
    assert len(ov.value) <= 250


def test_description_about_page_fallback_and_truncation():
    long_para = (
        "Alpha Precision Engineering has been delivering high-accuracy CNC machined aerospace components, "
        "industrial hydraulic valves, custom automated assembly fixtures, andISO-certified quality testing "
        "services across India, Europe, and North America for over twenty-five years."
    )
    home = _artifact(url="https://alpha.example.com/", page_type="home", clean_body_text="Welcome to our website.")
    about = _artifact(url="https://alpha.example.com/about-us", page_type="about", clean_body_text=long_para, crawl_depth=1)
    res = BusinessProfilePipeline.run_from_artifacts([home, about], "Alpha Precision")
    ov = res.company_profile.business_overview
    assert ov is not None
    assert "Alpha Precision Engineering" in ov.value
    assert len(ov.value) <= 250


def test_description_empty_when_only_boilerplate():
    art = _artifact(clean_body_text="All rights reserved. Privacy policy. Follow us. Coming soon.")
    res = BusinessProfilePipeline.run_from_artifacts([art], "Blank Corp")
    assert res.company_profile.business_overview is None


# ============================================================================
# Step 2 — Product & Service Extraction
# ============================================================================

def test_offering_extractor_headings_lists_and_noise_rejection():
    prod_page = _artifact(
        url="https://med-works.in/products",
        page_type="product",
        headings=["Home", "About Us", "Our Products", "AIRSTAR-PLUS X-Ray", "AIRSTAR-DR Mobile", "Read More"],
        clean_body_text=(
            "Our Products:\n"
            "- Fixed Digital Radiography\n"
            "- Portable Dental X-Ray\n"
            "- Privacy Policy\n"
            "We offer installation services and preventive maintenance for all radiology units."
        ),
    )
    offerings = OfferingExtractor.extract_from_artifacts([prod_page], "Med Works")
    names = {o.name for o in offerings}
    assert "AIRSTAR-PLUS X-Ray" in names
    assert "AIRSTAR-DR Mobile" in names
    assert "Fixed Digital Radiography" in names
    assert "Portable Dental X-Ray" in names
    assert "Home" not in names
    assert "About Us" not in names
    assert "Read More" not in names
    assert "Privacy Policy" not in names


def test_offering_extractor_dedup_across_pages_and_disallowed_page_types():
    p1 = _artifact(url="https://ex.com/products", page_type="product", headings=["Titan Pump 500"])
    p2 = _artifact(url="https://ex.com/catalog", page_type="product", headings=["Titan Pump 500"])
    blog = _artifact(url="https://ex.com/blog/news", page_type="blog", headings=["Blog Post Title"])
    offerings = OfferingExtractor.extract_from_artifacts([p1, p2, blog], "Ex Corp")
    names = [o.name for o in offerings]
    assert names.count("Titan Pump 500") == 1
    assert "Blog Post Title" not in names


def test_offering_extractor_json_ld_preserved():
    art = _artifact(
        url="https://ex.com/",
        json_ld_blocks=[
            {"@type": "Organization", "name": "Acme Corp"},
            {"@type": "Product", "name": "Acme Sensor X1", "brand": "Acme Corp"},
        ],
    )
    offerings = OfferingExtractor.extract_from_artifacts([art], "Acme Corp")
    assert any(o.name == "Acme Sensor X1" and isinstance(o, ExtractedProduct) for o in offerings)


# ============================================================================
# Step 3 — Industry Classification
# ============================================================================

def test_industry_classifier_cutting_boards_not_industrial_manufacturing():
    art = _artifact(
        url="https://hale-wood.com/",
        meta_tags={"description": "Hand-finished teak cutting boards, serving boards, and wooden kitchenware."},
        headings=["Cutting Boards", "Kitchen Cookware & Tableware"],
        clean_body_text="We craft teak cutting boards, bowls, and tableware for home kitchens.",
    )
    res = BusinessProfilePipeline.run_from_artifacts([art], "Ha Le Company")
    ind_names = [i.vertical_name for i in res.company_profile.operational_industries]
    assert "Industrial Manufacturing & Machinery" not in ind_names
    assert "Home & Consumer Goods" in ind_names


@pytest.mark.parametrize(
    "text,expected_vertical",
    [
        ("Organic food, dairy beverages, bakery snacks, and specialty coffee.", "Food & Beverage"),
        ("Agricultural seeds, irrigation systems, crop fertilizers, and farming.", "Agriculture & Agribusiness"),
        ("Corrugated cartons, blister pack pouches, bottles, and packaging materials.", "Packaging & Materials"),
        ("Specialty chemicals, pharmaceutical APIs, solvents, and polymer formulations.", "Chemicals & Pharmaceuticals"),
        ("Freight forwarding, cold chain logistics, warehousing, and cargo shipping.", "Logistics & Transportation"),
        ("Concrete building materials, steel infrastructure, roofing, and HVAC.", "Construction & Building Materials"),
        ("Online store marketplace for wholesale merchandise and consumer retail.", "Retail & E-Commerce"),
        ("Management consulting, tax advisory, audit, and HR staffing services.", "Professional & Business Consulting"),
    ],
)
def test_industry_classifier_new_verticals(text, expected_vertical):
    art = _artifact(clean_body_text=text, meta_tags={"description": text})
    res = BusinessProfilePipeline.run_from_artifacts([art], "Test Corp")
    ind_names = [i.vertical_name for i in res.company_profile.operational_industries]
    assert expected_vertical in ind_names


def test_industry_classifier_agent1_category_supporting_signal_and_no_evidence():
    # Single weak Agent 1 category alone without corroboration should not force false classification,
    # while corroborated website + Agent 1 category succeeds.
    blank_art = _artifact(clean_body_text="Welcome.")
    res_blank = BusinessProfilePipeline.run_from_artifacts([blank_art], "Blank Co", master_category="General")
    assert res_blank.company_profile.operational_industries == []

    med_art = _artifact(clean_body_text="Diagnostic clinical imaging equipment for hospital patient care.")
    res_med = BusinessProfilePipeline.run_from_artifacts([med_art], "Med Co", master_category="Healthcare & Medical")
    assert res_med.company_profile.operational_industries[0].vertical_name == "Healthcare & Medical Technology"
    assert res_med.company_profile.operational_industries[0].classification_type == IndustryClassificationType.PRIMARY


# ============================================================================
# Step 4 — DashboardService & UI Industry Visibility
# ============================================================================

def test_dashboard_service_returns_deduped_industries_and_ui_renders():
    eid = str(uuid.uuid4())
    pid = str(uuid.uuid4())
    jid = str(uuid.uuid4())
    fake_cur = MagicMock()
    fake_cur.fetchone.side_effect = [
        {
            "exhibitor_id": eid,
            "company_name": "MedWorks",
            "source_website": "https://med-works.in",
            "source_category": "Medical",
            "source_address": None,
            "source_city": "Chennai",
            "source_state": "TN",
            "source_country": "India",
            "source_phone": None,
            "source_email": None,
            "source_description": None,
            "source_booth": None,
            "source_hall": None,
            "source_products": None,
        },
        {
            "id": pid,
            "exhibitor_id": eid,
            "job_id": jid,
            "company_name": "MedWorks",
            "canonical_origin": "https://med-works.in",
            "final_website_url": "https://med-works.in",
            "declared_name": "MedWorks",
            "legal_name": "MedWorks Pvt Ltd",
            "geographic_scope": "India",
            "completeness_score": 0.9,
            "confidence_score": 0.9,
            "business_overview": json.dumps({"summary_250": "Medical imaging systems."}),
            "created_at": datetime.now(timezone.utc),
        },
    ]
    fake_cur.fetchall.side_effect = [
        [],  # technologies
        [],  # contacts
        [],  # locations
        [],  # products
        [
            {"id": "1", "vertical_id": "V02", "vertical_name": "Healthcare & Medical Technology", "classification_type": "PRIMARY", "is_primary": True, "confidence_score": 0.9, "evidence_history": []},
            {"id": "2", "vertical_id": "V02", "vertical_name": "Healthcare & Medical Technology", "classification_type": "PRIMARY", "is_primary": True, "confidence_score": 0.9, "evidence_history": []},
            {"id": "3", "vertical_id": "V03", "vertical_name": "Industrial Manufacturing & Machinery", "classification_type": "SECONDARY", "is_primary": False, "confidence_score": 0.72, "evidence_history": []},
        ],  # industries
        [],  # crawled_pages
    ]
    fake_conn = MagicMock()
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur

    @contextmanager
    def _conn_ctx(_role):
        yield fake_conn

    fake_db = MagicMock()
    fake_db.connection.side_effect = _conn_ctx
    svc = DashboardService(db_manager=fake_db)
    prof = svc.get_company_profile(eid)

    assert len(prof["industries"]) == 2
    assert prof["industries"][0]["vertical_name"] == "Healthcare & Medical Technology"
    assert prof["industries"][1]["classification_type"] == "SECONDARY"

    js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "dossier-industries-badges" in js
    assert "profile.industries" in js


# ============================================================================
# Step 5 — Google Analytics vs GA4 Disambiguation
# ============================================================================

def test_ga4_only_does_not_trigger_universal_analytics():
    art = _artifact(script_sources=["https://www.googletagmanager.com/gtag/js?id=G-ABC1234567"])
    techs = TechnologyExtractor.extract_from_artifacts([art]).technologies
    names = [t.name for t in techs]
    assert "Google Analytics 4" in names
    assert "Google Analytics" not in names


def test_ua_only_triggers_google_analytics_not_ga4():
    art = _artifact(script_sources=["https://www.googletagmanager.com/gtag/js?id=UA-123456-1"])
    techs = TechnologyExtractor.extract_from_artifacts([art]).technologies
    names = [t.name for t in techs]
    assert "Google Analytics" in names
    assert "Google Analytics 4" not in names


def test_dual_ua_and_ga4_both_detected_without_duplicates():
    art = _artifact(
        script_sources=[
            "https://www.google-analytics.com/analytics.js",
            "https://www.googletagmanager.com/gtag/js?id=G-XYZ9876543",
            "https://www.googletagmanager.com/gtag/js?id=G-XYZ9876543",
        ]
    )
    techs = TechnologyExtractor.extract_from_artifacts([art]).technologies
    names = [t.name for t in techs]
    assert names.count("Google Analytics") == 1
    assert names.count("Google Analytics 4") == 1

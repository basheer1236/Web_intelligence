"""
tests/test_universal_company_extraction.py
Focused regression tests for the Universal Company Intelligence Extraction Engine:
- Placeholder/navigational description rejection & content quality assessment
- Cross-page footer/navigation boilerplate filtering
- Anchor-text + path URLFrontier prioritization
- Industry classification gating (no false Logistics from footer 'Shipping & Returns')
- Indian industrial & hyphenated City-PINCODE address extraction
- Universal multi-page factual evidence extraction & conflict preservation
"""

from app.crawler.models import CrawlJobSummary
from app.crawler.url_frontier import URLFrontier
from app.intelligence.extractors.content_quality import (
    assess_text_quality,
    find_repeated_chrome_lines,
    is_placeholder_or_nav_description,
    strip_boilerplate_text,
)
from app.intelligence.extractors.location_extractor import LocationExtractor
from app.intelligence.extractors.universal_company_extractor import UniversalCompanyExtractor
from app.intelligence.models import PageArtifact
from app.intelligence.pipeline import BusinessProfilePipeline


def test_content_quality_rejects_placeholder_and_nav_stubs():
    assert is_placeholder_or_nav_description("About of AKRITI GLOBAL", company_name="AKRITI GLOBAL") is True
    assert is_placeholder_or_nav_description("Home | Acme Exports", company_name="Acme Exports") is True
    assert is_placeholder_or_nav_description("Welcome to our website") is True

    short_fact = "Founded in 1996, Acme Exports manufactures precision brass hardware."
    assert is_placeholder_or_nav_description(short_fact, company_name="Acme Exports") is False
    qa = assess_text_quality(short_fact, company_name="Acme Exports")
    assert qa.is_acceptable is True
    assert qa.has_business_facts is True


def test_boilerplate_and_repeated_chrome_filtering():
    footer = "Customer Service\nShipping & Returns\nStore Policy\nPayment Methods\nFAQ"
    pages = [
        f"Home\n{footer}\nWe design handmade leather bags.",
        f"About\n{footer}\nFounded in 1996, we manufacture and export scarves and home decor.",
        f"Contact\n{footer}\nReach us in Greater Noida.",
    ]
    rep = find_repeated_chrome_lines(pages, min_pages=3)
    assert "customer service" in rep
    assert "shipping & returns" in rep

    cleaned = strip_boilerplate_text(pages[1], repeated_lines=rep)
    assert "Founded in 1996, we manufacture and export scarves and home decor." in cleaned
    assert "Shipping & Returns" not in cleaned


def test_url_frontier_prioritizes_anchor_text_and_capabilities():
    frontier = URLFrontier("https://example.com", max_depth=2)
    frontier.enqueue("https://example.com/page-99", depth=1, anchor_text="Our Story")
    frontier.enqueue("https://example.com/catalog/item-1", depth=1, anchor_text="Item 1")
    frontier.enqueue("https://example.com/certifications", depth=1, anchor_text="Quality Standards")

    first = frontier.dequeue()
    second = frontier.dequeue()
    third = frontier.dequeue()
    assert first[0] == "https://example.com/page-99"
    assert second[0] == "https://example.com/certifications"
    assert third[0] == "https://example.com/catalog/item-1"


def test_overview_skips_stub_meta_and_footer_shipping_does_not_trigger_logistics():
    footer = "Customer Service Shipping & Returns Store Policy Payment Methods FAQ"
    artifacts = [
        PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            page_type="home",
            crawl_depth=0,
            content_hash="h1",
            title="Home | Sample Craft",
            clean_body_text=f"Sample Craft Home Décor Scarf Bags Textile\n{footer}",
        ),
        PageArtifact(
            requested_url="https://example.com/about",
            final_url="https://example.com/about",
            http_status=200,
            page_type="about",
            crawl_depth=1,
            content_hash="h2",
            title="About | Sample Craft",
            meta_tags={"description": "About of Sample Craft"},
            clean_body_text=(
                "Our Story\n"
                "Founded in 1996, Sample Craft is a Scarf, Bags and Home Décor manufacturer and exporter "
                "with a team of 50 plus artisans in Uttar Pradesh.\n"
                f"{footer}"
            ),
        ),
        PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            page_type="contact",
            crawl_depth=1,
            content_hash="h3",
            title="Contact | Sample Craft",
            clean_body_text=(
                "Established in the year 1996 at D-11/35 Kasna site-5 Greater Noida-201308, Uttar Pradesh, India.\n"
                f"{footer}"
            ),
        ),
    ]

    crawl = CrawlJobSummary(
        exhibitor_id="ex-sample-1",
        target_url="https://example.com/",
        canonical_origin="https://example.com",
        final_landing_url="https://example.com/",
        artifacts=artifacts,
    )
    res = BusinessProfilePipeline.run(crawl, master_exhibitor_name="Sample Craft")
    cp = res.business_profile.company_profile
    overview_val = cp.business_overview.value
    assert "About of Sample Craft" not in overview_val
    assert "Founded in 1996" in overview_val

    ind_names = [i.vertical_name for i in cp.operational_industries]
    assert "Logistics & Transportation" not in ind_names
    assert "Home & Consumer Goods" in ind_names

    ev = cp.company_evidence
    assert ev is not None
    assert any(x["value"] == "Established 1996" for x in ev["history_evidence"])
    assert {"manufacturer", "exporter"}.issubset({x["value"] for x in ev["business_model_evidence"]})


def test_location_extractor_supports_indian_industrial_hyphenated_pincode():
    art = PageArtifact(
        requested_url="https://example.com/contact",
        final_url="https://example.com/contact",
        http_status=200,
        page_type="contact",
        content_hash="loc1",
        clean_body_text=(
            "Established in the year 1996 as a Proprietor based firm at "
            "D-11/35 Kasna site-5 Greater Noida-201308, Uttar Pradesh, India."
        ),
    )
    loc_res = LocationExtractor.extract_from_artifacts([art])
    assert len(loc_res.locations) == 1
    loc = loc_res.locations[0]
    assert loc.postal_code.value == "201308"
    assert loc.locality.value == "Greater Noida"
    assert loc.region.value == "Uttar Pradesh"
    assert loc.country.value == "India"


def test_universal_extractor_preserves_conflicting_history_without_overwriting():
    artifacts = [
        PageArtifact(
            requested_url="https://example.com/about",
            final_url="https://example.com/about",
            http_status=200,
            page_type="about",
            content_hash="c1",
            title="About",
            clean_body_text="Founded in 1996, we manufacture ISO 9001 certified industrial valves and export worldwide.",
        ),
        PageArtifact(
            requested_url="https://example.com/company",
            final_url="https://example.com/company",
            http_status=200,
            page_type="about",
            content_hash="c2",
            title="Company",
            clean_body_text="Established in 1998 with an in-house R&D center and modern warehouse facility.",
        ),
    ]
    bundle = UniversalCompanyExtractor.extract_evidence_bundle(artifacts, company_name="Test Valves")
    years = {x["value"] for x in bundle["history_evidence"]}
    assert years == {"Established 1996", "Established 1998"}
    assert len(bundle["conflicts"]) == 1
    assert bundle["conflicts"][0]["reason"] == "CONFLICTING_ESTABLISHMENT_YEAR"
    assert any(x["value"] == "ISO 9001" for x in bundle["certification_evidence"])

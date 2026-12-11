"""
tests/test_phase14_multipage_leadership.py
Comprehensive Phase 14 tests for:
1. Multi-page URLFrontier prioritization & DeterministicPageClassifier categories
2. Leadership & people extraction (HTML + JSON-LD, seniority, current/former, card-scoped contacts, dedup, false positives)
3. Per-page Playwright fallback evaluation & bounded JS navigation discovery
4. ContactExtractor integration & JSONB persistence compatibility
"""

from app.crawler.classifier import DeterministicPageClassifier
from app.crawler.playwright_renderer import (
    evaluate_http_extraction_quality,
    should_discover_js_navigation,
)
from app.crawler.url_frontier import URLFrontier
from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.extractors.leadership_extractor import (
    classify_leadership_role,
    consolidate_people,
    detect_current_status,
    extract_people_from_html_artifact,
    extract_people_from_json_ld,
)
from app.intelligence.models import PageArtifact


def _make_artifact(
    url: str,
    page_type: str = "other",
    clean_body_text: str = "",
    headings=None,
    anchor_links=None,
    script_sources=None,
    json_ld_blocks=None,
    structured_sections=None,
    parser_diagnostics=None,
    crawl_depth: int = 1,
    http_status: int = 200,
) -> PageArtifact:
    return PageArtifact(
        requested_url=url,
        final_url=url,
        http_status=http_status,
        crawl_depth=crawl_depth,
        page_type=page_type,
        content_hash="abc123",
        title="Test Page",
        headings=headings or [],
        clean_body_text=clean_body_text,
        anchor_links=anchor_links or [],
        script_sources=script_sources or [],
        json_ld_blocks=json_ld_blocks or [],
        structured_sections=structured_sections or {},
        parser_diagnostics=parser_diagnostics or {},
    )


# ============================================================================
# 1. URLFrontier & PageClassifier Tests
# ============================================================================

def test_url_frontier_three_tier_prioritization():
    frontier = URLFrontier("https://example.com")
    frontier.enqueue("https://example.com/blog/post-1", depth=1)
    frontier.enqueue("https://example.com/products/widget", depth=1)
    frontier.enqueue("https://example.com/leadership", depth=1)
    frontier.enqueue("https://example.com/board-of-directors", depth=1)
    frontier.enqueue("https://example.com/contact-us", depth=1)
    frontier.enqueue("https://example.com/locations", depth=1)

    popped = []
    while not frontier.is_empty():
        item = frontier.dequeue()
        if item:
            popped.append(item[0])

    # Tier 1 (leadership, board, contact, locations) must come before Tier 2 (products) and Tier 3 (blog)
    assert popped.index("https://example.com/leadership") < popped.index("https://example.com/products/widget")
    assert popped.index("https://example.com/board-of-directors") < popped.index("https://example.com/products/widget")
    assert popped.index("https://example.com/contact-us") < popped.index("https://example.com/products/widget")
    assert popped.index("https://example.com/locations") < popped.index("https://example.com/products/widget")
    assert popped.index("https://example.com/products/widget") < popped.index("https://example.com/blog/post-1")


def test_page_classifier_new_categories():
    assert DeterministicPageClassifier.classify("https://example.com/board-of-directors").category == "board"
    assert DeterministicPageClassifier.classify("https://example.com/management").category == "management"
    assert DeterministicPageClassifier.classify("https://example.com/branches").category == "locations"
    assert DeterministicPageClassifier.classify("https://example.com/our-technology").category == "technology"
    assert DeterministicPageClassifier.classify("https://example.com/industries-served").category == "industry"


# ============================================================================
# 2. Leadership & People Extraction Tests
# ============================================================================

def test_role_classification_and_seniority():
    norm, cat, dept, lvl, prio = classify_leadership_role("Co-Founder & Managing Director")
    assert cat == "Founder"
    assert lvl == "Founder / Owner"
    assert prio == 1

    norm2, cat2, dept2, lvl2, prio2 = classify_leadership_role("Chief Financial Officer")
    assert cat2 == "Executive"
    assert dept2 == "Finance"
    assert lvl2 == "C-Suite"
    assert prio2 == 4

    norm3, cat3, dept3, lvl3, prio3 = classify_leadership_role("Independent Non-Executive Director")
    assert cat3 == "Board"
    assert lvl3 == "Chairperson / Board"
    assert prio3 == 2

    norm4, cat4, dept4, lvl4, prio4 = classify_leadership_role("VP of Engineering")
    assert cat4 == "Management"
    assert dept4 == "Engineering"
    assert prio4 == 5


def test_current_vs_former_status_detection():
    assert detect_current_status("Former CEO and Co-Founder", "", "leadership") == "FORMER"
    assert detect_current_status("Ex-Director of Operations", "", "leadership") == "FORMER"
    assert detect_current_status("Chief Executive Officer (2018 - Present)", "", "leadership") == "CURRENT"


def test_html_leadership_cards_with_scoped_contacts_and_false_positive_rejection():
    art = _make_artifact(
        url="https://acme-med.com/leadership",
        page_type="leadership",
        clean_body_text=(
            "Dr. Rajesh Sharma\n"
            "Founder & Managing Director\n"
            "rajesh@acme-med.com | +91-98201-11223 | https://www.linkedin.com/in/rajesh-sharma\n\n"
            "Anita Deshmukh\n"
            "Chief Technology Officer\n"
            "anita@acme-med.com | https://linkedin.com/in/anita-deshmukh\n\n"
            "Contact Us\n"
            "Read More\n"
            "info@acme-med.com\n\n"
            "Acme Medical Pvt Ltd\n"
            "Director\n"
        ),
    )
    extracted = extract_people_from_html_artifact(art, "https://acme-med.com/leadership")
    names = [p.name for p in extracted]
    assert "Dr. Rajesh Sharma" in names
    assert "Anita Deshmukh" in names
    assert "Contact Us" not in names
    assert "Acme Medical Pvt Ltd" not in names

    rajesh = next(p for p in extracted if p.name == "Dr. Rajesh Sharma")
    anita = next(p for p in extracted if p.name == "Anita Deshmukh")
    assert rajesh.email == "rajesh@acme-med.com"
    assert rajesh.phone == "+91-98201-11223"
    assert rajesh.linkedin_url is not None and "rajesh-sharma" in rajesh.linkedin_url
    assert rajesh.seniority_priority == 1
    assert anita.email == "anita@acme-med.com"
    assert anita.phone is None
    assert anita.department == "Technology"


def test_cross_page_people_deduplication_and_consolidation():
    art_about = _make_artifact(
        url="https://acme-med.com/about",
        page_type="about",
        json_ld_blocks=[
            {
                "@type": "Organization",
                "founder": {"@type": "Person", "name": "Priya Nair", "jobTitle": "Founder"},
            }
        ],
    )
    art_team = _make_artifact(
        url="https://acme-med.com/team",
        page_type="team",
        clean_body_text=(
            "Priya Nair\n"
            "Chief Executive Officer\n"
            "priya@acme-med.com | https://www.linkedin.com/in/priya-nair\n"
        ),
    )
    res = ContactExtractor.extract_from_artifacts([art_about, art_team])
    assert len(res.people) == 1
    priya = res.people[0]
    assert priya.name == "Priya Nair"
    assert priya.email == "priya@acme-med.com"
    assert priya.linkedin_url is not None and "priya-nair" in priya.linkedin_url
    assert "https://acme-med.com/about" in priya.source_urls
    assert "https://acme-med.com/team" in priya.source_urls
    assert priya.job_title in ("Founder", "Chief Executive Officer")
    assert len(priya.additional_titles) >= 1


# ============================================================================
# 3. Per-Page Playwright Fallback & JS Navigation Discovery Tests
# ============================================================================

def test_per_page_playwright_fallback_rich_home_sparse_team():
    home_art = _make_artifact(
        url="https://example.com/",
        page_type="home",
        crawl_depth=0,
        headings=["Welcome to Example Corp"],
        clean_body_text="Example Corp is a leading manufacturer of medical diagnostic equipment. " * 10,
        script_sources=["https://example.com/app.js", "https://example.com/vendor.js"],
    )
    team_art = _make_artifact(
        url="https://example.com/team",
        page_type="team",
        crawl_depth=1,
        headings=[],
        clean_body_text="",
        script_sources=["https://example.com/app.js", "https://example.com/team.js"],
        parser_diagnostics={"js_shell_indicators": ["empty_spa_root_container"]},
    )

    decision = evaluate_http_extraction_quality([home_art, team_art], max_pages=3)
    assert decision.should_fallback is True
    assert decision.target_urls == ["https://example.com/team"]
    assert "https://example.com/" not in decision.target_urls
    assert "https://example.com/team" in decision.per_page_reasons


def test_per_page_playwright_fallback_skips_when_all_pages_rich():
    home_art = _make_artifact(
        url="https://example.com/",
        page_type="home",
        crawl_depth=0,
        headings=["Example Corp"],
        clean_body_text="Rich static HTML content about Example Corp. " * 12,
        script_sources=["https://example.com/react.js", "https://example.com/next.js"],
    )
    contact_art = _make_artifact(
        url="https://example.com/contact",
        page_type="contact",
        crawl_depth=1,
        headings=["Contact Us"],
        clean_body_text="Reach our Mumbai headquarters at info@example.com or +91-22-12345678. " * 8,
        script_sources=["https://example.com/react.js", "https://example.com/next.js"],
    )

    decision = evaluate_http_extraction_quality([home_art, contact_art], max_pages=3)
    assert decision.should_fallback is False


def test_should_discover_js_navigation_only_when_links_sparse():
    sparse_home = _make_artifact(
        url="https://spa-corp.com/",
        page_type="home",
        crawl_depth=0,
        anchor_links=[],
        script_sources=["https://spa-corp.com/main.js", "https://spa-corp.com/chunk.js"],
        parser_diagnostics={"js_shell_indicators": ["empty_spa_root_container"]},
    )
    assert should_discover_js_navigation([sparse_home], "https://spa-corp.com") == "https://spa-corp.com/"

    rich_home = _make_artifact(
        url="https://ssr-corp.com/",
        page_type="home",
        crawl_depth=0,
        anchor_links=[
            ("https://ssr-corp.com/about", "About"),
            ("https://ssr-corp.com/team", "Team"),
            ("https://ssr-corp.com/contact", "Contact"),
        ],
        script_sources=["https://ssr-corp.com/main.js", "https://ssr-corp.com/chunk.js"],
    )
    assert should_discover_js_navigation([rich_home], "https://ssr-corp.com") is None

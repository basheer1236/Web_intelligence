"""
tests/test_phase14_2_remediation.py
Focused regression tests for Phase 14.2:
- Context-aware JSON-LD people extraction (Organization vs Review/Article/BlogPosting authors)
- Person name validation (CMS handles, domain names, brand names, international Unicode names)
- HTML narrative leadership extraction & testimonial/blog-author rejection
- People consolidation across pages & honorific/abbreviated names
- Playwright fallback scheduling & glass-i.in /login exclusion regression
"""

from app.crawler.playwright_renderer import (
    evaluate_http_extraction_quality,
    is_excluded_fallback_route,
)
from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.extractors.leadership_extractor import (
    consolidate_people,
    extract_people_from_html_artifact,
    extract_people_from_json_ld,
    is_plausible_person_name,
)
from app.intelligence.models import PageArtifact


def _art(
    url: str,
    page_type: str = "other",
    clean_body_text: str = "",
    headings=None,
    json_ld_blocks=None,
    script_sources=None,
    parser_diagnostics=None,
    crawl_depth: int = 1,
) -> PageArtifact:
    return PageArtifact(
        requested_url=url,
        final_url=url,
        http_status=200,
        crawl_depth=crawl_depth,
        page_type=page_type,
        content_hash="h142",
        title="Test",
        headings=headings or [],
        clean_body_text=clean_body_text,
        script_sources=script_sources or [],
        json_ld_blocks=json_ld_blocks or [],
        parser_diagnostics=parser_diagnostics or {},
    )


# ============================================================================
# 1. JSON-LD Context Awareness & Name Validation
# ============================================================================

def test_jsonld_organization_founder_and_employee_accepted():
    art = _art(
        "https://kbondpolymers.in/",
        page_type="homepage",
        json_ld_blocks=[{
            "@type": "Organization",
            "name": "K-Bond Polymers Pvt. Ltd.",
            "founder": {"@type": "Person", "name": "Dr. CV Harish", "jobTitle": "Founder"},
            "employee": [{"@type": "Person", "name": "Meera Iyer", "jobTitle": "Chief Operating Officer"}],
        }],
    )
    people = extract_people_from_json_ld(art, "https://kbondpolymers.in/")
    names = {p.name: p for p in people}
    assert "Dr. CV Harish" in names
    assert names["Dr. CV Harish"].seniority_priority == 1
    assert "Meera Iyer" in names
    assert names["Meera Iyer"].normalized_designation == "Chief Operating Officer (COO)"


def test_jsonld_standalone_person_on_leadership_page_accepted():
    art = _art(
        "https://acme.com/leadership",
        page_type="leadership",
        json_ld_blocks=[{"@type": "Person", "name": "Suresh Menon", "jobTitle": "Managing Director"}],
    )
    people = extract_people_from_json_ld(art, "https://acme.com/leadership")
    assert len(people) == 1
    assert people[0].name == "Suresh Menon"


def test_jsonld_excludes_review_product_article_blog_news_authors():
    art = _art(
        "https://www.kraftschluck.bio/products/juice-1",
        page_type="products",
        json_ld_blocks=[
            {
                "@type": "Product",
                "name": "Bio Juice",
                "review": [
                    {"@type": "Review", "author": {"@type": "Person", "name": "Andrea Riesenberger"}},
                    {"@type": "Review", "author": {"@type": "Person", "name": "Anonym"}},
                ],
            },
            {"@type": "Article", "author": {"@type": "Person", "name": "antesco-admin"}},
            {"@type": "BlogPosting", "author": {"@type": "Person", "name": "Pallav Khurana"}},
            {"@type": "NewsArticle", "author": {"@type": "Person", "name": "admin"}},
        ],
    )
    people = extract_people_from_json_ld(art, "https://www.kraftschluck.bio/products/juice-1")
    assert people == []


def test_jsonld_rejects_handles_domains_and_brands_accepts_international():
    assert is_plausible_person_name("admin") is False
    assert is_plausible_person_name("antesco-admin") is False
    assert is_plausible_person_name("Anonym") is False
    assert is_plausible_person_name("indiaprinters.in") is False
    assert is_plausible_person_name("True Colors") is False
    assert is_plausible_person_name("Gabriele Hübner") is True
    assert is_plausible_person_name("José García") is True

    art = _art(
        "https://kraftschluck.bio/about",
        page_type="about",
        json_ld_blocks=[{
            "@type": "Organization",
            "founder": [
                {"@type": "Person", "name": "Gabriele Hübner"},
                {"@type": "Person", "name": "antesco-admin"},
                {"@type": "Person", "name": "indiaprinters.in"},
            ],
        }],
    )
    people = extract_people_from_json_ld(art, "https://kraftschluck.bio/about")
    assert [p.name for p in people] == ["Gabriele Hübner"]


def test_jsonld_accepts_founder_even_if_also_blog_author_in_same_graph():
    art = _art(
        "https://acme.com/about",
        page_type="about",
        json_ld_blocks=[{
            "@graph": [
                {"@type": "BlogPosting", "author": {"@type": "Person", "name": "Priya Nair"}},
                {"@type": "Organization", "founder": {"@type": "Person", "name": "Priya Nair", "jobTitle": "Founder"}},
            ]
        }],
    )
    people = extract_people_from_json_ld(art, "https://acme.com/about")
    assert len(people) == 1
    assert people[0].name == "Priya Nair"
    assert people[0].role_category == "Founder"


# ============================================================================
# 2. HTML Narrative Leadership Extraction & Consolidation
# ============================================================================

def test_html_narrative_role_first_and_biography_extraction():
    art = _art(
        "https://acme.com/about",
        page_type="about",
        headings=["Founder: Rajesh Sharma"],
        clean_body_text=(
            "Anita Deshmukh is the Chief Technology Officer of Acme Corp.\n"
            "Acme Corp was co-founded by Vikram Kulkarni in 2018.\n"
            "Written by John Blogwriter\n"
            "Customer Review: Amazing product - Buyer Name, Director\n"
        ),
    )
    people = extract_people_from_html_artifact(art, "https://acme.com/about")
    names = [p.name for p in people]
    assert "Rajesh Sharma" in names
    assert "Anita Deshmukh" in names
    assert "Vikram Kulkarni" in names
    assert "John Blogwriter" not in names
    assert "Buyer Name" not in names


def test_consolidation_merges_honorific_and_multiple_titles():
    art1 = _art(
        "https://acme.com/about",
        page_type="about",
        json_ld_blocks=[{"@type": "Organization", "founder": {"@type": "Person", "name": "Dr. Rajesh Sharma", "jobTitle": "Founder"}}],
    )
    art2 = _art(
        "https://acme.com/leadership",
        page_type="leadership",
        clean_body_text="Rajesh Sharma\nChief Executive Officer\nrajesh@acme.com\n",
    )
    res = ContactExtractor.extract_from_artifacts([art1, art2])
    assert len(res.people) == 1
    assert res.people[0].email == "rajesh@acme.com"
    assert len(res.people[0].source_urls) == 2
    assert len(res.people[0].additional_titles) >= 1


# ============================================================================
# 3. Playwright Fallback Scheduling & glass-i.in Regression
# ============================================================================

def test_glass_i_scheduling_excludes_login_and_prioritizes_homepage_and_contact():
    assert is_excluded_fallback_route("https://glass-i.in/login") is True
    assert is_excluded_fallback_route("https://glass-i.in/signup") is True
    assert is_excluded_fallback_route("https://glass-i.in/forgot-password") is True
    assert is_excluded_fallback_route("https://glass-i.in/contact") is False

    login_art = _art(
        "https://glass-i.in/login",
        page_type="other",
        clean_body_text="",
        parser_diagnostics={"js_shell_indicators": ["empty_spa_root_container"]},
    )
    contact_art = _art(
        "https://glass-i.in/contact",
        page_type="contact",
        clean_body_text="",
        parser_diagnostics={"js_shell_indicators": ["empty_spa_root_container"]},
    )
    home_art = _art(
        "https://glass-i.in/",
        page_type="homepage",
        crawl_depth=0,
        clean_body_text="",
        parser_diagnostics={"js_shell_indicators": ["empty_spa_root_container"]},
    )
    # Even when /login and /contact appear first in artifacts, / is #1 and /contact is #2; /login is excluded
    decision = evaluate_http_extraction_quality([login_art, contact_art, home_art], max_pages=2)
    assert decision.should_fallback is True
    assert decision.target_urls == ["https://glass-i.in/", "https://glass-i.in/contact"]
    assert "https://glass-i.in/login" not in decision.target_urls

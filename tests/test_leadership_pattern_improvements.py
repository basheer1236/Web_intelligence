"""
tests/test_leadership_pattern_improvements.py
Regression tests for the 4 confirmed leadership extraction fixes:
1. Pattern A: Name followed by parenthesized role (DINESH SINGH (CEO), John Smith (Managing Director))
2. Pattern B: Parenthesized role followed by name ((Founder) Mr Ram Babu Gupta, (Director) Ms Jane Smith)
3. Pattern C: Multiple founders (Founder and Co-Founder Mr X & Mr Y; Founder Mr X and Co-Founder Mr Y)
4. Pattern D: Optional honorific periods (Mr/Mr./Mrs/Mrs./Dr)
5. Title-boundary fix: Mr. Tanveer Managing Director -> Name='Mr. Tanveer', Role='Managing Director'
6. False-positive & ambiguous preservation
"""

from types import SimpleNamespace

from app.intelligence.extractors.leadership_extractor import (
    evaluate_team_verification,
    extract_people_from_html_artifact,
)
from app.intelligence.quality import DataQualityAssessor


def _art(url="https://example.com/about", page_type="about", text="", http_status=200):
    return SimpleNamespace(
        url=url,
        final_url=url,
        requested_url=url,
        page_type=page_type,
        http_status=http_status,
        clean_body_text=text,
        headings=[],
        anchor_links=[],
        parser_diagnostics={},
    )


def test_akriti_global_name_followed_by_paren_role():
    art = _art(
        url="https://www.akritiglobal.com/about",
        text="Plus artisans creating modern rustic art.\nDINESH SINGH (CEO) Sign Up to Our Newsletter\nJohn Smith (Managing Director)",
    )
    people = extract_people_from_html_artifact(art, art.url)
    by_name = {p.name.lower(): p for p in people}
    assert "dinesh singh" in by_name
    assert by_name["dinesh singh"].job_title == "CEO"
    assert "sign up" not in by_name
    assert "john smith" in by_name
    assert by_name["john smith"].job_title == "Managing Director"


def test_medallion_multiple_founders():
    art = _art(
        url="https://www.medallionjewels.com/about_us.php",
        text="Behind our Founder and Co-Founder Mr Kinshuk Agarwal & Mr Anshul Gola, we deliver the best.",
    )
    people = extract_people_from_html_artifact(art, art.url)
    by_name = {p.name: p for p in people}
    assert "Mr Kinshuk Agarwal" in by_name
    assert by_name["Mr Kinshuk Agarwal"].job_title == "Founder"
    assert "Mr Anshul Gola" in by_name
    assert by_name["Mr Anshul Gola"].job_title == "Co-Founder"

    art2 = _art(
        url="https://example.com/about",
        text="Led by Founder Mr John Smith and Co-Founder Mr David Smith since 2010.",
    )
    people2 = extract_people_from_html_artifact(art2, art2.url)
    by_name2 = {p.name: p for p in people2}
    assert by_name2["Mr John Smith"].job_title == "Founder"
    assert by_name2["Mr David Smith"].job_title == "Co-Founder"


def test_silver_mountain_paren_role_followed_by_name_and_optional_periods():
    art = _art(
        url="https://www.silvermountaininc.com/about",
        text="Silver Mountain (Founder) Mr Ram Babu Gupta About Silver Mountain INC\n(Director) Ms Jane Smith\nMrs. Priya Sharma Managing Director\nDr Vikram Patel CEO",
    )
    people = extract_people_from_html_artifact(art, art.url)
    by_name = {p.name: p for p in people}
    assert by_name["Mr Ram Babu Gupta"].job_title == "Founder"
    assert by_name["Ms Jane Smith"].job_title == "Director"
    assert by_name["Mrs. Priya Sharma"].job_title == "Managing Director"
    assert by_name["Dr Vikram Patel"].job_title == "CEO"


def test_ab_collections_managing_director_title_boundary():
    art = _art(
        url="https://abcintl.co.in/about.html",
        text="Mr. Mohd Yaqub Founder\nMr. Tanveer Managing Director",
    )
    people = extract_people_from_html_artifact(art, art.url)
    by_name = {p.name: p for p in people}
    assert "Mr. Tanveer" in by_name
    assert by_name["Mr. Tanveer"].job_title == "Managing Director"
    assert "Mr. Tanveer Managing" not in by_name
    assert by_name["Mr. Mohd Yaqub"].job_title == "Founder"


def test_false_positives_ambiguous_text_and_carried_forward_preserved():
    # Blog post page must be skipped
    blog_art = _art(url="https://example.com/blog/post-1", page_type="blog", text="Posted by: John Doe\nDINESH SINGH (CEO)")
    assert extract_people_from_html_artifact(blog_art, blog_art.url) == []

    # Ambiguous narrative without a named leader -> MANUAL_CHECK_REQUIRED
    amb_art = _art(
        url="https://www.amarajewel.com/about",
        text="We are a trusted partner in your success. Our founder had the foresight to build quality jewellery. " + ("x " * 100),
    )
    amb_people = extract_people_from_html_artifact(amb_art, amb_art.url)
    assert amb_people == []
    st, reason, _ = evaluate_team_verification([amb_art], amb_people)
    assert st == "MANUAL_CHECK_REQUIRED"
    assert reason == "AMBIGUOUS_PERSON_ROLE"

    # CARRIED_FORWARD never promoted to VERIFIED
    dq = DataQualityAssessor.assess(
        website_url="https://example.com/",
        declared_name="Acme",
        people=[{"name": "Legacy Person", "carried_forward": True, "reconfirmed_in_latest_crawl": False}],
        team_verification_status="PARTIAL",
    )
    assert dq["field_states"]["leadership"]["status"] == "CARRIED_FORWARD"

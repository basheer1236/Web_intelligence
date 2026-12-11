"""
tests/test_phase14_4_team_verification.py
Phase 14.4 evidence-based team extraction & manual verification tests:
1. Verified leadership information
2. No published team information
3. Inaccessible About/Leadership page
4. Ambiguous name/designation association
5. Blog authors and product reviewers only
6. Generic contact info only (no leadership)
7. Partial verified leaders + incomplete/inaccessible team page
8. Able Glass India inline honorific Name+Title extraction & Phase 14.3 regressions
"""

from datetime import datetime, timedelta, timezone
import uuid
from unittest.mock import MagicMock

from app.db.contracts import JobFencingToken
from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.models import PageArtifact
from app.intelligence.orchestrator import IntelPersistenceCoordinator
from app.intelligence.pipeline import BusinessProfilePipeline


def _art(
    url: str,
    page_type: str = "other",
    clean_body_text: str = "",
    http_status: int = 200,
    anchor_links=None,
    json_ld_blocks=None,
    parser_diagnostics=None,
) -> PageArtifact:
    return PageArtifact(
        requested_url=url,
        final_url=url,
        http_status=http_status,
        crawl_depth=1,
        page_type=page_type,
        content_hash="h144",
        title="Test Page",
        clean_body_text=clean_body_text,
        anchor_links=anchor_links or [],
        json_ld_blocks=json_ld_blocks or [],
        parser_diagnostics=parser_diagnostics or {},
    )


def test_1_verified_leadership_status():
    art = _art(
        "https://kbondpolymers.in/",
        page_type="homepage",
        clean_body_text="K-Bond Polymers manufactures industrial adhesives. " * 5,
        json_ld_blocks=[{
            "@type": "Organization",
            "founder": {"@type": "Person", "name": "Dr. CV Harish", "jobTitle": "Founder"},
        }],
    )
    res = ContactExtractor.extract_from_artifacts([art])
    assert len(res.people) == 1
    assert res.people[0].name == "Dr. CV Harish"
    assert res.team_verification_status == "VERIFIED"
    assert res.team_verification_reason == "VERIFIED_LEADERSHIP_PRESENT"


def test_2_no_public_team_information():
    home = _art(
        "https://corp.example.com/",
        page_type="homepage",
        clean_body_text="Corp Example manufactures precision valves and industrial fittings for global OEMs. " * 5,
    )
    about = _art(
        "https://corp.example.com/about",
        page_type="about",
        clean_body_text="Established in 1998, Corp Example operates ISO-9001 certified facilities in Pune. " * 5,
    )
    res = ContactExtractor.extract_from_artifacts([home, about])
    assert res.people == []
    assert res.team_verification_status == "MANUAL_CHECK_REQUIRED"
    assert res.team_verification_reason == "NO_PUBLIC_TEAM_INFORMATION"


def test_3_inaccessible_about_or_leadership_page():
    home = _art(
        "https://corp.example.com/",
        page_type="homepage",
        clean_body_text="Corp Example manufactures precision valves and industrial fittings. " * 5,
    )
    team_403 = _art(
        "https://corp.example.com/leadership",
        page_type="leadership",
        http_status=403,
        clean_body_text="",
    )
    res = ContactExtractor.extract_from_artifacts([home, team_403])
    assert res.people == []
    assert res.team_verification_status == "MANUAL_CHECK_REQUIRED"
    assert res.team_verification_reason == "RELEVANT_PAGE_UNAVAILABLE"


def test_4_ambiguous_person_role_association():
    about = _art(
        "https://corp.example.com/about",
        page_type="about",
        clean_body_text=(
            "Our Managing Director and Founder envisioned a sustainable future for medical packaging "
            "when the company expanded across western India in 2014. " * 3
        ),
    )
    res = ContactExtractor.extract_from_artifacts([about])
    assert res.people == []
    assert res.team_verification_status == "MANUAL_CHECK_REQUIRED"
    assert res.team_verification_reason == "AMBIGUOUS_PERSON_ROLE"


def test_5_blog_authors_and_product_reviewers_only():
    prod = _art(
        "https://www.kraftschluck.bio/products/juice-1",
        page_type="products",
        clean_body_text="Organic vegetable juice blend crafted in Germany. " * 5,
        json_ld_blocks=[{
            "@type": "Product",
            "review": [{"@type": "Review", "author": {"@type": "Person", "name": "Andrea Riesenberger"}}],
        }],
    )
    blog = _art(
        "https://www.dorfixhardware.com/post/slim-profiles",
        page_type="blog",
        clean_body_text="Written by Pallav Khurana. Architectural hardware trends. " * 5,
        json_ld_blocks=[{"@type": "BlogPosting", "author": {"@type": "Person", "name": "Pallav Khurana"}}],
    )
    res = ContactExtractor.extract_from_artifacts([prod, blog])
    assert res.people == []
    assert res.team_verification_status == "MANUAL_CHECK_REQUIRED"
    assert res.team_verification_reason == "NO_PUBLIC_TEAM_INFORMATION"


def test_6_generic_contact_info_only_no_leadership():
    contact = _art(
        "https://corp.example.com/contact",
        page_type="contact",
        clean_body_text="Contact our office at info@corp.example.com or +91-22-40001234 for inquiries. " * 4,
        anchor_links=[("mailto:info@corp.example.com", "Email Us")],
    )
    res = ContactExtractor.extract_from_artifacts([contact])
    assert len(res.emails) == 1
    assert res.people == []
    assert res.team_verification_status == "MANUAL_CHECK_REQUIRED"
    assert res.team_verification_reason == "NO_PUBLIC_TEAM_INFORMATION"


def test_7_partial_verified_leader_with_inaccessible_team_page():
    about = _art(
        "https://balkrishn.com/aboutus.php",
        page_type="about",
        clean_body_text="Balkrishna Boilers was founded by Mr. Popatbhai Patel in 1984 to serve industrial clients.",
    )
    board_500 = _art(
        "https://balkrishn.com/board-of-directors",
        page_type="board",
        http_status=500,
        clean_body_text="",
    )
    res = ContactExtractor.extract_from_artifacts([about, board_500])
    assert len(res.people) == 1
    assert res.people[0].name == "Mr. Popatbhai Patel"
    assert res.team_verification_status == "PARTIAL"
    assert res.team_verification_reason == "RELEVANT_PAGE_UNAVAILABLE"


def test_8_able_glass_india_inline_directors_and_orchestrator_persistence():
    about = _art(
        "https://ableglassindia.com/index.php/about/",
        page_type="about",
        clean_body_text=(
            "Our Goals Authentication Contact About Us Tracing the footprints of Success "
            "Mr. Vaibhav Yadav Managing Director Mrs. Prajakta Yadav Managing Director Tracing Our Journey"
        ),
    )
    result = BusinessProfilePipeline.run_from_artifacts([about], "Able Glass India", "https://ableglassindia.com/")
    names = [p.name for p in result.contacts.people]
    assert "Mr. Vaibhav Yadav" in names
    assert "Mrs. Prajakta Yadav" in names
    assert result.contacts.team_verification_status == "VERIFIED"

    coord = IntelPersistenceCoordinator(repository_writer=MagicMock())
    token = JobFencingToken(
        job_id=str(uuid.uuid4()),
        exhibitor_id=str(uuid.uuid4()),
        worker_id="w1",
        lease_token="lt1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        request_sequence=1,
        canonical_origin="https://ableglassindia.com",
    )
    fin_req = coord._build_finalization_request(
        job_token=token,
        result=result,
        final_website_url="https://ableglassindia.com/",
        artifacts=[about],
    )
    assert fin_req.team_verification_status == "VERIFIED"
    assert fin_req.team_verification_reason == "VERIFIED_LEADERSHIP_PRESENT"
    assert len(fin_req.people) == 2

"""
tests/test_phase3_4_intelligence.py
Phase 3 & 4 verification tests:
- Expanded technology registry (positive & negative cases)
- Email category classification & page context
- Structured Person/ContactPoint extraction without fabrication
"""

from app.intelligence.extractors.contact_extractor import ContactExtractor, classify_email_category
from app.intelligence.extractors.technology_extractor import TechnologyExtractor
from app.intelligence.models import PageArtifact


def _artifact(**kwargs) -> PageArtifact:
    defaults = {
        "requested_url": "https://example.com",
        "final_url": "https://example.com",
        "http_status": 200,
        "crawl_depth": 0,
        "page_type": "home",
        "content_hash": "abc123",
    }
    defaults.update(kwargs)
    return PageArtifact(**defaults)


def test_expanded_technology_registry_positive_and_negative():
    """Verify newly added Frontend, Backend, CMS, Cloud, and Analytics signatures."""
    art = _artifact(
        headers={
            "x-powered-by": "Express",
            "x-vercel-id": "bom1::12345",
        },
        script_sources=[
            "https://code.jquery.com/jquery-3.7.1.min.js",
            "https://cdn.tailwindcss.com",
            "https://static.hotjar.com/c/hotjar-12345.js",
        ],
        stylesheet_urls=[
            "https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css",
        ],
    )
    res = TechnologyExtractor.extract_from_artifact(art)
    names = {t.name for t in res.technologies}

    assert "Express" in names
    assert "Node.js" in names  # implied by Express
    assert "Vercel" in names
    assert "jQuery" in names
    assert "Tailwind CSS" in names
    assert "Hotjar" in names
    assert "Bootstrap" in names

    # Negative check: unrelated platforms must NOT trigger
    assert "Wix" not in names
    assert "ASP.NET" not in names
    assert "Laravel" not in names


def test_wix_and_aspnet_and_netlify_detection():
    """Verify Wix, ASP.NET, and Netlify signatures."""
    art = _artifact(
        headers={
            "x-powered-by": "ASP.NET",
            "x-nf-request-id": "req-99",
        },
        script_sources=["https://static.wixstatic.com/media/app.js"],
    )
    res = TechnologyExtractor.extract_from_artifact(art)
    names = {t.name for t in res.technologies}
    assert {"ASP.NET", "Netlify", "Wix"}.issubset(names)


def test_email_category_classification_and_people_extraction():
    """Verify email categories, page context, and JSON-LD Person extraction without fabrication."""
    assert classify_email_category("sales@acme.com") == "sales"
    assert classify_email_category("support@acme.com") == "support"
    assert classify_email_category("marketing@acme.com") == "marketing"
    assert classify_email_category("partners@acme.com") == "partnerships"
    assert classify_email_category("careers@acme.com") == "careers"
    assert classify_email_category("info@acme.com") == "general"

    art = _artifact(
        final_url="https://acme.com/contact",
        page_type="contact",
        anchor_links=[
            ("mailto:sales@acme.com", "Sales Inquiries"),
            ("mailto:support@acme.com", "Tech Support"),
        ],
        json_ld_blocks=[
            {
                "@type": "Person",
                "name": "Priya Nair",
                "jobTitle": "VP of Sales",
                "email": "priya@acme.com",
            }
        ],
    )
    res = ContactExtractor.extract_from_artifacts([art])
    by_val = {e.value: e for e in res.emails}
    assert by_val["sales@acme.com"].email_category == "sales"
    assert by_val["sales@acme.com"].page_context == "contact"
    assert by_val["support@acme.com"].email_category == "support"

    assert len(res.people) == 1
    assert res.people[0].name == "Priya Nair"
    assert res.people[0].job_title == "VP of Sales"
    assert res.people[0].email == "priya@acme.com"

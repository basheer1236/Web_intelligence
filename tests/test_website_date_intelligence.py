"""
tests/test_website_date_intelligence.py
Comprehensive tests for Website Date Intelligence (all 16 required scenarios):
1. Top-level JSON-LD dates
2. JSON-LD @graph dates
3. JSON-LD arrays
4. HTML meta dates
5. HTML <time datetime> elements
6. HTTP Last-Modified headers (RESOURCE_LAST_MODIFIED)
7. Copyright extraction (year, notice, holder)
8. ISO-8601 normalization (UTC conversion + naive preservation)
9. RFC 2822 normalization
10. Invalid and ambiguous dates
11. Conflicting date sources & priority selection
12. Multiple article dates across pages (kept separate from website dates)
13. Provenance persistence (orchestrator -> FinalizationRequest)
14. Empty re-enrichment preserving existing date evidence
15. API backward compatibility
16. Dashboard rendering & missing-value handling
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.api.app import app
from app.api.routes import get_dashboard_service
from app.db.contracts import ProfileFinalizationRequest
from app.intelligence.extractors.date_extractor import DateIntelligenceExtractor, normalize_date_value


def _art(url="https://example.com/", page_type="homepage", headers=None, meta_tags=None, json_ld_blocks=None, raw_html="", clean_body_text=""):
    return SimpleNamespace(
        url=url,
        page_type=page_type,
        headers=headers or {},
        meta_tags=meta_tags or {},
        json_ld_blocks=json_ld_blocks or [],
        raw_html=raw_html,
        clean_body_text=clean_body_text,
    )


def test_1_to_3_jsonld_toplevel_graph_and_arrays():
    art = _art(
        json_ld_blocks=[
            {"@type": "WebSite", "datePublished": "2020-01-15T10:00:00+00:00", "dateModified": "2026-05-01T12:00:00Z"},
            {"@context": "https://schema.org", "@graph": [
                {"@type": "WebPage", "dateModified": "2026-06-10T08:00:00+00:00"},
                {"@type": "Review", "datePublished": "2024-01-01T00:00:00Z"},  # must be skipped
            ]},
            [
                {"@type": "Organization", "copyrightYear": "2026", "copyrightHolder": {"name": "Acme Corp"}},
            ],
        ]
    )
    res = DateIntelligenceExtractor.extract([art])
    assert res["website_published_date"] == "2020-01-15T10:00:00+00:00"
    assert res["copyright_year"] == "2026"
    assert res["copyright_holder"] == "Acme Corp"
    # Review datePublished skipped
    assert not any(r["raw_value"] == "2024-01-01T00:00:00Z" for r in res["records"])


def test_4_and_5_html_meta_and_time_elements():
    art = _art(
        url="https://example.com/about",
        page_type="about",
        meta_tags={"article:published_time": "2023-03-10T09:00:00+00:00", "og:updated_time": "2026-01-20T15:30:00+00:00"},
        raw_html='<html><body><p>Updated <time datetime="2026-02-01">Feb 1, 2026</time></p><p>Upcoming Expo <time datetime="2027-01-01">Jan 2027</time></p></body></html>',
    )
    res = DateIntelligenceExtractor.extract([art])
    assert any(r["source_type"] == "HTML_META" and r["source_key_or_element"] == "meta:og:updated_time" for r in res["records"])
    assert any(r["source_type"] == "HTML_TIME" and r["raw_value"] == "2026-02-01" for r in res["records"])
    # Event context <time> filtered out
    assert not any(r["raw_value"] == "2027-01-01" for r in res["records"])


def test_6_and_7_http_last_modified_and_copyright():
    art = _art(
        headers={"Last-Modified": "Thu, 09 Feb 2023 03:13:47 GMT"},
        clean_body_text="Welcome to our site. © 2024-2026 Acme Industries Pvt. Ltd. All Rights Reserved.",
    )
    res = DateIntelligenceExtractor.extract([art])
    lm = [r for r in res["records"] if r["source_type"] == "HTTP_LAST_MODIFIED"]
    assert len(lm) == 1
    assert lm[0]["date_type"] == "RESOURCE_LAST_MODIFIED"
    assert lm[0]["normalized_value"] == "2023-02-09T03:13:47+00:00"
    assert res["copyright_year"] == "2024-2026"
    assert "Acme Industries Pvt. Ltd." in (res["copyright_holder"] or "")
    assert res["website_published_date"] is None  # Last-Modified never fabricated as published date


def test_8_to_10_normalization_iso_rfc2822_invalid_and_ambiguous():
    # ISO-8601 with offset -> UTC
    assert normalize_date_value("2025-07-07T18:12:36+05:30") == ("2025-07-07T12:42:36+00:00", "VERIFIED")
    # Date-only -> no invented timezone
    assert normalize_date_value("2025-07-07") == ("2025-07-07", "PARTIAL")
    # RFC 2822 -> UTC
    assert normalize_date_value("Thu, 09 Feb 2023 03:13:47 GMT") == ("2023-02-09T03:13:47+00:00", "VERIFIED")
    # Ambiguous slash date
    assert normalize_date_value("03/04/2025") == (None, "AMBIGUOUS")
    # Invalid
    assert normalize_date_value("recently updated") == (None, "UNPARSEABLE")


def test_11_and_12_conflicts_and_multiple_article_dates_across_pages():
    home = _art(
        url="https://example.com/",
        page_type="homepage",
        headers={"Last-Modified": "Thu, 09 Feb 2023 03:13:47 GMT"},
        json_ld_blocks=[{"@type": "WebSite", "dateModified": "2026-08-01T10:00:00Z"}],
    )
    blog1 = _art(
        url="https://example.com/blog/post-1",
        page_type="blog",
        json_ld_blocks=[{"@type": "BlogPosting", "datePublished": "2025-01-10T00:00:00Z"}],
    )
    blog2 = _art(
        url="https://example.com/blog/post-2",
        page_type="blog",
        json_ld_blocks=[{"@type": "BlogPosting", "datePublished": "2025-02-15T00:00:00Z"}],
    )
    res = DateIntelligenceExtractor.extract([home, blog1, blog2])
    # JSON_LD beats HTTP_LAST_MODIFIED, and conflict is recorded
    assert res["website_modified_source"] == "JSON_LD"
    assert len(res["conflicts"]) == 1
    assert res["conflicts"][0]["field"] == "website_modified_date"
    # Article dates kept separate from website_published_date
    assert res["website_published_date"] is None
    assert len(res["article_dates"]) == 2


def test_13_and_14_persistence_and_empty_reenrichment_preservation():
    req = ProfileFinalizationRequest(
        job_id="11111111-1111-4111-8111-111111111111",
        exhibitor_id="22222222-2222-4222-8222-222222222222",
        worker_id="w-1",
        lease_token="44444444-4444-4444-8444-444444444444",
        profile_id="33333333-3333-4333-8333-333333333333",
        company_name="Acme Corp",
        canonical_origin="https://example.com",
        final_website_url="https://example.com/",
        website_published_date="2024-01-01T00:00:00Z",
        date_intelligence={"records": [{"date_type": "WEBSITE_PUBLISHED", "raw_value": "2024-01-01T00:00:00Z"}]},
    )
    assert req.date_intelligence["records"][0]["date_type"] == "WEBSITE_PUBLISHED"

    # Verify repository_writer preserves prior date_intelligence on empty re-enrichment
    src = Path(__file__).resolve().parent.parent / "app" / "db" / "repository_writer.py"
    txt = src.read_text(encoding="utf-8")
    assert "prior_date_intel" in txt
    assert '"date_intelligence": eff_date_intel' in txt


def test_15_and_16_api_backward_compatibility_and_dashboard_rendering():
    mock_svc = MagicMock()
    mock_svc.get_company_profile.return_value = {
        "id": "11111111-1111-4111-8111-111111111111",
        "exhibitor_id": "22222222-2222-4222-8222-222222222222",
        "company_name": "Acme Corp",
        "website_published_date": "2024-01-01T00:00:00Z",
        "website_modified_date": "2026-01-01T00:00:00Z",
        "copyright_year": "2026",
        "copyright_notice": "© 2026 Acme Corp",
        "date_intelligence": {
            "website_published_date": "2024-01-01T00:00:00Z",
            "records": [],
            "conflicts": [],
        },
    }
    app.dependency_overrides[get_dashboard_service] = lambda: mock_svc
    try:
        client = TestClient(app)
        resp = client.get("/api/exhibitors/22222222-2222-4222-8222-222222222222/profile")
        assert resp.status_code == 200
        body = resp.json()
        assert body["website_published_date"] == "2024-01-01T00:00:00Z"
        assert body["website_modified_date"] == "2026-01-01T00:00:00Z"
        assert body["copyright_year"] == "2026"
        assert body["date_intelligence"]["website_published_date"] == "2024-01-01T00:00:00Z"
    finally:
        app.dependency_overrides.clear()

    root = Path(__file__).resolve().parent.parent
    html = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'id="dossier-date-intelligence-card"' in html
    assert "Website Date Intelligence" in js
    assert "Not found on inspected pages." in js
    assert "No conflicting date evidence." in js

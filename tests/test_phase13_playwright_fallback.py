"""
tests/test_phase13_playwright_fallback.py
Automated tests for Phase 13 selective Playwright fallback:
- HTTP-first behavior (static & SSR React/Next.js skip Playwright)
- Deterministic JS-shell fallback triggering
- Real headless Chromium rendering + unified BusinessProfilePipeline extraction
- Failure isolation (HTTP artifacts preserved when Playwright fails)
- Browser concurrency semaphore & SSRF request validation
- Orchestrator source tracking & dashboard UI badges
"""

import pathlib
import socket
import threading
import time
from unittest.mock import MagicMock, patch

from app.crawler.playwright_renderer import (
    PlaywrightRenderer,
    PlaywrightRenderResult,
    _get_browser_semaphore,
    evaluate_http_extraction_quality,
    validate_browser_request_url,
)
from app.intelligence.models import (
    BusinessOrientation,
    CompanyIdentity,
    ExtractedBusinessProfileResult,
    ExtractedCompanyProfile,
    ExtractedContactResult,
    ExtractedLocationResult,
    ExtractedMetadataResult,
    ExtractedTechnologyResult,
    IdentityReconciliationState,
    PageArtifact,
    PipelineExecutionStatus,
    UnifiedBusinessIntelligenceResult,
)
from app.intelligence.orchestrator import IntelPersistenceCoordinator
from app.intelligence.pipeline import BusinessProfilePipeline

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _art(
    url="https://example.com/",
    page_type="home",
    clean_body_text="",
    headings=None,
    script_sources=None,
    diag=None,
):
    return PageArtifact(
        requested_url=url,
        final_url=url,
        http_status=200,
        crawl_depth=0,
        page_type=page_type,
        content_hash="h1",
        clean_body_text=clean_body_text,
        headings=headings or [],
        script_sources=script_sources or [],
        parser_diagnostics=diag or {},
    )


# ============================================================================
# A. HTTP-First & Fallback Triggering
# ============================================================================

def test_http_first_skips_playwright_for_static_and_ssr_nextjs():
    static_art = _art(
        clean_body_text="Acme Medical Devices manufactures diagnostic imaging equipment and patient monitors for hospitals across India and Europe. " * 3,
        headings=["Acme Medical Devices", "Our Products"],
        script_sources=["https://example.com/_next/static/chunks/main.js", "https://example.com/_next/static/chunks/app.js"],
    )
    dec = evaluate_http_extraction_quality([static_art])
    assert dec.should_fallback is False


def test_empty_js_shell_triggers_fallback_with_homepage_priority():
    sub = _art(
        url="https://spa.example.com/about",
        page_type="about",
        clean_body_text="Loading...",
        script_sources=["https://spa.example.com/a.js", "https://spa.example.com/b.js"],
        diag={"js_shell_indicators": ["empty_spa_root_container"]},
    )
    sub.crawl_depth = 1
    home = _art(
        url="https://spa.example.com/",
        page_type="home",
        clean_body_text="",
        script_sources=["https://spa.example.com/a.js", "https://spa.example.com/b.js"],
        diag={"js_shell_indicators": ["empty_spa_root_container", "noscript_js_required"]},
    )
    dec = evaluate_http_extraction_quality([sub, home], max_pages=2)
    assert dec.should_fallback is True
    assert dec.target_urls[0] == "https://spa.example.com/"
    assert "empty_spa_root_container" in dec.reason


# ============================================================================
# B. Real Headless Chromium Rendering + Unified Pipeline
# ============================================================================

def test_real_playwright_renders_js_shell_and_feeds_pipeline():
    """Verifies real Chromium executes JS and feeds rendered DOM into BusinessProfilePipeline."""
    html_js = (
        "<html><head><title>Dynamic MedTech</title></head><body>"
        "<div id='root'></div>"
        "<script>"
        "document.getElementById('root').innerHTML = "
        "'<h1>Dynamic MedTech Systems</h1>"
        "<p>Dynamic MedTech Systems manufactures surgical ventilators and patient monitors for hospitals worldwide.</p>"
        "<h2>Our Products</h2><h3>VentPro 500</h3><h3>MonitorX</h3>"
        "<a href=\"mailto:sales@dynamicmedtech.example.com\">sales@dynamicmedtech.example.com</a>';"
        "</script></body></html>"
    )
    import urllib.parse
    data_url = "data:text/html;charset=utf-8," + urllib.parse.quote(html_js)

    renderer = PlaywrightRenderer(max_concurrency=1, navigation_timeout_ms=10000, render_wait_ms=500, max_pages=1)
    res = renderer.render_urls([data_url], fallback_reason="empty_spa_root_container")

    assert res.fallback_triggered is True
    assert res.fallback_succeeded is True
    assert res.pages_rendered == 1
    assert res.rendering_duration_ms > 0
    art = res.artifacts[0]
    assert art.parser_diagnostics["extraction_source"] == "playwright_fallback"
    assert "surgical ventilators" in art.clean_body_text
    art.page_type = "home"

    pipeline_res = BusinessProfilePipeline.run_from_artifacts([art], "Dynamic MedTech Systems")
    assert "surgical ventilators" in pipeline_res.company_profile.business_overview.value
    assert any(p.name == "VentPro 500" for p in pipeline_res.products)
    assert any(e.value == "sales@dynamicmedtech.example.com" for e in pipeline_res.contacts.emails)


# ============================================================================
# C. Security (SSRF & DNS Rebinding Protection)
# ============================================================================

def test_browser_ssrf_blocks_private_loopback_metadata_and_dns_rebinding():
    for bad_url in (
        "http://127.0.0.1:8000/admin",
        "http://localhost:5432/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.1/",
        "http://[::1]/",
        "file:///C:/Windows/win.ini",
    ):
        ok, _ = validate_browser_request_url(bad_url)
        assert ok is False, f"Expected SSRF block for {bad_url}"

    # DNS rebinding simulation: public-looking domain resolving to 10.0.0.99
    def _fake_private_dns(host, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.99", port))]

    ok_rebind, reason = validate_browser_request_url("https://rebind.attacker.example/", resolver=_fake_private_dns)
    assert ok_rebind is False
    assert "private" in reason.lower()

    # Public IP resolution passes
    def _fake_public_dns(host, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    ok_pub, _ = validate_browser_request_url("https://example.com/", resolver=_fake_public_dns)
    assert ok_pub is True


# ============================================================================
# D. Concurrency Limits & Failure Isolation
# ============================================================================

def test_browser_semaphore_limits_concurrency_and_failure_preserves_http():
    sem = _get_browser_semaphore(2)
    assert sem.acquire(blocking=False) is True
    assert sem.acquire(blocking=False) is True
    assert sem.acquire(blocking=False) is False
    sem.release()
    sem.release()

    # Browser launch failure returns fallback_error without crashing
    renderer = PlaywrightRenderer(max_concurrency=1)
    with patch("playwright.sync_api.sync_playwright", side_effect=RuntimeError("Chromium crashed")):
        res = renderer.render_urls(["https://example.com/"], fallback_reason="empty_spa_root_container")
    assert res.fallback_triggered is True
    assert res.fallback_succeeded is False
    assert "Chromium crashed" in (res.fallback_error or "")


# ============================================================================
# E. Orchestrator Source Tracking & Dashboard UI
# ============================================================================

def test_orchestrator_propagates_playwright_source_tracking_and_ui_badges():
    res = UnifiedBusinessIntelligenceResult(
        master_exhibitor_name="SPA Corp",
        business_profile=ExtractedBusinessProfileResult(
            company_profile=ExtractedCompanyProfile(
                identity=CompanyIdentity(
                    master_exhibitor_name="SPA Corp",
                    reconciliation_state=IdentityReconciliationState.STANDALONE,
                ),
                business_orientation=BusinessOrientation.B2B,
            )
        ),
        contacts=ExtractedContactResult(),
        locations=ExtractedLocationResult(),
        technologies=ExtractedTechnologyResult(),
        metadata=ExtractedMetadataResult(),
        pipeline_status=PipelineExecutionStatus.COMPLETED,
    )
    from datetime import datetime, timezone
    from app.db.contracts import JobFencingToken
    coord = IntelPersistenceCoordinator.__new__(IntelPersistenceCoordinator)
    token = JobFencingToken(
        job_id="00000000-0000-0000-0000-000000000002",
        exhibitor_id="00000000-0000-0000-0000-000000000001",
        lease_token="00000000-0000-0000-0000-000000000003",
        worker_id="w1",
        canonical_origin="https://spa.example.com",
        request_sequence=1,
        lease_expires_at=datetime.now(timezone.utc),
    )
    req = coord._build_finalization_request(
        job_token=token,
        result=res,
        final_website_url="https://spa.example.com/",
        js_rendering_suspected=True,
        js_shell_indicators=["empty_spa_root_container"],
        extraction_source="playwright_fallback",
        fallback_triggered=True,
        fallback_reason="empty_spa_root_container",
        fallback_succeeded=True,
        rendering_duration_ms=850,
    )
    assert req.extraction_source == "playwright_fallback"
    assert req.fallback_triggered is True
    assert req.fallback_succeeded is True
    assert req.rendering_duration_ms == 850

    js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "Playwright Fallback" in js
    assert "profile.extraction_source" in js

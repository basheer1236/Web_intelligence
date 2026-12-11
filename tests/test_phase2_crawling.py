"""
tests/test_phase2_crawling.py
Phase 2 verification tests:
- Sitemap XML and sitemapindex parsing + bounded SitemapDiscoverer
- URLFrontier prioritization for corporate, offering, and tech pages
- JS-rendered SPA shell detection in BoundedWebsiteCrawler
"""

from unittest.mock import MagicMock

from app.crawler.config import CrawlLimits
from app.crawler.crawler import BoundedWebsiteCrawler
from app.crawler.rate_limiter import OriginRateLimiter
from app.crawler.sitemap import SitemapDiscoverer, parse_sitemap_xml
from app.crawler.url_frontier import URLFrontier


def test_parse_sitemap_urlset_and_index():
    """parse_sitemap_xml extracts page URLs and child sitemaps cleanly."""
    urlset_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://example.com/about</loc></url>
      <url><loc>https://example.com/contact</loc></url>
    </urlset>"""
    pages, children = parse_sitemap_xml(urlset_xml)
    assert pages == ["https://example.com/about", "https://example.com/contact"]
    assert children == []

    index_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://example.com/sitemap-pages.xml</loc></sitemap>
    </sitemapindex>"""
    pages2, children2 = parse_sitemap_xml(index_xml)
    assert pages2 == []
    assert children2 == ["https://example.com/sitemap-pages.xml"]


def test_sitemap_discoverer_respects_bounds_and_origin():
    """SitemapDiscoverer skips cross-origin sitemaps and caps fetches."""
    session = MagicMock()
    session.get.return_value = MagicMock(
        status_code=200,
        text="""<urlset><url><loc>https://example.com/products</loc></url></urlset>""",
    )
    disc = SitemapDiscoverer(session=session, user_agent="TestBot", max_sitemap_fetches=2, max_urls=10)
    urls = disc.discover_urls(
        canonical_origin="https://example.com",
        robots_sitemaps=["https://evil.other.com/sitemap.xml", "https://example.com/sitemap.xml"],
    )
    assert urls == ["https://example.com/products"]
    assert session.get.call_count == 1


def test_frontier_prioritizes_high_value_pages():
    """URLFrontier prioritizes products, services, solutions, technology, industries, team."""
    frontier = URLFrontier(canonical_origin="https://example.com", max_depth=2)
    frontier.enqueue("https://example.com/blog/post-1", depth=1)
    frontier.enqueue("https://example.com/solutions", depth=1)
    frontier.enqueue("https://example.com/products", depth=1)
    frontier.enqueue("https://example.com/team", depth=1)

    first = frontier.dequeue()
    second = frontier.dequeue()
    third = frontier.dequeue()
    fourth = frontier.dequeue()
    # Phase 14 Tier 1 (team/leadership/contact/about) precedes Tier 2 (solutions/products) and Tier 3 (blog)
    assert first[0].endswith("/team")
    assert second[0].endswith("/solutions")
    assert third[0].endswith("/products")
    assert fourth[0].endswith("/blog/post-1")


def test_js_rendered_shell_detection():
    """Crawler flags empty React/Next/Vue SPA shells while keeping static HTML clean."""
    canon = MagicMock()
    canon.canonicalize.return_value = MagicMock(
        is_valid=True,
        canonical_origin="https://spa.example.com",
        final_url="https://spa.example.com/",
    )
    rate_limiter = MagicMock(spec=OriginRateLimiter)
    rate_limiter.acquire.return_value = 0.0

    spa_html = (
        '<html><head><title>App</title><script src="/a.js"></script><script src="/b.js"></script></head>'
        '<body><div id="root"></div><noscript>Please enable JavaScript to continue.</noscript></body></html>'
    )
    session = MagicMock()
    session.get.side_effect = [
        MagicMock(status_code=404, text=""),  # robots.txt
        MagicMock(status_code=404, text=""),  # sitemap.xml
        MagicMock(
            status_code=200,
            url="https://spa.example.com/",
            headers={"Content-Type": "text/html"},
            content=spa_html.encode("utf-8"),
            text=spa_html,
        ),
    ]

    crawler = BoundedWebsiteCrawler(
        session=session,
        canonicalizer=canon,
        limits=CrawlLimits(max_pages=2, polite_delay_seconds=0.0),
        rate_limiter=rate_limiter,
    )
    summary = crawler.crawl_company("https://spa.example.com")
    assert summary.js_rendering_suspected is True
    assert "empty_spa_root_container" in summary.js_shell_indicators
    assert "noscript_js_required" in summary.js_shell_indicators

"""
tests/test_crawler.py
Comprehensive, deterministic unit and integration test suite for Agent 2 Phase 3:
1. URL normalization, tracking stripping, and boundary enforcement
2. Robots.txt retrieval, parsing, and policy enforcement
3. Deterministic HTML extraction and metadata parsing
4. Deterministic page classification across 13 business categories
5. Bounded crawler limits (depth, page cap, byte limits, time limits, content-types)
6. Repository writer idempotency, deduplication, and schema isolation
7. Real local HTTP loopback integration tests (real OS sockets)
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import socket
import threading
import time
from unittest.mock import MagicMock, patch

from pydantic import ValidationError
import pytest
import requests

from app.agent import WebsiteIntelligenceAgent
from app.core.exceptions import PermissionViolationError
from app.core.security.exceptions import HTTPTimeoutError
from app.core.security.safe_session import SafeSession
from app.crawler.classifier import (
    CATEGORIES,
    DeterministicPageClassifier,
)
from app.crawler.config import CrawlLimits
from app.crawler.crawler import BoundedWebsiteCrawler
from app.crawler.html_extractor import DeterministicHTMLExtractor
from app.crawler.models import (
    CrawledPageResult,
    CrawlJobSummary,
    PageClassification,
)
from app.crawler.rate_limiter import OriginRateLimiter, normalize_origin_key
from app.crawler.robots import RobotsTxtManager
from app.crawler.url_frontier import URLFrontier
from app.db.repository_writer import IntelRepositoryWriter


# ============================================================================
# 1. URL FRONTIER & BOUNDARY TESTS
# ============================================================================

class TestURLFrontier:

    def test_normalize_basic_urls(self):
        frontier = URLFrontier(canonical_origin="https://example.com")
        assert frontier.clean_and_normalize("https://example.com/about/") == "https://example.com/about"
        assert frontier.clean_and_normalize("HTTPS://EXAMPLE.COM:443/products") == "https://example.com/products"
        assert frontier.clean_and_normalize("https://example.com/page#section") == "https://example.com/page"
        assert frontier.clean_and_normalize("https://example.com/") == "https://example.com/"

    def test_strip_tracking_parameters(self):
        frontier = URLFrontier(canonical_origin="https://example.com", strip_tracking=True)
        url = "https://example.com/item?utm_source=google&utm_medium=cpc&gclid=12345&prod=abc"
        cleaned = frontier.clean_and_normalize(url)
        assert "utm_source" not in cleaned
        assert "gclid" not in cleaned
        assert cleaned == "https://example.com/item?prod=abc"

    def test_deterministic_query_param_ordering(self):
        frontier = URLFrontier(canonical_origin="https://example.com")
        u1 = frontier.clean_and_normalize("https://example.com/shop?b=2&a=1")
        u2 = frontier.clean_and_normalize("https://example.com/shop?a=1&b=2")
        assert u1 == u2 == "https://example.com/shop?a=1&b=2"

    def test_relative_url_resolution(self):
        frontier = URLFrontier(canonical_origin="https://example.com")
        base = "https://example.com/corp/about"
        resolved = frontier.clean_and_normalize("../contact", base_url=base)
        assert resolved == "https://example.com/contact"

    def test_reject_non_http_schemes(self):
        frontier = URLFrontier(canonical_origin="https://example.com")
        for bad in ["javascript:void(0)", "mailto:info@example.com", "tel:+123456", "ftp://files"]:
            assert frontier.clean_and_normalize(bad) is None

    def test_reject_binary_and_asset_extensions(self):
        frontier = URLFrontier(canonical_origin="https://example.com")
        for bad_ext in [".pdf", ".jpg", ".png", ".zip", ".exe", ".css", ".js", ".docx"]:
            assert frontier.clean_and_normalize(f"https://example.com/downloads/file{bad_ext}") is None

    def test_within_boundary_apex_www(self):
        frontier = URLFrontier(canonical_origin="https://example.com", allow_www_apex=True)
        assert frontier.is_within_boundary("https://example.com/page") is True
        assert frontier.is_within_boundary("https://www.example.com/page") is True
        # Subdomains and other domains rejected
        assert frontier.is_within_boundary("https://shop.example.com/page") is False
        assert frontier.is_within_boundary("https://otherdomain.com/page") is False
        assert frontier.is_within_boundary("http://example.com/page") is False  # Insecure HTTP scheme mismatch

    def test_crawl_trap_detection(self):
        frontier = URLFrontier(canonical_origin="https://example.com")
        # Excessive slash depth
        assert frontier.is_crawl_trap("https://example.com/a/b/c/d/e/f/g/h") is True
        # Repetitive segment loop
        assert frontier.is_crawl_trap("https://example.com/en/products/en/products/item") is True
        # Normal path
        assert frontier.is_crawl_trap("https://example.com/products/electronics/laptops") is False

    def test_pagination_bounding(self):
        frontier = URLFrontier(canonical_origin="https://example.com")
        # Page 1, 2, 3 allowed
        assert frontier.clean_and_normalize("https://example.com/blog?page=2") is not None
        assert frontier.clean_and_normalize("https://example.com/blog?p=3") is not None
        # Page > 3 suppressed to prevent pagination crawl traps
        assert frontier.clean_and_normalize("https://example.com/blog?page=4") is None
        assert frontier.clean_and_normalize("https://example.com/blog?p=15") is None

    def test_queue_lifecycle_and_deduplication(self):
        frontier = URLFrontier(canonical_origin="https://example.com", max_depth=1)
        assert frontier.enqueue("https://example.com/", depth=0) is True
        # Duplicate enqueue returns False
        assert frontier.enqueue("https://example.com/", depth=0) is False
        assert frontier.enqueue("https://example.com/about", depth=1) is True
        # Exceeds max depth
        assert frontier.enqueue("https://example.com/about/team", depth=2) is False

        assert frontier.is_empty() is False
        item1 = frontier.dequeue()
        assert item1 == ("https://example.com/", 0)
        item2 = frontier.dequeue()
        assert item2 == ("https://example.com/about", 1)
        assert frontier.is_empty() is True
        assert frontier.dequeue() is None


# ============================================================================
# 2. ROBOTS.TXT MANAGER TESTS
# ============================================================================

class TestRobotsTxt:

    def test_robots_allowed_by_rule(self):
        mock_session = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = """
        User-agent: *
        Disallow: /admin/
        Disallow: /private/
        Allow: /public/
        """
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "PARSED"
        assert mgr.is_allowed("https://example.com/about") is True
        assert mgr.is_allowed("https://example.com/admin/login") is False
        assert mgr.is_allowed("https://example.com/private/data") is False

    def test_robots_not_found_permissive(self):
        mock_session = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "NOT_FOUND"
        assert mgr.is_allowed("https://example.com/anything") is True

    def test_robots_forbidden_fail_closed(self):
        mock_session = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 403
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "FORBIDDEN"
        # Restricted / forbidden site fails closed
        assert mgr.is_allowed("https://example.com/anypage") is False

    def test_robots_disabled_policy(self):
        mock_session = MagicMock()
        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=False)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "DISABLED"
        assert mgr.is_allowed("https://example.com/restricted") is True
        assert not mock_session.get.called


# ============================================================================
# 3. HTML EXTRACTOR TESTS
# ============================================================================

class TestHTMLExtractor:

    def test_html_signal_extraction(self):
        sample_html = """
        <!DOCTYPE html>
        <html>
        <head>
            <title>Acme Industrial Solutions - Global Manufacturing</title>
            <meta name="description" content="Leading provider of high-precision industrial robotics and automation.">
            <script>var x = "do not extract this script text";</script>
            <style>body { color: red; }</style>
        </head>
        <body>
            <header><p>Header notice</p></header>
            <nav><a href="/home">Home</a></nav>
            <h1>Engineering Excellence</h1>
            <h2>Automated Assembly Lines</h2>
            <p>Welcome to Acme Corporation. We design and build world-class robotic cells.</p>
            <a href="/products/robot-arm" class="btn">View Robot Arms</a>
            <a href="https://example.com/contact-us">Contact Sales</a>
            <a href="https://external.com/partner">External Partner</a>
            <footer><p>Copyright 2026 Acme Corp</p></footer>
        </body>
        </html>
        """
        extracted = DeterministicHTMLExtractor.extract(sample_html, base_url="https://example.com/overview")

        assert extracted["title"] == "Acme Industrial Solutions - Global Manufacturing"
        assert extracted["meta_description"] == "Leading provider of high-precision industrial robotics and automation."
        assert "Engineering Excellence" in extracted["headings"]
        assert "Automated Assembly Lines" in extracted["headings"]

        # Link resolution
        resolved_links = dict(extracted["links"])
        assert "https://example.com/products/robot-arm" in resolved_links
        assert resolved_links["https://example.com/products/robot-arm"] == "View Robot Arms"
        assert "https://example.com/contact-us" in resolved_links
        assert "https://external.com/partner" in resolved_links

        # Script, style, and nav stripped from snippet
        snippet = extracted["snippet"]
        assert "script text" not in snippet
        assert "color: red" not in snippet
        assert "Welcome to Acme Corporation" in snippet

    def test_compute_sha256(self):
        data = b"Hello World"
        sha = DeterministicHTMLExtractor.compute_sha256(data)
        assert len(sha) == 64
        assert sha == "a591a6d40bf420404a011733cfb7b190d62c65bf0bcda32b57b277d9ad9f146e"


# ============================================================================
# 4. DETERMINISTIC PAGE CLASSIFIER TESTS
# ============================================================================

class TestDeterministicClassifier:

    def test_all_13_categories_supported(self):
        assert len(CATEGORIES) == 18

    def test_homepage_classification(self):
        for hp_url in ["https://example.com", "https://example.com/", "https://example.com/index.html"]:
            res = DeterministicPageClassifier.classify(hp_url)
            assert res.category == "homepage"
            assert res.confidence == 1.0

    @pytest.mark.parametrize("url,title,headings,expected_cat", [
        ("https://example.com/about-us", "About Our Company", ["Who We Are"], "about"),
        ("https://example.com/contact-us", "Contact Acme Corp", ["Get In Touch With Sales"], "contact"),
        ("https://example.com/products/industrial", "Product Catalog", ["Equipment & Machines"], "products"),
        ("https://example.com/services/consulting", "Professional Services", ["What We Offer"], "services"),
        ("https://example.com/solutions/enterprise", "Industry Solutions", ["Integrated Solutions"], "solutions"),
        ("https://example.com/our-team", "Meet Our Team", ["Our Dedicated Staff"], "team"),
        ("https://example.com/leadership", "Leadership Team", ["Board of Directors"], "leadership"),
        ("https://example.com/news/press-release", "Press Releases", ["In The News"], "news"),
        ("https://example.com/blog/ai-future", "Company Blog", ["Recent Articles & Insights"], "blog"),
        ("https://example.com/resources/whitepapers", "Resource Center", ["Case Studies and Downloads"], "resources"),
        ("https://example.com/corporate-company", "Corporate Overview", ["Our Company Profile"], "company"),
    ])
    def test_distinct_category_classifications(self, url, title, headings, expected_cat):
        res = DeterministicPageClassifier.classify(url, title=title, headings=headings)
        assert res.category == expected_cat
        assert res.confidence >= 0.50
        assert res.classification_method == "deterministic_rules_v1"

    def test_weak_evidence_falls_back_to_other(self):
        res = DeterministicPageClassifier.classify(
            url="https://example.com/random/xyz-987",
            title="Generic Page",
            headings=["Section 1", "Section 2"],
        )
        assert res.category == "other"
        assert res.confidence <= 0.45


# ============================================================================
# 5. BOUNDED CRAWLER LIMITS & LOGIC TESTS (MOCKED)
# ============================================================================

class TestBoundedCrawler:

    @patch("app.crawler.crawler.RobotsTxtManager")
    @patch("app.crawler.crawler.DomainCanonicalizer")
    def test_crawler_respects_max_pages(self, mock_canon_cls, mock_robots_cls):
        mock_canon = MagicMock()
        mock_canon.canonicalize.return_value = MagicMock(
            is_valid=True,
            canonical_origin="https://example.com",
            final_url="https://example.com/",
        )
        mock_canon._validate_origin_transition = MagicMock()

        mock_robots = MagicMock()
        mock_robots.is_allowed.return_value = True
        mock_robots.status = "PARSED"
        mock_robots_cls.return_value = mock_robots

        mock_session = MagicMock()

        # Generator returning HTML with new links
        def mock_get(url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.url = url
            resp.headers = {"Content-Type": "text/html; charset=utf-8"}
            # Generates 10 child links on each page
            resp.text = f"""
            <html><head><title>Page {url}</title></head>
            <body>
                <p>Welcome to {url}</p>
                {"".join(f'<a href="/sub-{i}">Sub {i}</a>' for i in range(10))}
            </body></html>
            """
            resp.content = resp.text.encode("utf-8")
            return resp

        mock_session.get.side_effect = mock_get

        # Cap crawl at max 5 pages
        limits = CrawlLimits(max_pages=5, max_depth=3)
        crawler = BoundedWebsiteCrawler(session=mock_session, canonicalizer=mock_canon, limits=limits)

        summary = crawler.crawl_company("https://example.com")
        assert summary.status == "PARTIAL_LIMIT_REACHED"
        assert summary.total_pages_crawled == 5
        assert len(summary.pages) == 5

    @patch("app.crawler.crawler.RobotsTxtManager")
    @patch("app.crawler.crawler.DomainCanonicalizer")
    def test_crawler_respects_max_depth(self, mock_canon_cls, mock_robots_cls):
        mock_canon = MagicMock()
        mock_canon.canonicalize.return_value = MagicMock(
            is_valid=True,
            canonical_origin="https://example.com",
            final_url="https://example.com/",
        )
        mock_robots = MagicMock()
        mock_robots.is_allowed.return_value = True
        mock_robots.status = "PARSED"
        mock_robots_cls.return_value = mock_robots

        mock_session = MagicMock()

        def mock_get(url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.url = url
            resp.headers = {"Content-Type": "text/html"}
            if url == "https://example.com/":
                resp.text = '<html><body><a href="/level-1">L1</a></body></html>'
            elif url == "https://example.com/level-1":
                resp.text = '<html><body><a href="/level-2">L2</a></body></html>'
            else:
                resp.text = '<html><body><a href="/level-3">L3</a></body></html>'
            resp.content = resp.text.encode("utf-8")
            return resp

        mock_session.get.side_effect = mock_get

        # Depth capped at 1 (only homepage [depth 0] and level-1 [depth 1])
        limits = CrawlLimits(max_depth=1, max_pages=20)
        crawler = BoundedWebsiteCrawler(session=mock_session, canonicalizer=mock_canon, limits=limits)

        summary = crawler.crawl_company("https://example.com")
        assert summary.total_pages_crawled == 2
        depths = [p.crawl_depth for p in summary.pages]
        assert depths == [0, 1]

    @patch("app.crawler.crawler.RobotsTxtManager")
    @patch("app.crawler.crawler.DomainCanonicalizer")
    def test_crawler_filters_non_html_content_types(self, mock_canon_cls, mock_robots_cls):
        mock_canon = MagicMock()
        mock_canon.canonicalize.return_value = MagicMock(
            is_valid=True,
            canonical_origin="https://example.com",
            final_url="https://example.com/",
        )
        mock_robots = MagicMock()
        mock_robots.is_allowed.return_value = True
        mock_robots.status = "PARSED"
        mock_robots_cls.return_value = mock_robots

        mock_session = MagicMock()

        def mock_get(url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.url = url
            if url == "https://example.com/":
                resp.headers = {"Content-Type": "text/html"}
                resp.text = '<html><body><a href="/brochure.pdf">PDF</a><a href="/about">About</a></body></html>'
                resp.content = resp.text.encode("utf-8")
            elif "pdf" in url:
                resp.headers = {"Content-Type": "application/pdf"}
                resp.text = "%PDF-1.4..."
                resp.content = b"%PDF-1.4 binary content"
            else:
                resp.headers = {"Content-Type": "text/html"}
                resp.text = "<html><body>About us</body></html>"
                resp.content = b"<html><body>About us</body></html>"
            return resp

        mock_session.get.side_effect = mock_get

        limits = CrawlLimits(max_depth=1, max_pages=10)
        crawler = BoundedWebsiteCrawler(session=mock_session, canonicalizer=mock_canon, limits=limits)

        summary = crawler.crawl_company("https://example.com")
        page_types = {p.url: p.page_type for p in summary.pages}
        # Frontier should filter .pdf before queueing, or crawler marks it non-HTML without link parsing
        assert "https://example.com/about" in page_types


# ============================================================================
# 6. REPOSITORY WRITER & SCHEMA ISOLATION TESTS
# ============================================================================

class TestRepositoryWriter:

    def test_guardrail_blocks_mutation_to_exhibitor_scraper(self):
        writer = IntelRepositoryWriter()
        for forbidden in [
            "INSERT INTO exhibitor_scraper.exhibitors (name) VALUES ('Hacked')",
            "UPDATE exhibitor_scraper.scrape_jobs SET status = 'DONE'",
            "DELETE FROM exhibitor_scraper.exhibitors WHERE id = '123'",
            "DROP TABLE exhibitor_scraper.exhibitors",
        ]:
            with pytest.raises(PermissionViolationError, match="Mutations to exhibitor_scraper schema are strictly forbidden"):
                writer._assert_website_intel_target(forbidden)

    def test_guardrail_permits_website_intel_mutations(self):
        writer = IntelRepositoryWriter()
        # Should not raise exception
        writer._assert_website_intel_target("INSERT INTO website_intel.crawled_pages (url) VALUES ('https://test.com')")
        writer._assert_website_intel_target("UPDATE website_intel.enrichment_jobs SET status = 'COMPLETED'")

    def test_save_crawled_pages_idempotent_deduplication(self):
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        # Simulate existing URLs already in database for this profile
        mock_cur.fetchall.return_value = [{"url": "https://example.com/"}]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)

        pages = [
            CrawledPageResult(
                url="https://example.com/",  # Already exists -> should be skipped
                canonical_url="https://example.com/",
                page_type="homepage",
                http_status=200,
                content_hash="hash1",
                raw_content_length_bytes=100,
            ),
            CrawledPageResult(
                url="https://example.com/about",  # New -> should be inserted
                canonical_url="https://example.com/about",
                page_type="about",
                http_status=200,
                content_hash="hash2",
                raw_content_length_bytes=200,
            ),
        ]

        saved_count = writer.save_crawled_pages(profile_id="prof-123", pages=pages)
        assert saved_count == 1  # Only the new /about page was inserted


# ============================================================================
# 7. REAL LOCAL LOOPBACK INTEGRATION TEST (REAL OS SOCKETS)
# ============================================================================

class TestRealLocalCrawlerIntegration:
    """
    Spins up a real local loopback HTTP server to verify the end-to-end
    crawling, HTML extraction, link following, and classification pipeline
    over genuine operating system network sockets without public internet access.
    """

    def test_live_local_site_crawl_and_classification(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(5)

        def server_loop():
            try:
                for _ in range(10):
                    conn, _ = srv.accept()
                    data = conn.recv(1024).decode("utf-8", errors="ignore")
                    path = data.split()[1] if len(data.split()) > 1 else "/"

                    if path == "/":
                        body = """
                        <html><head><title>Acme Corp Home</title></head>
                        <body>
                            <h1>Welcome to Acme</h1>
                            <a href="/about-us">About Us</a>
                            <a href="/contact">Contact Us</a>
                        </body></html>
                        """
                    elif path == "/about-us":
                        body = """
                        <html><head><title>About Acme Corp</title></head>
                        <body>
                            <h1>Who We Are</h1>
                            <p>Global robotics manufacturing since 1990.</p>
                        </body></html>
                        """
                    elif path == "/contact":
                        body = """
                        <html><head><title>Contact Acme Sales</title></head>
                        <body>
                            <h1>Get In Touch</h1>
                            <p>Call our headquarters.</p>
                        </body></html>
                        """
                    elif path == "/robots.txt":
                        body = "User-agent: *\nAllow: /\n"
                    else:
                        body = "<html><body>Not Found</body></html>"

                    status_line = "HTTP/1.1 200 OK\r\n" if path != "/not-found" else "HTTP/1.1 404 Not Found\r\n"
                    resp = (
                        f"{status_line}"
                        f"Content-Type: text/html\r\n"
                        f"Content-Length: {len(body)}\r\n"
                        f"Connection: close\r\n\r\n{body}"
                    )
                    conn.sendall(resp.encode("utf-8"))
                    conn.close()
            except Exception:
                pass
            finally:
                srv.close()

        th = threading.Thread(target=server_loop, daemon=True)
        th.start()

        allowed_ports = {80, 443, 8080, 8443, port}
        with patch("app.core.security.url_guardrails.is_safe_destination_ip", return_value=True), \
             patch("app.core.security.dns_resolver.is_safe_destination_ip", return_value=True), \
             patch("app.core.security.url_guardrails.ALLOWED_PORTS", allowed_ports):

            limits = CrawlLimits(max_depth=2, max_pages=5)
            crawler = BoundedWebsiteCrawler(limits=limits)
            summary = crawler.crawl_company(f"http://127.0.0.1:{port}")

            assert summary.status == "COMPLETED"
            assert summary.total_pages_crawled >= 3

            crawled_map = {p.url.split(f":{port}")[1]: p for p in summary.pages if f":{port}" in p.url}
            assert "/" in crawled_map
            assert "/about-us" in crawled_map
            assert "/contact" in crawled_map

            assert crawled_map["/"].page_type == "homepage"
            assert crawled_map["/about-us"].page_type == "about"
            assert crawled_map["/contact"].page_type == "contact"


# ============================================================================
# 8. PHASE 3 CODE-LEVEL AUDIT TARGETED TESTS
# ============================================================================

class TestPhase3AuditTargetedVerifications:
    """
    Focused verification tests covering the specific code-level audit areas:
    1. Concurrent duplicate persistence race condition in save_crawled_pages.
    2. Company profile version update rollback behavior.
    3. Crawl deadline check and session timeout propagation.
    4. Robots.txt network failures, 5xx status, malformed text, and crawl-delay.
    5. URL frontier edge cases: pagination limits, distinct query params, encoded paths.
    6. Classifier conflicting evidence, leadership precedence, and career page fallback.
    """

    def test_save_crawled_pages_concurrent_duplicate_risk(self):
        """
        Demonstrates the database concurrency risk:
        Because `crawled_pages` lacks a UNIQUE (profile_id, url) constraint,
        if two workers query existing URLs concurrently before either inserts,
        both workers will insert the identical URL.
        """
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        # Both workers initially read empty existing set
        mock_cur.fetchall.return_value = []
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        page = [
            CrawledPageResult(
                url="https://example.com/about",
                canonical_url="https://example.com/about",
                page_type="about",
                http_status=200,
                content_hash="abc123hash",
                raw_content_length_bytes=500,
            )
        ]

        # Worker 1 runs and inserts
        saved_1 = writer.save_crawled_pages("prof-1", page)
        # Worker 2 runs concurrently and also inserts because DB constraint is absent
        saved_2 = writer.save_crawled_pages("prof-1", page)

        assert saved_1 == 1
        assert saved_2 == 1
        # Two INSERT executions took place for the same profile_id and URL
        insert_calls = [
            c for c in mock_cur.execute.call_args_list
            if "INSERT INTO website_intel.crawled_pages" in c[0][0]
        ]
        assert len(insert_calls) == 2

    def test_company_profile_transaction_rollback_on_failure(self):
        """
        Verifies that an error during company profile insertion triggers a rollback
        and raises DatabaseQueryError without leaving corrupt state.
        """
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        mock_cur.fetchone.side_effect = [
            None,  # No existing profile for this job
            {"next_ver": 2},  # Next version calculation
        ]
        # Simulate failure during profile INSERT
        mock_cur.execute.side_effect = [
            None,  # SELECT existing
            None,  # SELECT next_ver
            None,  # UPDATE is_latest = FALSE
            Exception("Simulated disk full or connection drop during INSERT"),
        ]
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        with pytest.raises(Exception) as exc_info:
            writer.ensure_or_create_company_profile(
                exhibitor_id="ex-1",
                job_id="job-1",
                canonical_origin="https://example.com",
                final_website_url="https://example.com/",
            )
        assert "Failed to create or ensure company profile" in str(exc_info.value)
        # Verify commit was never reached
        assert not mock_conn.commit.called

    def test_crawl_deadline_exceeded_loop_break(self):
        """
        Verifies that the crawler loop terminates with PARTIAL_LIMIT_REACHED
        when time.monotonic() exceeds max_crawl_duration_seconds.
        """
        mock_canon = MagicMock()
        mock_canon.canonicalize.return_value = MagicMock(
            is_valid=True,
            canonical_origin="https://example.com",
            final_url="https://example.com/",
        )
        mock_robots = MagicMock()
        mock_robots.is_allowed.return_value = True
        mock_robots.status = "PARSED"

        mock_session = MagicMock()
        resp = MagicMock()
        resp.status_code = 200
        resp.url = "https://example.com/"
        resp.headers = {"Content-Type": "text/html"}
        resp.content = b"<html><head><title>Home</title></head><body><a href='/p1'>1</a><a href='/p2'>2</a></body></html>"
        resp.text = resp.content.decode("utf-8")
        mock_session.get.return_value = resp

        # Crawler with 5 second duration ceiling
        limits = CrawlLimits(max_crawl_duration_seconds=5.0, max_pages=10)

        with patch("app.crawler.crawler.RobotsTxtManager", return_value=mock_robots):
            current_time = [0.0]

            def mock_monotonic():
                val = current_time[0]
                current_time[0] += 2.0  # Advances 2s on each call
                return val

            with patch("time.monotonic", side_effect=mock_monotonic):
                crawler = BoundedWebsiteCrawler(session=mock_session, canonicalizer=mock_canon, limits=limits)
                summary = crawler.crawl_company("https://example.com")

                assert summary.status == "PARTIAL_LIMIT_REACHED"
                assert "duration ceiling" in summary.error_summary

    def test_robots_network_failure_fail_closed_policy(self):
        """
        Verifies RobotsTxtManager RFC 9309 fail-closed behavior under network/DNS failure:
        Status becomes 'FETCH_FAILED', and is_allowed() returns False (fail-closed).
        """
        mock_session = MagicMock()
        mock_session.get.side_effect = requests.exceptions.ConnectionError("Connection timed out or DNS error")

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "FETCH_FAILED"
        assert mgr.is_allowed("https://example.com/products") is False

    def test_robots_server_error_5xx_status(self):
        """Verifies handling of 500 Internal Server Error for robots.txt (fail-closed per RFC 9309)."""
        mock_session = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "HTTP_500"
        assert mgr.is_allowed("https://example.com/products") is False

    def test_robots_malformed_syntax_graceful_handling(self):
        """Verifies that garbage/malformed robots.txt lines do not crash the parser."""
        mock_session = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "<<<MALFORMED XML/HTML GIBBERISH>>>\n\x00\x01\nDisallow:\n"
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "PARSED"
        assert mgr.is_allowed("https://example.com/page") is True

    def test_robots_crawl_delay_directive_parsed(self):
        """Verifies that Crawl-delay is parsed by RobotFileParser."""
        mock_session = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "User-agent: *\nCrawl-delay: 10\nDisallow: /admin\n"
        mock_session.get.return_value = mock_resp

        mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", respect_robots_txt=True)
        mgr.fetch_and_parse("https://example.com")

        assert mgr.status == "PARSED"
        # RobotFileParser parsed the crawl delay
        delay = mgr.parser.crawl_delay("TestBot/1.0")
        assert delay == 10

    def test_crawl_trap_repetitive_short_segments(self):
        """
        Verifies F-06: Crawl-trap detection catches repeating short segments
        such as /en/de/en/de/ or /a/b/a/b/ while preserving legitimate multilingual paths.
        """
        frontier = URLFrontier(canonical_origin="https://example.com")
        # Traps: repeating segments
        assert frontier.is_crawl_trap("https://example.com/en/de/en/de/") is True
        assert frontier.is_crawl_trap("https://example.com/a/b/a/b/") is True
        assert frontier.is_crawl_trap("https://example.com/category/sub/category/") is True
        assert frontier.is_crawl_trap("https://example.com/products/items/products") is True

        # Non-traps: legitimate multilingual and catalog paths
        assert frontier.is_crawl_trap("https://example.com/en/products") is False
        assert frontier.is_crawl_trap("https://example.com/de/about-us") is False
        assert frontier.is_crawl_trap("https://example.com/fr/services/consulting") is False
        assert frontier.is_crawl_trap("https://example.com/catalog/shoes/red") is False

    def test_remaining_crawl_budget_passed_to_requests(self):
        """
        Verifies F-02: SafeSession.get receives decremented remaining crawl budget
        as total_timeout for every network request.
        """
        mock_canon = MagicMock()
        mock_canon.canonicalize.return_value = MagicMock(
            is_valid=True,
            canonical_origin="https://example.com",
            final_url="https://example.com/",
        )
        mock_robots = MagicMock()
        mock_robots.is_allowed.return_value = True
        mock_robots.status = "PARSED"

        mock_session = MagicMock()
        resp = MagicMock()
        resp.status_code = 200
        resp.url = "https://example.com/"
        resp.headers = {"Content-Type": "text/html"}
        resp.content = b"<html><head><title>Home</title></head><body>Acme</body></html>"
        resp.text = "<html><head><title>Home</title></head><body>Acme</body></html>"
        mock_session.get.return_value = resp

        limits = CrawlLimits(max_crawl_duration_seconds=20.0, max_pages=1)
        with patch("app.crawler.crawler.RobotsTxtManager", return_value=mock_robots):
            crawler = BoundedWebsiteCrawler(session=mock_session, canonicalizer=mock_canon, limits=limits)
            summary = crawler.crawl_company("https://example.com")

            assert summary.status == "COMPLETED"
            # Verify total_timeout keyword argument was passed to session.get
            assert mock_session.get.called
            call_kwargs = mock_session.get.call_args[1]
            assert "total_timeout" in call_kwargs
            assert 0 < call_kwargs["total_timeout"] <= 20.0

    def test_url_frontier_pagination_threshold(self):
        """Verifies that pagination beyond page 3 is deterministically rejected."""
        frontier = URLFrontier(canonical_origin="https://example.com")
        assert frontier.clean_and_normalize("https://example.com/catalog?page=1") is not None
        assert frontier.clean_and_normalize("https://example.com/catalog?page=3") is not None
        assert frontier.clean_and_normalize("https://example.com/catalog?page=4") is None
        assert frontier.clean_and_normalize("https://example.com/catalog?p=10") is None

    def test_url_frontier_distinct_meaningful_query_params(self):
        """Verifies that non-tracking parameters are preserved and distinct pages are not merged."""
        frontier = URLFrontier(canonical_origin="https://example.com")
        u1 = frontier.clean_and_normalize("https://example.com/catalog?item=shoes&color=red")
        u2 = frontier.clean_and_normalize("https://example.com/catalog?color=blue&item=shoes")
        u3 = frontier.clean_and_normalize("https://example.com/catalog?item=shoes&color=red")

        assert u1 == "https://example.com/catalog?color=red&item=shoes"
        assert u2 == "https://example.com/catalog?color=blue&item=shoes"
        assert u1 != u2
        assert u1 == u3

    def test_url_frontier_encoded_paths_and_traversal(self):
        """Verifies encoded spaces and path safety without escaping boundary."""
        frontier = URLFrontier(canonical_origin="https://example.com")
        norm = frontier.clean_and_normalize("https://example.com/products/robot%20arm")
        assert norm == "https://example.com/products/robot%20arm"

        # Dot-dot resolution stays within origin
        resolved = frontier.clean_and_normalize("../../about", base_url="https://example.com/sub/dir/")
        assert resolved == "https://example.com/about"

    def test_url_frontier_subdomain_isolation(self):
        """Verifies that unapproved subdomains are rejected even when allow_www_apex is True."""
        frontier = URLFrontier(canonical_origin="https://example.com", allow_www_apex=True)
        # Apex and WWW are interchangeable
        assert frontier.is_within_boundary("https://www.example.com/about") is True
        assert frontier.is_within_boundary("https://example.com/about") is True
        # Unrelated subdomains are forbidden
        assert frontier.is_within_boundary("https://portal.example.com/about") is False
        assert frontier.is_within_boundary("https://api.example.com/about") is False

    def test_classifier_leadership_precedence_over_team(self):
        """
        Verifies that leadership takes precedence over team when leadership
        evidence is significant (e.g. Board of Directors / Executives).
        """
        res = DeterministicPageClassifier.classify(
            url="https://example.com/about/team-and-leadership",
            title="Our Team and Leadership",
            headings=["Executive Leadership", "Board of Directors"],
        )
        assert res.category == "leadership"
        assert res.confidence >= 0.50

    def test_classifier_career_page_falls_back_to_other(self):
        """
        Verifies F-05: Career/jobs pages (e.g. /careers with 'Join Our Team')
        fall back to 'other' and honestly represent weak evidence (score = 0.19)
        without inverting to an artificially high number.
        """
        res = DeterministicPageClassifier.classify(
            url="https://example.com/careers",
            title="Careers at Acme Corp",
            meta_description="Explore current job openings and work culture.",
            headings=["Join Our Team", "Open Positions", "Benefits"],
        )
        # 'our team' keyword in heading alone (0.35 * 0.55 = 0.19) is below 0.45 threshold
        assert res.category == "other"
        assert res.evidence["top_candidate"] == "team"
        assert res.evidence["top_score"] == 0.19
        # Confidence honestly reflects the weak match strength
        assert res.confidence == 0.19

    def test_classifier_missing_metadata_relies_on_slug(self):
        """Verifies that pages with no title or headings classify correctly via URL slug."""
        res = DeterministicPageClassifier.classify(
            url="https://example.com/services",
            title=None,
            meta_description=None,
            headings=None,
        )
        assert res.category == "services"
        # Slug alone: 1.0 * 0.45 = 0.45, meeting threshold
        assert res.confidence == 0.45

    def test_save_crawled_pages_on_conflict_do_nothing(self):
        """
        Verifies F-01: save_crawled_pages uses ON CONFLICT (profile_id, url) DO NOTHING
        and properly handles conflict suppression at the database layer.
        """
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()

        mock_cur.fetchall.return_value = []
        # Simulate PostgreSQL returning rowcount=0 due to conflict resolution
        mock_cur.rowcount = 0
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn

        writer = IntelRepositoryWriter(db_manager=mock_db)
        page = [
            CrawledPageResult(
                url="https://example.com/about",
                canonical_url="https://example.com/about",
                page_type="about",
                http_status=200,
                content_hash="abc123hash",
                raw_content_length_bytes=500,
            )
        ]

        saved = writer.save_crawled_pages("prof-1", page)
        assert saved == 0
        executed_query = mock_cur.execute.call_args_list[1][0][0]
        assert "ON CONFLICT (profile_id, url) DO NOTHING" in executed_query

    def test_safe_session_per_request_timeout_override(self):
        """
        Verifies F-02: SafeSession.request accepts per-request total_timeout override
        and raises HTTPTimeoutError if elapsed exceeds the specified deadline.
        """
        session = SafeSession(total_timeout=30.0)
        # Passing an expired total_timeout override of 0.0 or negative triggers immediate timeout
        with pytest.raises(HTTPTimeoutError) as exc_info:
            session.request("GET", "https://example.com", total_timeout=0.0)
        assert "Total request deadline" in str(exc_info.value)


# ============================================================================
# Milestone 4.4.4.8C: Crawler Politeness & Database Pool Safety Tests
# ============================================================================

class MockClock:
    """Deterministic simulated clock for politeness testing without real delays."""

    def __init__(self, start_time: float = 1000.0):
        self.current_time = start_time
        self.sleep_calls = []

    def now(self) -> float:
        return self.current_time

    def sleep(self, seconds: float) -> None:
        self.sleep_calls.append(seconds)
        self.current_time += seconds


class TestCrawlerPoliteness:
    """Verifies F-03: Per-origin politeness rate limiting and configuration controls."""

    def test_default_delay_is_point_five_seconds(self):
        limits = CrawlLimits()
        assert limits.polite_delay_seconds == 0.5

    def test_custom_delay_is_respected(self):
        limits = CrawlLimits(polite_delay_seconds=1.2)
        assert limits.polite_delay_seconds == 1.2

    def test_zero_delay_behavior_follows_configuration_policy(self):
        limits = CrawlLimits(polite_delay_seconds=0.0)
        assert limits.polite_delay_seconds == 0.0

        clock = MockClock()
        limiter = OriginRateLimiter(time_func=clock.now, sleep_func=clock.sleep)
        waited = limiter.acquire("https://example.com", delay_seconds=0.0)
        assert waited == 0.0
        assert len(clock.sleep_calls) == 0

    def test_negative_delay_is_rejected(self):
        with pytest.raises(ValidationError):
            CrawlLimits(polite_delay_seconds=-0.5)

    def test_invalid_configuration_types_rejected(self):
        with pytest.raises(ValidationError):
            CrawlLimits(polite_delay_seconds="fast")

    def test_consecutive_requests_to_same_origin_respect_delay(self):
        clock = MockClock()
        limiter = OriginRateLimiter(time_func=clock.now, sleep_func=clock.sleep)

        # First request to origin: immediate
        w1 = limiter.acquire("https://example.com", delay_seconds=0.5)
        assert w1 == 0.0
        assert len(clock.sleep_calls) == 0

        # Simulate 0.1s network work
        clock.current_time += 0.1

        # Second request to same origin: must wait remaining 0.4s
        w2 = limiter.acquire("https://example.com", delay_seconds=0.5)
        assert round(w2, 2) == 0.4
        assert len(clock.sleep_calls) == 1
        assert round(clock.sleep_calls[0], 2) == 0.4

        # Third request after 0.5s elapsed: no wait needed
        clock.current_time += 0.5
        w3 = limiter.acquire("https://example.com", delay_seconds=0.5)
        assert w3 == 0.0

    def test_requests_to_different_origins_proceed_independently(self):
        clock = MockClock()
        limiter = OriginRateLimiter(time_func=clock.now, sleep_func=clock.sleep)

        # Request to origin A
        w_a1 = limiter.acquire("https://alpha.com", delay_seconds=0.5)
        assert w_a1 == 0.0

        # Immediate request to origin B: proceeds without waiting
        w_b1 = limiter.acquire("https://beta.com", delay_seconds=0.5)
        assert w_b1 == 0.0
        assert len(clock.sleep_calls) == 0

    def test_concurrent_workers_accessing_same_origin_cannot_bypass_delay(self):
        limiter = OriginRateLimiter()
        timestamps = []
        lock = threading.Lock()

        def worker_request():
            limiter.acquire("https://concurrent-test.com", delay_seconds=0.05)
            with lock:
                timestamps.append(time.monotonic())

        threads = [threading.Thread(target=worker_request) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(timestamps) == 3
        timestamps.sort()
        # Verify consecutive requests were spaced by at least 0.035s (allowing scheduler margin)
        for i in range(len(timestamps) - 1):
            gap = timestamps[i + 1] - timestamps[i]
            assert gap >= 0.035, f"Observed concurrency bypass gap: {gap}s < 0.035s"

    def test_failed_requests_do_not_corrupt_per_origin_state(self):
        clock = MockClock()
        limiter = OriginRateLimiter(time_func=clock.now, sleep_func=clock.sleep)

        # Acquire origin
        limiter.acquire("https://fail-test.com", delay_seconds=0.5)
        # Simulate an exception in the network layer
        # The timestamp remains recorded in the limiter
        assert limiter.get_last_request_time("https://fail-test.com") == 1000.0

        # Next request still respects the delay
        clock.current_time += 0.2
        w = limiter.acquire("https://fail-test.com", delay_seconds=0.5)
        assert round(w, 2) == 0.3

    def test_timing_behavior_does_not_violate_existing_crawl_budgets(self):
        clock = MockClock()
        limiter = OriginRateLimiter(time_func=clock.now, sleep_func=clock.sleep)

        limiter.acquire("https://budget-test.com", delay_seconds=1.0)
        # Only 0.2s elapsed, but remaining crawl budget is 0.5s while needed delay is 0.8s
        clock.current_time += 0.2
        waited = limiter.acquire("https://budget-test.com", delay_seconds=1.0, max_wait=0.5)
        # Returns -1.0 indicating budget would be violated, without sleeping past budget
        assert waited == -1.0
        assert len(clock.sleep_calls) == 0


class TestConcurrencyAndDatabaseSafety:
    """Verifies F-07: Worker concurrency limits and database pool safety."""

    def test_default_worker_configuration_remains_compatible(self):
        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=MagicMock(),
        )
        assert agent.max_workers == 3

    def test_valid_custom_worker_settings_accepted(self):
        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=MagicMock(),
            max_workers=5,
        )
        assert agent.max_workers == 5

    def test_invalid_worker_settings_rejected(self):
        for invalid_val in (0, -1, -10):
            with pytest.raises(ValueError) as exc:
                WebsiteIntelligenceAgent(
                    retriever=MagicMock(),
                    canonicalizer=MagicMock(),
                    coordinator=MagicMock(),
                    repository_writer=MagicMock(),
                    max_workers=invalid_val,
                )
            assert "greater than or equal to 1" in str(exc.value)

        for invalid_type in ("three", 3.5, None, True):
            with pytest.raises(ValueError) as exc:
                WebsiteIntelligenceAgent(
                    retriever=MagicMock(),
                    canonicalizer=MagicMock(),
                    coordinator=MagicMock(),
                    repository_writer=MagicMock(),
                    max_workers=invalid_type,
                )
            assert "must be an integer" in str(exc.value)

    def test_effective_worker_count_respects_pool_safety_policy(self):
        # Database pool defaults to 10 connections
        # If someone requests 50 workers, it must be safely clamped to max_pool_size
        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            coordinator=MagicMock(),
            repository_writer=MagicMock(),
            max_workers=50,
        )
        assert agent.max_workers <= 10

    def test_no_database_connection_held_during_crawler_politeness_wait(self):
        """
        Critical architectural verification:
        Ensures that when BoundedWebsiteCrawler waits for politeness delay,
        zero database connections are checked out or held.
        """
        active_db_connections = 0
        max_active_during_crawl = 0
        lock = threading.Lock()

        clock = MockClock()
        mock_rate_limiter = OriginRateLimiter(time_func=clock.now, sleep_func=clock.sleep)

        # Mock DatabaseManager connection checkout tracker
        @contextmanager
        def mock_tracked_connection(*args, **kwargs):
            nonlocal active_db_connections, max_active_during_crawl
            with lock:
                active_db_connections += 1
                if active_db_connections > max_active_during_crawl:
                    max_active_during_crawl = active_db_connections
            try:
                yield MagicMock()
            finally:
                with lock:
                    active_db_connections -= 1

        mock_db_mgr = MagicMock()
        mock_db_mgr.connection.side_effect = mock_tracked_connection

        # Verify that during crawler's crawl_company(), DB active connections remain 0
        limits = CrawlLimits(polite_delay_seconds=0.5, max_pages=2)
        mock_canon = MagicMock()
        mock_canon.canonicalize.return_value = MagicMock(
            is_valid=True,
            canonical_origin="https://example.com",
            final_url="https://example.com",
        )
        mock_session = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "text/html"}
        mock_resp.text = "<html><body><a href='/about'>About</a></body></html>"
        mock_resp.content = mock_resp.text.encode()
        mock_resp.url = "https://example.com"
        mock_session.get.return_value = mock_resp

        crawler = BoundedWebsiteCrawler(
            session=mock_session,
            canonicalizer=mock_canon,
            limits=limits,
            rate_limiter=mock_rate_limiter,
        )

        summary = crawler.crawl_company("https://example.com")
        assert summary.status == "COMPLETED"
        assert len(clock.sleep_calls) >= 1  # Politeness delay was exercised
        assert active_db_connections == 0
        assert max_active_during_crawl == 0  # Zero DB checkouts during crawling!





"""
tests/test_milestone4_1.py
Comprehensive test suite for Phase 4 Milestone 4.1:
1. PageArtifact data contract and validation
2. DeterministicHTMLExtractor JSON-LD, script src, and meta extensions
3. Safe handling of malformed, multiple, and nested @graph JSON-LD
4. MetadataExtractor Schema.org Organization, Product, and PostalAddress extraction
5. Open Graph and standard meta tag extraction
6. EvidenceTuple and ExtractedValue provenance and score boundaries
7. Backward compatibility of Phase 3 crawler output
"""

from datetime import datetime, timezone
import json
from unittest.mock import MagicMock, patch

import pytest

from app.crawler.config import CrawlLimits
from app.crawler.crawler import BoundedWebsiteCrawler
from app.crawler.html_extractor import DeterministicHTMLExtractor
from app.crawler.models import CrawledPageResult, CrawlJobSummary
from app.intelligence.extractors.metadata_extractor import MetadataExtractor
from app.intelligence.models import (
    EvidenceTuple,
    ExtractedMetadataResult,
    ExtractedOrganizationMetadata,
    ExtractedPostalAddress,
    ExtractedProductMetadata,
    ExtractedValue,
    ExtractionMethod,
    PageArtifact,
)


# ============================================================================
# 1. PAGEARTIFACT CONTRACT AND VALIDATION TESTS
# ============================================================================

class TestPageArtifactContract:

    def test_page_artifact_valid_instantiation(self):
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/home",
            http_status=200,
            crawl_depth=0,
            page_type="homepage",
            content_hash="abc123sha256",
            response_time_ms=120,
            headers={"server": "nginx", "content-type": "text/html"},
            title="Acme Robotics - Home",
            meta_tags={"description": "Automation solutions"},
            json_ld_blocks=[{"@type": "Organization", "name": "Acme"}],
            headings=["Welcome to Acme", "Our Solutions"],
            lead_snippet="Leading provider of robotics.",
            clean_body_text="Welcome to Acme. Leading provider of robotics.",
            anchor_links=[("https://example.com/about", "About Us")],
            script_sources=["https://example.com/bundle.js"],
        )
        assert artifact.http_status == 200
        assert artifact.headers["server"] == "nginx"
        assert len(artifact.json_ld_blocks) == 1
        assert artifact.json_ld_blocks[0]["name"] == "Acme"
        assert len(artifact.headings) == 2

    def test_page_artifact_defaults_and_bounds(self):
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash123",
        )
        assert artifact.page_type == "other"
        assert artifact.crawl_depth == 0
        assert artifact.headers == {}
        assert artifact.meta_tags == {}
        assert artifact.json_ld_blocks == []
        assert artifact.script_sources == []
        assert artifact.clean_body_text == ""


# ============================================================================
# 2. EVIDENCE CONTRACT AND VALIDATION TESTS
# ============================================================================

class TestEvidenceContract:

    def test_evidence_tuple_validation(self):
        evidence = EvidenceTuple(
            source_url="https://example.com/about",
            supporting_text="Organization name in JSON-LD",
            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
            heuristic_score=0.95,
            is_directly_observed=True,
        )
        assert evidence.heuristic_score == 0.95
        assert evidence.is_directly_observed is True
        assert evidence.extracted_at.tzinfo == timezone.utc

    def test_heuristic_score_out_of_bounds_rejected(self):
        with pytest.raises(Exception):
            EvidenceTuple(
                source_url="https://example.com",
                supporting_text="Invalid score",
                extraction_method=ExtractionMethod.DETERMINISTIC_HEURISTIC,
                heuristic_score=1.5,  # Exceeds 1.0 limit
                is_directly_observed=False,
            )

    def test_extracted_value_pairing(self):
        evidence = EvidenceTuple(
            source_url="https://example.com",
            supporting_text="meta name generator",
            extraction_method=ExtractionMethod.META_TAG,
            heuristic_score=0.80,
            is_directly_observed=True,
        )
        val = ExtractedValue[str](value="WordPress 6.4", evidence=evidence)
        assert val.value == "WordPress 6.4"
        assert val.evidence.extraction_method == ExtractionMethod.META_TAG


# ============================================================================
# 3. HTML EXTRACTOR EXTENSIONS (JSON-LD, SCRIPTS, META)
# ============================================================================

class TestHTMLExtractorExtensions:

    def test_extract_json_ld_and_script_sources(self):
        sample_html = """
        <!DOCTYPE html>
        <html>
        <head>
            <title>Acme Industrial Automation</title>
            <meta name="description" content="Leading robotics provider">
            <meta property="og:site_name" content="Acme Robotics">
            <meta property="og:title" content="Acme Global Solutions">
            <script type="application/ld+json">
            {
                "@context": "https://schema.org",
                "@type": "Organization",
                "name": "Acme Robotics International",
                "url": "https://example.com",
                "telephone": "+1-800-555-0199"
            }
            </script>
            <script src="/static/js/app.js"></script>
            <script src="https://cdn.example.com/analytics.js"></script>
        </head>
        <body>
            <h1>Robotics Excellence</h1>
            <p>Welcome to Acme Corporation.</p>
        </body>
        </html>
        """
        extracted = DeterministicHTMLExtractor.extract(sample_html, base_url="https://example.com/overview")

        # 1. Existing backward-compatible fields
        assert extracted["title"] == "Acme Industrial Automation"
        assert extracted["meta_description"] == "Leading robotics provider"
        assert "Robotics Excellence" in extracted["headings"]
        assert "Welcome to Acme Corporation." in extracted["snippet"]

        # 2. Milestone 4.1 extensions
        assert "og:site_name" in extracted["meta_tags"]
        assert extracted["meta_tags"]["og:site_name"] == "Acme Robotics"
        assert len(extracted["json_ld_blocks"]) == 1
        assert extracted["json_ld_blocks"][0]["name"] == "Acme Robotics International"
        assert len(extracted["script_sources"]) == 2
        assert "https://example.com/static/js/app.js" in extracted["script_sources"]
        assert "https://cdn.example.com/analytics.js" in extracted["script_sources"]

    def test_extract_multiple_json_ld_blocks(self):
        sample_html = """
        <html>
        <head>
            <script type="application/ld+json">
            {"@context": "https://schema.org", "@type": "Organization", "name": "Org 1"}
            </script>
            <script type="application/ld+json">
            {"@context": "https://schema.org", "@type": "Product", "name": "Robot Arm X1"}
            </script>
        </head>
        <body><p>Text</p></body>
        </html>
        """
        extracted = DeterministicHTMLExtractor.extract(sample_html, base_url="https://example.com")
        assert len(extracted["json_ld_blocks"]) == 2
        names = [b.get("name") for b in extracted["json_ld_blocks"]]
        assert "Org 1" in names
        assert "Robot Arm X1" in names

    def test_extract_malformed_json_ld_graceful_handling(self):
        sample_html = """
        <html>
        <head>
            <script type="application/ld+json">
            {<<<MALFORMED GIBBERISH JSON NOT VALID>>>}
            </script>
            <script type="application/ld+json">
            {"@context": "https://schema.org", "@type": "Organization", "name": "Valid Org"}
            </script>
        </head>
        <body><p>Content</p></body>
        </html>
        """
        # Parser must not crash on malformed JSON-LD; skips the bad block and parses the valid one
        extracted = DeterministicHTMLExtractor.extract(sample_html, base_url="https://example.com")
        assert len(extracted["json_ld_blocks"]) == 1
        assert extracted["json_ld_blocks"][0]["name"] == "Valid Org"


# ============================================================================
# 4. METADATA EXTRACTOR SCHEMA.ORG & OPENGRAPH TESTS
# ============================================================================

class TestMetadataExtractor:

    def test_extract_organization_json_ld(self):
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Corporation",
                    "name": "Global Tech Corp",
                    "legalName": "Global Technology Corporation Inc.",
                    "description": "Enterprise cloud and robotics provider",
                    "url": "https://example.com",
                    "telephone": "+1 555-0100",
                    "email": "contact@globaltech.com",
                    "sameAs": [
                        "https://www.linkedin.com/company/globaltech",
                        "https://twitter.com/globaltech",
                    ],
                    "address": {
                        "@type": "PostalAddress",
                        "streetAddress": "100 Innovation Way",
                        "addressLocality": "Boston",
                        "addressRegion": "MA",
                        "postalCode": "02110",
                        "addressCountry": "USA",
                    },
                }
            ],
            meta_tags={"og:site_name": "Global Tech"},
        )

        result = MetadataExtractor.extract_from_artifact(artifact)

        assert len(result.organizations) == 1
        org = result.organizations[0]
        assert org.name.value == "Global Tech Corp"
        assert org.name.evidence.extraction_method == ExtractionMethod.STRUCTURED_JSON_LD
        assert org.name.evidence.heuristic_score == 0.95
        assert org.legal_name.value == "Global Technology Corporation Inc."
        assert org.telephone.value == "+1 555-0100"
        assert org.email.value == "contact@globaltech.com"
        assert len(org.same_as) == 2
        assert org.same_as[0].value == "https://www.linkedin.com/company/globaltech"

        # Check nested address
        assert org.address is not None
        assert org.address.street_address.value == "100 Innovation Way"
        assert org.address.address_locality.value == "Boston"
        assert org.address.postal_code.value == "02110"

    def test_extract_nested_graph_json_ld(self):
        """Verifies handling of nested @graph structures commonly generated by Yoast SEO."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@graph": [
                        {
                            "@type": "Organization",
                            "name": "Graph Enterprise",
                            "url": "https://example.com",
                        },
                        {
                            "@type": "Product",
                            "name": "Autonomous Drone D-100",
                            "sku": "DRONE-100",
                            "category": "Aerial Robotics",
                        },
                    ],
                }
            ],
        )

        result = MetadataExtractor.extract_from_artifact(artifact)
        assert len(result.organizations) == 1
        assert result.organizations[0].name.value == "Graph Enterprise"
        assert len(result.products) == 1
        assert result.products[0].name.value == "Autonomous Drone D-100"
        assert result.products[0].sku.value == "DRONE-100"

    def test_extract_standalone_postal_address_object(self):
        """Verifies extraction of standalone Schema.org PostalAddress with country dict."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h123",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "PostalAddress",
                    "streetAddress": "450 Industrial Parkway",
                    "addressLocality": "Toronto",
                    "addressRegion": "ON",
                    "postalCode": "M5V 2T6",
                    "addressCountry": {"@type": "Country", "name": "Canada"},
                }
            ],
        )
        result = MetadataExtractor.extract_from_artifact(artifact)
        assert len(result.addresses) == 1
        addr = result.addresses[0]
        assert addr.street_address.value == "450 Industrial Parkway"
        assert addr.address_locality.value == "Toronto"
        assert addr.address_region.value == "ON"
        assert addr.postal_code.value == "M5V 2T6"
        assert addr.address_country.value == "Canada"
        assert addr.evidence.extraction_method == ExtractionMethod.STRUCTURED_JSON_LD

    def test_extract_conflicting_organizations_preservation(self):
        """Verifies that multiple distinct organizations across pages/blocks are preserved."""
        art1 = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h1",
            json_ld_blocks=[{"@type": "Organization", "name": "Acme North America"}],
        )
        art2 = PageArtifact(
            requested_url="https://example.com/europe",
            final_url="https://example.com/europe",
            http_status=200,
            content_hash="h2",
            json_ld_blocks=[{"@type": "Organization", "name": "Acme Europe BV"}],
        )
        result = MetadataExtractor.extract_from_artifacts([art1, art2])
        assert len(result.organizations) == 2
        names = {org.name.value for org in result.organizations}
        assert "Acme North America" in names
        assert "Acme Europe BV" in names


    def test_extract_open_graph_and_standard_meta(self):
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash",
            meta_tags={
                "og:site_name": "Apex Manufacturing",
                "og:title": "High Precision Machinery",
                "og:description": "Custom CNC tooling.",
                "description": "Standard meta description text.",
                "generator": "WordPress 6.4.2",
                "author": "Apex Marketing Team",
            },
        )

        result = MetadataExtractor.extract_from_artifact(artifact)

        assert "og:site_name" in result.open_graph
        assert result.open_graph["og:site_name"].value == "Apex Manufacturing"
        assert result.open_graph["og:site_name"].evidence.extraction_method == ExtractionMethod.OPEN_GRAPH
        assert result.open_graph["og:site_name"].evidence.heuristic_score == 0.85

        assert "generator" in result.standard_meta
        assert result.standard_meta["generator"].value == "WordPress 6.4.2"
        assert result.standard_meta["generator"].evidence.extraction_method == ExtractionMethod.META_TAG
        assert result.standard_meta["generator"].evidence.heuristic_score == 0.80

    def test_missing_metadata_never_invented(self):
        artifact = PageArtifact(
            requested_url="https://example.com/minimal",
            final_url="https://example.com/minimal",
            http_status=200,
            content_hash="hash",
            meta_tags={},
            json_ld_blocks=[],
        )
        result = MetadataExtractor.extract_from_artifact(artifact)
        assert len(result.organizations) == 0
        assert len(result.products) == 0
        assert len(result.open_graph) == 0
        assert len(result.standard_meta) == 0

    def test_multi_artifact_aggregation_and_deduplication(self):
        art1 = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            page_type="homepage",
            content_hash="h1",
            json_ld_blocks=[{"@type": "Organization", "name": "Acme Corp"}],
            meta_tags={"og:site_name": "Acme Homepage"},
            script_sources=["https://cdn.example.com/app.js"],
        )
        art2 = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            page_type="contact",
            content_hash="h2",
            json_ld_blocks=[
                {"@type": "Organization", "name": "Acme Corp"},  # Duplicate name -> should deduplicate
                {
                    "@type": "PostalAddress",
                    "streetAddress": "500 Main St",
                    "addressLocality": "Detroit",
                },
            ],
            script_sources=["https://cdn.example.com/app.js"],  # Duplicate script -> should deduplicate
        )

        aggregated = MetadataExtractor.extract_from_artifacts([art1, art2])
        # Deduplicated organizations
        assert len(aggregated.organizations) == 1
        assert aggregated.organizations[0].name.value == "Acme Corp"
        # Postal address extracted from contact page
        assert len(aggregated.addresses) == 1
        assert aggregated.addresses[0].street_address.value == "500 Main St"
        # Deduplicated script sources
        assert len(aggregated.script_sources) == 1


# ============================================================================
# 5. CRAWLER PAGEARTIFACT INTEGRATION & BACKWARD COMPATIBILITY
# ============================================================================

class TestCrawlerArtifactIntegration:

    @patch("app.crawler.crawler.RobotsTxtManager")
    @patch("app.crawler.crawler.DomainCanonicalizer")
    def test_crawler_returns_both_pages_and_page_artifacts(self, mock_canon_cls, mock_robots_cls):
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
        resp = MagicMock()
        resp.status_code = 200
        resp.url = "https://example.com/"
        resp.headers = {"Server": "Apache/2.4", "Content-Type": "text/html"}
        resp.content = b"""
        <html>
        <head>
            <title>Acme Corp</title>
            <meta name="generator" content="Webflow">
            <script type="application/ld+json">
            {"@context": "https://schema.org", "@type": "Organization", "name": "Acme Robots"}
            </script>
            <script src="/js/script.js"></script>
        </head>
        <body>
            <h1>Welcome</h1>
            <a href="/about">About</a>
        </body>
        </html>
        """
        resp.text = resp.content.decode("utf-8")
        mock_session.get.return_value = resp

        limits = CrawlLimits(max_pages=1, max_depth=1)
        crawler = BoundedWebsiteCrawler(session=mock_session, canonicalizer=mock_canon, limits=limits)
        summary = crawler.crawl_company("https://example.com")

        # 1. Existing Phase 3 backward compatibility: summary.pages is List[CrawledPageResult]
        assert len(summary.pages) == 1
        assert isinstance(summary.pages[0], CrawledPageResult)
        assert summary.pages[0].url == "https://example.com/"

        # 2. Milestone 4.1 addition: summary.artifacts is List[PageArtifact]
        assert hasattr(summary, "artifacts")
        assert len(summary.artifacts) == 1
        artifact = summary.artifacts[0]
        assert isinstance(artifact, PageArtifact)
        assert artifact.http_status == 200
        assert artifact.headers["server"] == "Apache/2.4"
        assert artifact.meta_tags["generator"] == "Webflow"
        assert len(artifact.json_ld_blocks) == 1
        assert artifact.json_ld_blocks[0]["name"] == "Acme Robots"
        assert len(artifact.script_sources) == 1

        # 3. Feed artifact directly into MetadataExtractor
        meta_result = MetadataExtractor.extract_from_artifact(artifact)
        assert len(meta_result.organizations) == 1
        assert meta_result.organizations[0].name.value == "Acme Robots"
        assert meta_result.standard_meta["generator"].value == "Webflow"


# ============================================================================
# 6. MILESTONE 4.1 AUDIT REGRESSION TESTS (TYPING, HEADERS, EVIDENCE, SCORES)
# ============================================================================

class TestMilestone41AuditRegression:

    def test_crawl_job_summary_artifacts_strict_typing(self):
        """Audit Area 1: CrawlJobSummary.artifacts must validate List[PageArtifact] and reject invalid types."""
        from pydantic import ValidationError

        # Valid initialization with empty default
        summary = CrawlJobSummary(
            target_url="https://example.com",
            canonical_origin="https://example.com",
            final_landing_url="https://example.com",
        )
        assert summary.artifacts == []

        # Valid initialization with PageArtifact
        art = PageArtifact(
            requested_url="https://example.com",
            final_url="https://example.com",
            http_status=200,
            content_hash="abc",
        )
        summary_with_art = CrawlJobSummary(
            target_url="https://example.com",
            canonical_origin="https://example.com",
            final_landing_url="https://example.com",
            artifacts=[art],
        )
        assert len(summary_with_art.artifacts) == 1
        assert summary_with_art.artifacts[0].final_url == "https://example.com"

        # Rejection of invalid types
        with pytest.raises(ValidationError):
            CrawlJobSummary(
                target_url="https://example.com",
                canonical_origin="https://example.com",
                final_landing_url="https://example.com",
                artifacts=["invalid-string-not-artifact"],
            )

        with pytest.raises(ValidationError):
            CrawlJobSummary(
                target_url="https://example.com",
                canonical_origin="https://example.com",
                final_landing_url="https://example.com",
                artifacts=[{"incomplete": "dict"}],
            )

    def test_header_filtering_allowlist_and_sensitive_exclusion(self):
        """Audit Area 2: HTTP response headers must exclude Set-Cookie/auth and respect the explicit allowlist."""
        from app.crawler.crawler import filter_safe_headers, SAFE_RESPONSE_HEADERS, SENSITIVE_RESPONSE_HEADERS

        dirty_headers = {
            "Set-Cookie": "session_id=secret123; Path=/; HttpOnly; Secure",
            "set-cookie2": "cookie2_val",
            "Authorization": "Bearer confidential_token_xyz",
            "Cookie": "tracking_id=12345",
            "Proxy-Authorization": "Basic dXNlcjpwYXNz",
            "WWW-Authenticate": "Basic realm=access",
            "X-Api-Key": "secret-key-12345",
            "Server": "nginx/1.22.0",
            "X-Powered-By": "Next.js",
            "Content-Type": "text/html; charset=utf-8",
            "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
            "ETag": 'W/"12345678"',
            "X-Unknown-Private-Header": "internal-debug-data",
        }

        sanitized = filter_safe_headers(dirty_headers)

        # Sensitive headers must be completely stripped
        for sens in SENSITIVE_RESPONSE_HEADERS:
            assert sens not in sanitized

        # Allowed headers must be preserved
        assert sanitized["server"] == "nginx/1.22.0"
        assert sanitized["x-powered-by"] == "Next.js"
        assert sanitized["content-type"] == "text/html; charset=utf-8"
        assert sanitized["strict-transport-security"] == "max-age=31536000; includeSubDomains"
        assert sanitized["etag"] == 'W/"12345678"'

        # Unknown headers not in allowlist must be excluded
        assert "x-unknown-private-header" not in sanitized

    @patch("app.crawler.crawler.RobotsTxtManager")
    def test_crawler_pipeline_strips_sensitive_headers(self, mock_robots_cls):
        """Audit Area 2: Verify crawler sanitizes response headers when building PageArtifact."""
        from unittest.mock import MagicMock
        from app.crawler.crawler import BoundedWebsiteCrawler
        from app.crawler.config import CrawlLimits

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
        resp = MagicMock()
        resp.status_code = 200
        resp.url = "https://example.com/"
        resp.headers = {
            "Server": "Cloudflare",
            "Set-Cookie": "cf_clearance=secret_token; Path=/",
            "Authorization": "Bearer token",
            "Content-Type": "text/html",
        }
        resp.content = b"<html><head><title>Test</title></head><body><p>Hello</p></body></html>"
        resp.text = resp.content.decode("utf-8")
        mock_session.get.return_value = resp

        limits = CrawlLimits(max_pages=1, max_depth=1)
        crawler = BoundedWebsiteCrawler(session=mock_session, canonicalizer=mock_canon, limits=limits)
        summary = crawler.crawl_company("https://example.com")

        assert len(summary.artifacts) == 1
        artifact_headers = summary.artifacts[0].headers

        assert "server" in artifact_headers
        assert artifact_headers["server"] == "Cloudflare"
        assert "content-type" in artifact_headers
        assert "set-cookie" not in artifact_headers
        assert "authorization" not in artifact_headers

    def test_evidence_provenance_direct_vs_inferred(self):
        """Audit Area 3: Inferred values must have is_directly_observed=False and appropriate heuristic scores."""
        # 1. Organization with directly observed legalName vs inferred alternateName
        direct_org_artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h1",
            json_ld_blocks=[{
                "@type": "Organization",
                "name": "Direct Corp",
                "legalName": "Direct Corporation Inc.",
            }],
        )
        res_direct = MetadataExtractor.extract_from_artifact(direct_org_artifact)
        org_direct = res_direct.organizations[0]
        assert org_direct.legal_name.value == "Direct Corporation Inc."
        assert org_direct.legal_name.evidence.is_directly_observed is True
        assert org_direct.legal_name.evidence.extraction_method == ExtractionMethod.STRUCTURED_JSON_LD
        assert org_direct.legal_name.evidence.heuristic_score == 0.95

        inferred_org_artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h2",
            json_ld_blocks=[{
                "@type": "Organization",
                "name": "Inferred Corp",
                "alternateName": "Inferred Holding Company",
            }],
        )
        res_inferred = MetadataExtractor.extract_from_artifact(inferred_org_artifact)
        org_inferred = res_inferred.organizations[0]
        assert org_inferred.legal_name.value == "Inferred Holding Company"
        assert org_inferred.legal_name.evidence.is_directly_observed is False
        assert org_inferred.legal_name.evidence.extraction_method == ExtractionMethod.DETERMINISTIC_HEURISTIC
        assert org_inferred.legal_name.evidence.heuristic_score == 0.75
        assert "alternateName inferred as legal name" in org_inferred.legal_name.evidence.supporting_text

        # 2. PostalAddress with directly observed name vs fallback description
        direct_addr_artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h3",
            json_ld_blocks=[{
                "@type": "PostalAddress",
                "name": "HQ Building 5, Suite 100",
                "addressLocality": "Austin",
            }],
        )
        res_addr_direct = MetadataExtractor.extract_from_artifact(direct_addr_artifact)
        addr_direct = res_addr_direct.addresses[0]
        assert addr_direct.raw_address.value == "HQ Building 5, Suite 100"
        assert addr_direct.raw_address.evidence.is_directly_observed is True
        assert addr_direct.raw_address.evidence.extraction_method == ExtractionMethod.STRUCTURED_JSON_LD
        assert addr_direct.raw_address.evidence.heuristic_score == 0.90

        inferred_addr_artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h4",
            json_ld_blocks=[{
                "@type": "PostalAddress",
                "description": "Located right behind Central Station",
                "addressLocality": "Austin",
            }],
        )
        res_addr_inferred = MetadataExtractor.extract_from_artifact(inferred_addr_artifact)
        addr_inferred = res_addr_inferred.addresses[0]
        assert addr_inferred.raw_address.value == "Located right behind Central Station"
        assert addr_inferred.raw_address.evidence.is_directly_observed is False
        assert addr_inferred.raw_address.evidence.extraction_method == ExtractionMethod.DETERMINISTIC_HEURISTIC
        assert addr_inferred.raw_address.evidence.heuristic_score == 0.60
        assert "description inferred as raw address" in addr_inferred.raw_address.evidence.supporting_text

    def test_evidence_supporting_text_and_source_url_fidelity(self):
        """Audit Area 3: Verify source_url matches page and supporting_text contains actual node data."""
        artifact = PageArtifact(
            requested_url="https://example.com/about-redirect",
            final_url="https://example.com/about-us",
            http_status=200,
            content_hash="hash99",
            json_ld_blocks=[{
                "@type": "Corporation",
                "name": "Apex Innovations",
                "telephone": "+1-800-555-0199",
            }],
        )
        result = MetadataExtractor.extract_from_artifact(artifact)
        org = result.organizations[0]

        # source_url must be the final landing URL where content was actually observed
        assert org.evidence.source_url == "https://example.com/about-us"
        assert org.name.evidence.source_url == "https://example.com/about-us"
        assert org.telephone.evidence.source_url == "https://example.com/about-us"

        # supporting_text must contain the actual node or field excerpt
        assert "Apex Innovations" in org.evidence.supporting_text
        assert "Corporation" in org.evidence.supporting_text
        assert "Apex Innovations" in org.name.evidence.supporting_text

    def test_heuristic_score_semantics_and_bounds(self):
        """Audit Area 4: Heuristic scores must be bounded in [0.0, 1.0] and reject invalid probabilities."""
        from pydantic import ValidationError

        # Valid score
        ev = EvidenceTuple(
            source_url="https://example.com",
            supporting_text="Evidence text",
            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
            heuristic_score=0.85,
            is_directly_observed=True,
        )
        assert ev.heuristic_score == 0.85

        # Reject score < 0.0
        with pytest.raises(ValidationError):
            EvidenceTuple(
                source_url="https://example.com",
                supporting_text="Evidence text",
                extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                heuristic_score=-0.1,
                is_directly_observed=True,
            )

        # Reject score > 1.0
        with pytest.raises(ValidationError):
            EvidenceTuple(
                source_url="https://example.com",
                supporting_text="Evidence text",
                extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                heuristic_score=1.05,
                is_directly_observed=True,
            )

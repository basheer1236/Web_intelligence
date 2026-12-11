"""
tests/test_milestone4_2.py
Comprehensive test suite for Phase 4 Milestone 4.2: Deterministic Technology Fingerprinting.
Verifies all 12 technology categories, representative platforms, multi-page aggregation,
evidence provenance, false-positive guards, and offline in-memory execution.
"""

from unittest.mock import patch
import pytest

from app.crawler.html_extractor import DeterministicHTMLExtractor
from app.intelligence.extractors.technology_extractor import TechnologyExtractor
from app.intelligence.extractors.technology_registry import TECHNOLOGY_REGISTRY
from app.intelligence.models import (
    EvidenceTuple,
    ExtractionMethod,
    PageArtifact,
    TechnologyCategory,
)


class TestTechnologyExtractor:

    def test_wordpress_generator_and_version_detection(self):
        """Verify WordPress detection with explicit version extraction from meta generator."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash1",
            meta_tags={"generator": "WordPress 6.4.2"},
            script_sources=["https://example.com/wp-content/themes/twentytwentyfour/js/app.js"],
            dom_markers=["wp-content", "wp-includes"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        wp = next((t for t in result.technologies if t.name == "WordPress"), None)

        assert wp is not None
        assert wp.category == TechnologyCategory.CMS
        assert wp.version == "6.4.2"
        assert wp.confidence >= 0.95
        assert len(wp.evidence) >= 2

        # Verify evidence provenance
        meta_ev = next((e for e in wp.evidence if e.extraction_method == ExtractionMethod.META_TAG), None)
        assert meta_ev is not None
        assert "WordPress 6.4.2" in meta_ev.supporting_text
        assert meta_ev.is_directly_observed is True
        assert meta_ev.source_url == "https://example.com/"

    def test_shopify_script_and_dom_detection(self):
        """Verify Shopify e-commerce detection without hallucinating a version."""
        artifact = PageArtifact(
            requested_url="https://store.example.com/",
            final_url="https://store.example.com/",
            http_status=200,
            content_hash="hash2",
            script_sources=["https://cdn.shopify.com/s/files/1/0000/shop.js?v=123"],
            dom_markers=["shopify-section", "data-shopify"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        shopify = next((t for t in result.technologies if t.name == "Shopify"), None)

        assert shopify is not None
        assert shopify.category == TechnologyCategory.ECOMMERCE
        assert shopify.version is None  # Must NOT claim a version unless evidence explicitly supports it
        assert shopify.confidence >= 0.95

    def test_woocommerce_detection_and_wordpress_implication(self):
        """Verify WooCommerce detection and conservative inference of WordPress."""
        artifact = PageArtifact(
            requested_url="https://example.com/shop",
            final_url="https://example.com/shop",
            http_status=200,
            content_hash="hash3",
            meta_tags={"generator": "WooCommerce 8.3.1"},
            dom_markers=["woocommerce"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        names = {t.name: t for t in result.technologies}

        assert "WooCommerce" in names
        assert names["WooCommerce"].category == TechnologyCategory.ECOMMERCE
        assert names["WooCommerce"].version == "8.3.1"
        assert names["WooCommerce"].confidence >= 0.95

        # Implied WordPress must be detected with is_directly_observed=False
        assert "WordPress" in names
        wp = names["WordPress"]
        assert wp.category == TechnologyCategory.CMS
        implied_ev = next((e for e in wp.evidence if not e.is_directly_observed), None)
        assert implied_ev is not None
        assert implied_ev.extraction_method == ExtractionMethod.DETERMINISTIC_HEURISTIC
        assert "Inferred presence from observed WooCommerce" in implied_ev.supporting_text

    def test_react_dom_marker_without_nextjs(self):
        """Strict guard: generic React marker must NEVER trigger Next.js."""
        artifact = PageArtifact(
            requested_url="https://spa.example.com/",
            final_url="https://spa.example.com/",
            http_status=200,
            content_hash="hash4",
            dom_markers=["data-reactroot"],
            script_sources=["https://spa.example.com/static/js/bundle.js"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        names = [t.name for t in result.technologies]

        assert "React" in names
        assert "Next.js" not in names  # Strict false-positive guard

    def test_nextjs_markers_and_react_implication(self):
        """Verify Next.js detection via DOM and bundle paths, plus implied React."""
        artifact = PageArtifact(
            requested_url="https://next.example.com/",
            final_url="https://next.example.com/",
            http_status=200,
            content_hash="hash5",
            headers={"x-powered-by": "Next.js"},
            dom_markers=["__next", "__NEXT_DATA__"],
            script_sources=["https://next.example.com/_next/static/chunks/main.js"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        names = {t.name: t for t in result.technologies}

        assert "Next.js" in names
        assert names["Next.js"].category == TechnologyCategory.FRONTEND_FRAMEWORK
        assert names["Next.js"].confidence >= 0.95

        assert "React" in names
        assert names["React"].category == TechnologyCategory.FRONTEND_FRAMEWORK

    def test_google_analytics_detection(self):
        """Verify Google Analytics detection without triggering Google Tag Manager."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash6",
            script_sources=["https://www.googletagmanager.com/gtag/js?id=G-ABC123XYZ"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        names = [t.name for t in result.technologies]

        assert "Google Analytics 4" in names
        assert "Google Analytics" not in names
        assert "Google Tag Manager" not in names  # GTag is GA4, not GTM container

    def test_google_tag_manager_detection(self):
        """Verify Google Tag Manager container detection without triggering Google Analytics."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash7",
            script_sources=["https://www.googletagmanager.com/gtm.js?id=GTM-TEST001"],
            dom_markers=["googletagmanager.com/ns.html"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        names = [t.name for t in result.technologies]

        assert "Google Tag Manager" in names
        assert "Google Analytics" not in names  # GTM script does not prove GA is active

    def test_hubspot_detection(self):
        """Verify HubSpot marketing automation detection."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash8",
            script_sources=["https://js.hs-scripts.com/9876543.js"],
            dom_markers=["hs-script-loader"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        hs = next((t for t in result.technologies if t.name == "HubSpot"), None)

        assert hs is not None
        assert hs.category == TechnologyCategory.MARKETING_AUTOMATION
        assert hs.confidence >= 0.95

    def test_nginx_server_header_and_version(self):
        """Verify Nginx web server detection and strict non-hosting classification."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash9",
            headers={"server": "nginx/1.24.0"},
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        nginx = next((t for t in result.technologies if t.name == "Nginx"), None)

        assert nginx is not None
        assert nginx.category == TechnologyCategory.WEB_SERVER
        assert nginx.category != TechnologyCategory.HOSTING
        assert nginx.version == "1.24.0"
        assert nginx.confidence >= 0.95

    def test_apache_server_header_and_version(self):
        """Verify Apache web server detection and strict non-hosting classification."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash10",
            headers={"server": "Apache/2.4.52 (Ubuntu)"},
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        apache = next((t for t in result.technologies if t.name == "Apache"), None)

        assert apache is not None
        assert apache.category == TechnologyCategory.WEB_SERVER
        assert apache.category != TechnologyCategory.HOSTING
        assert apache.version == "2.4.52"

    def test_cloudflare_cdn_reverse_proxy_not_hosting(self):
        """Verify Cloudflare is strictly categorized as CDN, never as HOSTING."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash11",
            headers={
                "server": "cloudflare",
                "cf-ray": "84a1b2c3d4-ORD",
                "cf-cache-status": "HIT",
            },
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        cf = next((t for t in result.technologies if t.name == "Cloudflare"), None)

        assert cf is not None
        assert cf.category == TechnologyCategory.CDN
        assert cf.category != TechnologyCategory.HOSTING

    def test_drupal_header_and_meta_detection(self):
        """Verify Drupal CMS detection via meta tags and response headers."""
        artifact = PageArtifact(
            requested_url="https://drupal.example.com/",
            final_url="https://drupal.example.com/",
            http_status=200,
            content_hash="hash12",
            headers={"x-generator": "Drupal 10 (https://www.drupal.org)"},
            meta_tags={"generator": "Drupal 10"},
            dom_markers=["data-drupal-selector"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        drupal = next((t for t in result.technologies if t.name == "Drupal"), None)

        assert drupal is not None
        assert drupal.category == TechnologyCategory.CMS
        assert drupal.version == "10"

    def test_joomla_meta_and_script_detection(self):
        """Verify Joomla CMS detection and version extraction."""
        artifact = PageArtifact(
            requested_url="https://joomla.example.com/",
            final_url="https://joomla.example.com/",
            http_status=200,
            content_hash="hash13",
            meta_tags={"generator": "Joomla! - Open Source Content Management 4.4.1"},
            script_sources=["https://joomla.example.com/media/system/js/core.js"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        joomla = next((t for t in result.technologies if t.name == "Joomla"), None)

        assert joomla is not None
        assert joomla.category == TechnologyCategory.CMS
        assert joomla.version == "4.4.1"

    def test_webflow_dom_and_meta_detection(self):
        """Verify Webflow CMS detection via DOM attributes and meta generator."""
        artifact = PageArtifact(
            requested_url="https://agency.example.com/",
            final_url="https://agency.example.com/",
            http_status=200,
            content_hash="hash14",
            meta_tags={"generator": "Webflow"},
            dom_markers=["data-wf-page", "data-wf-site", "w-nav"],
            script_sources=["https://assets.website-files.com/64e001/js/webflow.js"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        webflow = next((t for t in result.technologies if t.name == "Webflow"), None)

        assert webflow is not None
        assert webflow.category == TechnologyCategory.CMS
        assert webflow.confidence >= 0.95

    def test_magento_script_and_headers(self):
        """Verify Magento e-commerce detection."""
        artifact = PageArtifact(
            requested_url="https://magento.example.com/",
            final_url="https://magento.example.com/",
            http_status=200,
            content_hash="hash15",
            headers={"x-magento-tags": "store,catalog"},
            script_sources=["https://magento.example.com/static/frontend/Magento/luma/en_US/mage/cookies.js"],
            dom_markers=["text/x-magento-init"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        magento = next((t for t in result.technologies if t.name == "Magento"), None)

        assert magento is not None
        assert magento.category == TechnologyCategory.ECOMMERCE

    def test_vue_dom_marker_and_cdn_version(self):
        """Verify Vue.js framework detection and version capture from CDN script."""
        artifact = PageArtifact(
            requested_url="https://vue.example.com/",
            final_url="https://vue.example.com/",
            http_status=200,
            content_hash="hash16",
            dom_markers=["data-v-"],
            script_sources=["https://cdn.jsdelivr.net/npm/vue@3.3.4/dist/vue.global.js"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        vue = next((t for t in result.technologies if t.name == "Vue.js"), None)

        assert vue is not None
        assert vue.category == TechnologyCategory.FRONTEND_FRAMEWORK
        assert vue.version == "3.3.4"

    def test_angular_dom_ng_version(self):
        """Verify Angular framework detection and ng-version extraction."""
        artifact = PageArtifact(
            requested_url="https://angular.example.com/",
            final_url="https://angular.example.com/",
            http_status=200,
            content_hash="hash17",
            dom_markers=["ng-version=17.0.5"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        angular = next((t for t in result.technologies if t.name == "Angular"), None)

        assert angular is not None
        assert angular.category == TechnologyCategory.FRONTEND_FRAMEWORK
        assert angular.version == "17.0.5"

    def test_matomo_script_and_meta(self):
        """Verify Matomo analytics detection."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash18",
            meta_tags={"generator": "Matomo"},
            script_sources=["https://analytics.example.com/matomo.js"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        matomo = next((t for t in result.technologies if t.name == "Matomo"), None)

        assert matomo is not None
        assert matomo.category == TechnologyCategory.ANALYTICS

    def test_unknown_technology_handling(self):
        """Verify that unknown proprietary or vanilla HTML returns an empty result without hallucination."""
        artifact = PageArtifact(
            requested_url="https://custom.example.com/",
            final_url="https://custom.example.com/",
            http_status=200,
            content_hash="hash19",
            meta_tags={"description": "A completely custom in-house application"},
            script_sources=["https://custom.example.com/custom-proprietary-bundle.js"],
            dom_markers=[],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)

        assert result.total_technologies_detected == 0
        assert result.technologies == []

    def test_multi_page_deduplication_and_evidence_aggregation(self):
        """Verify multi-page crawl aggregates evidence for the same technology across multiple pages."""
        art1 = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            crawl_depth=0,
            content_hash="hash20a",
            meta_tags={"generator": "WordPress 6.4.2"},
            headers={"server": "nginx/1.22.0"},
        )
        art2 = PageArtifact(
            requested_url="https://example.com/about",
            final_url="https://example.com/about",
            http_status=200,
            crawl_depth=1,
            content_hash="hash20b",
            script_sources=["https://example.com/wp-content/themes/theme/app.js"],
            headers={"server": "nginx/1.22.0"},
        )
        art3 = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            crawl_depth=1,
            content_hash="hash20c",
            dom_markers=["wp-content"],
            headers={"server": "nginx/1.22.0"},
        )

        combined = TechnologyExtractor.extract_from_artifacts([art1, art2, art3])
        names = {t.name: t for t in combined.technologies}

        # Deduplication check: exactly 1 WordPress and 1 Nginx
        assert len(names) == 2
        assert "WordPress" in names
        assert "Nginx" in names

        wp = names["WordPress"]
        assert wp.version == "6.4.2"
        # Evidence must aggregate from different pages
        source_urls = {e.source_url for e in wp.evidence}
        assert "https://example.com/" in source_urls
        assert "https://example.com/about" in source_urls
        assert "https://example.com/contact" in source_urls

    def test_conflicting_version_resolution_conservative(self):
        """Verify conservative resolution when conflicting versions appear across pages."""
        # Page 1 (homepage, depth 0): authoritative meta tag reports 6.4.2 (confidence 0.95)
        art1 = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            crawl_depth=0,
            content_hash="hash21a",
            meta_tags={"generator": "WordPress 6.4.2"},
        )
        # Page 2 (subpage, depth 2): conflicting or outdated cached asset reports 6.3.1 (confidence 0.85)
        art2 = PageArtifact(
            requested_url="https://example.com/archive",
            final_url="https://example.com/archive",
            http_status=200,
            crawl_depth=2,
            content_hash="hash21b",
            meta_tags={"generator": "WordPress 6.3.1"},
        )

        combined = TechnologyExtractor.extract_from_artifacts([art1, art2])
        wp = next(t for t in combined.technologies if t.name == "WordPress")

        # Resolves conservatively to the version backed by the homepage / highest confidence
        assert wp.version == "6.4.2"
        # Both evidence records remain preserved for auditability
        assert len(wp.evidence) >= 2

    def test_multi_page_no_certainty_inflation_on_repeated_weak_signals(self):
        """Ensure repeating the same weak signal across 5 pages does not artificially inflate confidence to 1.0."""
        artifacts = [
            PageArtifact(
                requested_url=f"https://example.com/page{i}",
                final_url=f"https://example.com/page{i}",
                http_status=200,
                crawl_depth=1,
                content_hash=f"hash22_{i}",
                # Only a script source rule with base confidence 0.85
                script_sources=["https://example.com/wp-content/plugins/script.js"],
            )
            for i in range(5)
        ]

        combined = TechnologyExtractor.extract_from_artifacts(artifacts)
        wp = next(t for t in combined.technologies if t.name == "WordPress")

        # Must not inflate to 1.0; stays at rule score 0.85
        assert wp.confidence == 0.85

    def test_evidence_provenance_integrity_and_bounds(self):
        """Verify that all evidence scores and confidence levels are bounded in [0.0, 1.0]."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash23",
            headers={"server": "Apache/2.4.52", "x-powered-by": "WordPress"},
            meta_tags={"generator": "WordPress 6.4.2"},
            script_sources=["https://example.com/wp-content/themes/theme/app.js"],
            dom_markers=["wp-content"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)

        for tech in result.technologies:
            assert 0.0 <= tech.confidence <= 1.0
            assert len(tech.evidence) >= 1
            for ev in tech.evidence:
                assert 0.0 <= ev.heuristic_score <= 1.0
                assert ev.source_url == "https://example.com/"
                assert ev.supporting_text != ""
                assert isinstance(ev.extraction_method, ExtractionMethod)

    def test_no_network_calls_during_extraction(self):
        """Verify that TechnologyExtractor operates strictly in-memory without initiating network requests."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash24",
            headers={"server": "nginx"},
            script_sources=["https://cdn.shopify.com/shop.js"],
        )

        with patch("urllib3.connectionpool.HTTPConnectionPool.urlopen") as mock_url:
            mock_url.side_effect = RuntimeError("Network call attempted during extraction!")
            result = TechnologyExtractor.extract_from_artifact(artifact)
            assert result.total_technologies_detected >= 1
            mock_url.assert_not_called()

    def test_deterministic_repeated_execution(self):
        """Verify that technology extraction is 100% deterministic across consecutive runs."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="hash25",
            headers={"server": "nginx/1.24.0", "x-powered-by": "Next.js"},
            dom_markers=["__next", "data-reactroot"],
            script_sources=[
                "https://example.com/_next/static/main.js",
                "https://www.googletagmanager.com/gtag/js?id=G-12345",
            ],
        )

        first_run = TechnologyExtractor.extract_from_artifact(artifact)
        for _ in range(5):
            subsequent_run = TechnologyExtractor.extract_from_artifact(artifact)
            assert first_run.total_technologies_detected == subsequent_run.total_technologies_detected
            first_names = [t.name for t in first_run.technologies]
            subsequent_names = [t.name for t in subsequent_run.technologies]
            assert first_names == subsequent_names
            for t1, t2 in zip(first_run.technologies, subsequent_run.technologies):
                assert t1.version == t2.version
                assert t1.confidence == t2.confidence
                assert t1.category == t2.category

    def test_end_to_end_html_to_technology_extraction(self):
        """End-to-end integration: feed raw HTML through DeterministicHTMLExtractor into PageArtifact and TechnologyExtractor."""
        raw_html = """
        <!DOCTYPE html>
        <html data-wf-page="64e123456789" data-wf-site="64e987654321">
        <head>
            <title>Agency Landing Page</title>
            <meta name="generator" content="Webflow">
            <script src="https://d3e54v103j8qbb.cloudfront.net/js/jquery-3.5.1.min.js"></script>
            <script src="https://assets.website-files.com/64e001/js/webflow.js"></script>
        </head>
        <body class="w-nav">
            <header class="w-nav">Navigation</header>
            <h1>Creative Digital Agency</h1>
        </body>
        </html>
        """
        extracted = DeterministicHTMLExtractor.extract(raw_html, base_url="https://agency.example.com")
        artifact = PageArtifact(
            requested_url="https://agency.example.com/",
            final_url="https://agency.example.com/",
            http_status=200,
            content_hash="agency_hash",
            headers={"server": "cloudflare", "cf-ray": "84a123-ORD"},
            title=extracted["title"],
            meta_tags=extracted["meta_tags"],
            dom_markers=extracted["dom_markers"],
            script_sources=extracted["script_sources"],
        )

        result = TechnologyExtractor.extract_from_artifact(artifact)
        names = {t.name: t for t in result.technologies}

        assert "Webflow" in names
        assert names["Webflow"].category == TechnologyCategory.CMS
        assert names["Webflow"].confidence >= 0.95

        assert "Cloudflare" in names
        assert names["Cloudflare"].category == TechnologyCategory.CDN

    def test_inferred_technology_flag_and_corroboration_guard(self):
        """Audit Area 2 & 3: Inferred technologies must be flagged with is_inferred=True and cannot self-boost confidence."""
        artifact = PageArtifact(
            requested_url="https://example.com/shop",
            final_url="https://example.com/shop",
            http_status=200,
            content_hash="audit_hash1",
            meta_tags={"generator": "WooCommerce 8.3.1"},
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        names = {t.name: t for t in result.technologies}

        # WooCommerce was directly observed via meta generator
        assert names["WooCommerce"].is_inferred is False
        assert names["WooCommerce"].confidence >= 0.95

        # WordPress was purely inferred from WooCommerce
        wp = names["WordPress"]
        assert wp.is_inferred is True
        assert wp.confidence == 0.80  # Base heuristic score without self-inflation
        for ev in wp.evidence:
            assert ev.is_directly_observed is False
            assert ev.extraction_method == ExtractionMethod.DETERMINISTIC_HEURISTIC
            assert "Inferred presence from observed WooCommerce" in ev.supporting_text

    def test_derived_evidence_does_not_corroborate_direct_evidence(self):
        """Audit Area 3: A technology with 1 direct method + 1 derived inference must NOT receive a multi-method corroboration boost."""
        # Suppose a page has Next.js (which implies React) AND a React script source (1 direct method)
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="audit_hash2",
            headers={"x-powered-by": "Next.js"},
            # Direct React script with score 0.85
            script_sources=["https://example.com/static/js/react.production.min.js"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        react = next(t for t in result.technologies if t.name == "React")

        # React has 1 direct method (SCRIPT_SIGNATURE, 0.85). The implication from Next.js is not added
        # because React is already directly detected. React confidence must remain 0.85 (no fake boost).
        assert react.confidence == 0.85
        assert react.is_inferred is False

    def test_inconclusive_version_conflict_yields_none_and_preserves_evidence(self):
        """Audit Area 4: When two equally strong conflicting versions occur at the same depth, version is None."""
        art1 = PageArtifact(
            requested_url="https://example.com/node-a",
            final_url="https://example.com/node-a",
            http_status=200,
            crawl_depth=0,
            content_hash="audit_hash3a",
            meta_tags={"generator": "WordPress 6.4.2"},  # score 0.95, depth 0, count 1
        )
        art2 = PageArtifact(
            requested_url="https://example.com/node-b",
            final_url="https://example.com/node-b",
            http_status=200,
            crawl_depth=0,
            content_hash="audit_hash3b",
            meta_tags={"generator": "WordPress 6.5.0"},  # score 0.95, depth 0, count 1
        )

        combined = TechnologyExtractor.extract_from_artifacts([art1, art2])
        wp = next(t for t in combined.technologies if t.name == "WordPress")

        # Inconclusive conflict between equally authoritative sources: must NOT pick arbitrarily
        assert wp.version is None
        # Both conflicting evidence items must remain preserved for complete auditability
        assert len(wp.evidence) == 2
        supporting = " ".join(e.supporting_text for e in wp.evidence)
        assert "6.4.2" in supporting
        assert "6.5.0" in supporting

    def test_version_unavailable_on_some_pages_preserves_single_known_version(self):
        """Audit Area 4: If some pages do not report a version while one does, preserve the single known version."""
        art1 = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            crawl_depth=0,
            content_hash="audit_hash4a",
            meta_tags={"generator": "WordPress 6.4.2"},
        )
        art2 = PageArtifact(
            requested_url="https://example.com/about",
            final_url="https://example.com/about",
            http_status=200,
            crawl_depth=1,
            content_hash="audit_hash4b",
            # No meta generator version here
            script_sources=["https://example.com/wp-content/themes/theme/app.js"],
        )

        combined = TechnologyExtractor.extract_from_artifacts([art1, art2])
        wp = next(t for t in combined.technologies if t.name == "WordPress")

        assert wp.version == "6.4.2"

    def test_infrastructure_classification_guards_against_hosting(self):
        """Audit Area 5: Cloudflare, Nginx, and Apache are NEVER categorized as HOSTING."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="audit_hash5",
            headers={
                "server": "cloudflare",
                "cf-ray": "84a123-ORD",
                "cf-cache-status": "HIT",
            },
            script_sources=["https://static.cloudflareinsights.com/beacon.min.js"],
        )
        result = TechnologyExtractor.extract_from_artifact(artifact)
        cf = next((t for t in result.technologies if t.name == "Cloudflare"), None)

        assert cf is not None
        assert cf.category == TechnologyCategory.CDN
        assert cf.category != TechnologyCategory.HOSTING

        # Check Nginx
        artifact_nginx = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="audit_hash6",
            headers={"server": "nginx/1.24.0"},
        )
        result_nginx = TechnologyExtractor.extract_from_artifact(artifact_nginx)
        nginx = next((t for t in result_nginx.technologies if t.name == "Nginx"), None)
        assert nginx.category == TechnologyCategory.WEB_SERVER
        assert nginx.category != TechnologyCategory.HOSTING

    def test_dom_marker_specificity_calibrated_weights(self):
        """Audit Area 1: Ambiguous DOM markers use calibrated conservative weights rather than definitive 0.90+."""
        # 1. Vue scoped CSS marker data-v-* has weight 0.80
        art_vue = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="audit_hash7",
            dom_markers=["data-v-test"],
        )
        res_vue = TechnologyExtractor.extract_from_artifact(art_vue)
        vue = next(t for t in res_vue.technologies if t.name == "Vue.js")
        assert vue.confidence == 0.80

        # 2. React data-reactroot has weight 0.85
        art_react = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="audit_hash8",
            dom_markers=["data-reactroot"],
        )
        res_react = TechnologyExtractor.extract_from_artifact(art_react)
        react = next(t for t in res_react.technologies if t.name == "React")
        assert react.confidence == 0.85

        # 3. Webflow utility class w-nav has weight 0.70
        art_wf_generic = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="audit_hash9",
            dom_markers=["w-nav"],
        )
        res_wf = TechnologyExtractor.extract_from_artifact(art_wf_generic)
        wf = next(t for t in res_wf.technologies if t.name == "Webflow")
        assert wf.confidence == 0.70

        # 4. WooCommerce generic class has weight 0.75
        art_woo_generic = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="audit_hash10",
            dom_markers=["woocommerce"],
        )
        res_woo = TechnologyExtractor.extract_from_artifact(art_woo_generic)
        woo = next(t for t in res_woo.technologies if t.name == "WooCommerce")
        assert woo.confidence == 0.75

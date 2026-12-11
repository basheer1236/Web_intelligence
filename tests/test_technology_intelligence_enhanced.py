"""
tests/test_technology_intelligence_enhanced.py
Comprehensive tests for enhanced deterministic technology intelligence:
- All required CMS, Frontend, Backend, Web Server, Analytics, Marketing, E-commerce, Cloud/CDN categories
- False-positive prevention (body text mentions never trigger technology detection)
- Duplicate prevention, malformed HTML, multi-tech stacking, evidence & confidence reporting
"""

from app.crawler.html_extractor import DeterministicHTMLExtractor
from app.intelligence.extractors.technology_extractor import TechnologyExtractor
from app.intelligence.models import PageArtifact, TechnologyCategory


def _artifact_from_html(
    html: str,
    headers: dict = None,
    url: str = "https://example.com/",
) -> PageArtifact:
    extracted = DeterministicHTMLExtractor.extract(html, base_url=url, parser_override="scrapling")
    return PageArtifact(
        requested_url=url,
        final_url=url,
        http_status=200,
        page_type="home",
        content_hash=DeterministicHTMLExtractor.compute_sha256(html.encode("utf-8")),
        headers=headers or {},
        title=extracted["title"],
        meta_tags=extracted["meta_tags"],
        json_ld_blocks=extracted["json_ld_blocks"],
        headings=extracted["headings"],
        lead_snippet=extracted["snippet"],
        clean_body_text=extracted["clean_body_text"],
        anchor_links=extracted["links"],
        script_sources=extracted["script_sources"],
        stylesheet_urls=extracted["stylesheet_urls"],
        inline_script_snippets=extracted["inline_script_snippets"],
        html_comments=extracted["html_comments"],
        dom_markers=extracted["dom_markers"],
        structured_sections=extracted["structured_sections"],
        parser_diagnostics=extracted["parser_diagnostics"],
    )


class TestEnhancedTechnologyDetection:
    def test_cms_wordpress_drupal_joomla(self):
        wp_art = _artifact_from_html(
            '<html><head><meta name="generator" content="WordPress 6.5.2">'
            '<link rel="stylesheet" href="/wp-content/themes/corp/style.css"></head>'
            '<body><div class="wp-content"><script src="/wp-includes/js/jquery.js"></script></div></body></html>'
        )
        wp_res = TechnologyExtractor.extract_from_artifact(wp_art)
        wp = next(t for t in wp_res.technologies if t.name == "WordPress")
        assert wp.category == TechnologyCategory.CMS
        assert wp.version == "6.5.2"
        assert wp.confidence >= 0.95

        drupal_art = _artifact_from_html(
            '<html><head><meta name="generator" content="Drupal 10"></head>'
            '<body data-drupal-link-system-path="node/1"><script src="/sites/default/files/js/app.js"></script></body></html>'
        )
        assert any(t.name == "Drupal" and t.category == TechnologyCategory.CMS for t in TechnologyExtractor.extract_from_artifact(drupal_art).technologies)

        joomla_art = _artifact_from_html(
            '<html><head><meta name="generator" content="Joomla! - Open Source Content Management"></head>'
            '<body><script src="/media/jui/js/jquery.min.js"></script></body></html>'
        )
        assert any(t.name == "Joomla" and t.category == TechnologyCategory.CMS for t in TechnologyExtractor.extract_from_artifact(joomla_art).technologies)

    def test_frontend_frameworks_including_nuxt(self):
        nuxt_art = _artifact_from_html(
            '<html><body><div id="__nuxt" data-server-rendered="true"></div>'
            '<script src="/_nuxt/app.123.js"></script>'
            '<script>window.__NUXT__={};</script></body></html>'
        )
        res = TechnologyExtractor.extract_from_artifact(nuxt_art)
        names = {t.name: t for t in res.technologies}
        assert "Nuxt" in names
        assert names["Nuxt"].category == TechnologyCategory.FRONTEND_FRAMEWORK
        assert names["Nuxt"].confidence >= 0.90
        assert "Vue.js" in names
        assert names["Vue.js"].is_inferred is True

        react_art = _artifact_from_html('<html><body><div data-reactroot=""></div><script src="/static/react.production.min.js"></script></body></html>')
        assert any(t.name == "React" for t in TechnologyExtractor.extract_from_artifact(react_art).technologies)

        ang_art = _artifact_from_html('<html><body><app-root ng-version="17.1.0"></app-root></body></html>')
        assert any(t.name == "Angular" and t.version == "17.1.0" for t in TechnologyExtractor.extract_from_artifact(ang_art).technologies)

        next_art = _artifact_from_html('<html><body><div id="__next"></div><script src="/_next/static/chunks/main.js"></script></body></html>')
        assert any(t.name == "Next.js" for t in TechnologyExtractor.extract_from_artifact(next_art).technologies)

    def test_backend_technologies_via_headers_only(self):
        php_art = _artifact_from_html("<html><body><p>Welcome</p></body></html>", headers={"x-powered-by": "PHP/8.2.10"})
        php = next(t for t in TechnologyExtractor.extract_from_artifact(php_art).technologies if t.name == "PHP")
        assert php.category == TechnologyCategory.BACKEND_TECHNOLOGY
        assert php.version == "8.2.10"

        node_art = _artifact_from_html("<html><body><p>Welcome</p></body></html>", headers={"x-powered-by": "Express"})
        assert any(t.name == "Node.js" and t.category == TechnologyCategory.BACKEND_TECHNOLOGY for t in TechnologyExtractor.extract_from_artifact(node_art).technologies)

        py_art = _artifact_from_html("<html><body><p>Welcome</p></body></html>", headers={"server": "uvicorn"})
        assert any(t.name == "Python" and t.category == TechnologyCategory.BACKEND_TECHNOLOGY for t in TechnologyExtractor.extract_from_artifact(py_art).technologies)

    def test_analytics_and_marketing_pixels(self):
        html = """
        <html>
        <head>
            <script async src="https://www.googletagmanager.com/gtag/js?id=G-ABC123XYZ"></script>
            <script>gtag('config', 'G-ABC123XYZ');</script>
            <script src="https://www.googletagmanager.com/gtm.js?id=GTM-12345"></script>
            <script src="https://connect.facebook.net/en_US/fbevents.js"></script>
            <script>fbq('init', '999999999');</script>
            <script src="https://snap.licdn.com/li.lms-analytics/insight.min.js"></script>
            <script>_linkedin_partner_id = "123456";</script>
        </head>
        <body><h1>Marketing Tech Stack</h1></body>
        </html>
        """
        res = TechnologyExtractor.extract_from_artifact(_artifact_from_html(html))
        names = {t.name: t for t in res.technologies}
        assert "Google Analytics 4" in names
        assert "Google Tag Manager" in names
        assert "Meta Pixel" in names
        assert "LinkedIn Insight Tag" in names
        assert names["Google Analytics 4"].confidence >= 0.95
        assert names["Meta Pixel"].confidence >= 0.95
        assert names["LinkedIn Insight Tag"].confidence >= 0.95

    def test_ecommerce_shopify_woocommerce_magento(self):
        shop = _artifact_from_html('<html><body><div id="shopify-section-header"></div><script src="https://cdn.shopify.com/s/files/theme.js"></script></body></html>')
        assert any(t.name == "Shopify" and t.category == TechnologyCategory.ECOMMERCE for t in TechnologyExtractor.extract_from_artifact(shop).technologies)

        woo = _artifact_from_html('<html><body class="woocommerce"><script src="/wp-content/plugins/woocommerce/assets/js/frontend.js"></script></body></html>')
        woo_names = {t.name for t in TechnologyExtractor.extract_from_artifact(woo).technologies}
        assert "WooCommerce" in woo_names
        assert "WordPress" in woo_names

        mag = _artifact_from_html('<html><body><script type="text/x-magento-init">{}</script></body></html>', headers={"x-magento-vary": "1"})
        assert any(t.name == "Magento" and t.category == TechnologyCategory.ECOMMERCE for t in TechnologyExtractor.extract_from_artifact(mag).technologies)

    def test_web_servers_and_cloud_cdn_aws_azure_cloudflare(self):
        aws_art = _artifact_from_html(
            '<html><body><script src="https://d12345.cloudfront.net/app.js"></script></body></html>',
            headers={"server": "nginx/1.24.0", "via": "1.1 abc.cloudfront.net (CloudFront)", "x-amz-cf-id": "xyz123"},
        )
        aws_names = {t.name: t for t in TechnologyExtractor.extract_from_artifact(aws_art).technologies}
        assert "Nginx" in aws_names
        assert "AWS" in aws_names
        assert aws_names["AWS"].category == TechnologyCategory.CLOUD_INFRASTRUCTURE

        azure_art = _artifact_from_html(
            '<html><body><link rel="stylesheet" href="https://static.azureedge.net/site.css"></body></html>',
            headers={"server": "Apache/2.4.58", "x-azure-ref": "0abc123"},
        )
        az_names = {t.name: t for t in TechnologyExtractor.extract_from_artifact(azure_art).technologies}
        assert "Apache" in az_names
        assert "Microsoft Azure" in az_names
        assert az_names["Microsoft Azure"].category == TechnologyCategory.CLOUD_INFRASTRUCTURE

        cf_art = _artifact_from_html("<html><body></body></html>", headers={"server": "cloudflare", "cf-ray": "8123-SIN"})
        assert any(t.name == "Cloudflare" and t.category == TechnologyCategory.CDN for t in TechnologyExtractor.extract_from_artifact(cf_art).technologies)

    def test_false_positive_prevention_body_text_ignored(self):
        """Mentioning technology names in visible prose must NEVER trigger detection."""
        html = """
        <html>
        <head><title>IT Consulting Blog</title></head>
        <body>
            <h1>Comparing WordPress, Drupal, React, Angular, Vue.js, PHP, Python, Node.js, AWS, Azure, and Cloudflare</h1>
            <p>Our agency builds Shopify, Magento, and WooCommerce stores with Google Analytics 4, Meta Pixel, and LinkedIn Insight Tag.</p>
        </body>
        </html>
        """
        res = TechnologyExtractor.extract_from_artifact(_artifact_from_html(html))
        assert res.technologies == []
        assert res.total_technologies_detected == 0

    def test_missing_evidence_and_no_duplicates_across_pages(self):
        html = "<html><body><script src='/wp-content/a.js'></script><script src='/wp-content/b.js'></script></body></html>"
        art1 = _artifact_from_html(html, url="https://wp.example/")
        art2 = _artifact_from_html(html, url="https://wp.example/about")
        combined = TechnologyExtractor.extract_from_artifacts([art1, art2])
        wp_list = [t for t in combined.technologies if t.name == "WordPress"]
        assert len(wp_list) == 1
        assert len(wp_list[0].evidence) >= 1

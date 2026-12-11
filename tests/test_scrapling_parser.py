"""
tests/test_scrapling_parser.py
Automated tests for:
- A. Scrapling in-memory parser (valid, malformed, empty, bytes, unicode, CSS/XPath)
- B. Parser routing & fallback (WEBSITE_HTML_PARSER=legacy|scrapling|invalid)
- C. Content extraction regression (contacts, locations, offerings, footer, nav, tables)
- E. Security boundaries (no network calls from Scrapling, SafeSession-only transport)
"""

import socket
import sys
from unittest.mock import patch

import pytest

from app.crawler.html_extractor import DeterministicHTMLExtractor
from app.crawler.parsers import (
    HTMLParserFactory,
    LegacyHTMLParserAdapter,
    ParserConfigError,
    ScraplingHTMLParserAdapter,
    get_configured_parser_name,
)
from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.extractors.location_extractor import LocationExtractor
from app.intelligence.extractors.offering_extractor import OfferingExtractor
from app.intelligence.models import PageArtifact


# ---------------------------------------------------------------------------
# A. Scrapling Parser Tests
# ---------------------------------------------------------------------------

class TestScraplingParser:
    def test_valid_html_extraction(self):
        html = """
        <!DOCTYPE html>
        <html lang="en">
        <head>
            <title>Acme Industrial Corp</title>
            <meta name="description" content="Precision valves and industrial pumps">
            <link rel="stylesheet" href="/assets/app.css">
            <script type="application/ld+json">{"@type": "Organization", "name": "Acme Industrial Corp"}</script>
            <script src="/assets/bundle.js"></script>
        </head>
        <body>
            <!-- Built with precision -->
            <header><nav><a href="/products">Products</a><a href="/contact">Contact</a></nav></header>
            <main>
                <h1>Industrial Pumps &amp; Valves</h1>
                <p>We manufacture high-pressure centrifugal pumps in Houston, TX.</p>
            </main>
            <footer><p>Email: sales@acme-industrial.example</p></footer>
        </body>
        </html>
        """
        adapter = ScraplingHTMLParserAdapter()
        res = adapter.parse(html, base_url="https://acme-industrial.example/")

        assert res["title"] == "Acme Industrial Corp"
        assert res["meta_description"] == "Precision valves and industrial pumps"
        assert "Industrial Pumps & Valves" in res["headings"]
        assert ("https://acme-industrial.example/products", "Products") in res["links"]
        assert "https://acme-industrial.example/assets/bundle.js" in res["script_sources"]
        assert "https://acme-industrial.example/assets/app.css" in res["stylesheet_urls"]
        assert len(res["json_ld_blocks"]) == 1
        assert res["json_ld_blocks"][0]["name"] == "Acme Industrial Corp"
        assert any("Built with precision" in c for c in res["html_comments"])
        assert "manufacture high-pressure centrifugal pumps" in res["clean_body_text"]

    def test_malformed_html_recovery(self):
        malformed = """
        <html><head><title>Broken Corp</title>
        <body>
            <div class="header"><h1>Broken Corp Valves
            <div class="content"><p>We manufacture industrial valves
            <footer><a href="mailto:info@brokencorp.example">info@brokencorp.example
            <p>123 Industrial Way, Austin, TX 78701
        """
        adapter = ScraplingHTMLParserAdapter()
        res = adapter.parse(malformed, base_url="https://brokencorp.example/")

        assert res["title"] == "Broken Corp"
        assert any("Broken Corp Valves" in h for h in res["headings"])
        assert "info@brokencorp.example" in res["clean_body_text"]
        assert "Austin, TX 78701" in res["clean_body_text"]

    def test_empty_and_invalid_inputs(self):
        adapter = ScraplingHTMLParserAdapter()
        for bad in ["", "   \n\t  ", None]:
            res = adapter.parse(bad, base_url="https://example.com/")
            assert res["title"] is None
            assert res["headings"] == []
            assert res["links"] == []
            assert res["clean_body_text"] == ""

    def test_bytes_and_unicode_content(self):
        html_bytes = (
            "<html><head><title>München Maschinenbau GmbH — 日本語</title></head>"
            "<body><h1>Präzisionsgeräte &amp; Lösungen</h1><p>Straße 42, München</p></body></html>"
        ).encode("utf-8")
        adapter = ScraplingHTMLParserAdapter()
        res = adapter.parse(html_bytes, base_url="https://muenchen.example/")

        assert "München Maschinenbau GmbH" in res["title"]
        assert "Präzisionsgeräte & Lösungen" in res["headings"]
        assert "Straße 42, München" in res["clean_body_text"]

        # Latin-1 fallback bytes
        latin1_bytes = "<html><body><h1>Café</h1></body></html>".encode("latin-1")
        res_l1 = adapter.parse(latin1_bytes, base_url="https://cafe.example/")
        assert "Caf" in res_l1["clean_body_text"]

    def test_nested_dom_tables_and_selectors(self):
        html = """
        <html><body>
            <div class="wrapper"><div class="inner">
                <table>
                    <tr><th>Model</th><th>Pressure</th></tr>
                    <tr><td>Pump X1</td><td>500 PSI</td></tr>
                </table>
                <div class="product-card"><h3>Hydraulic Pump X1</h3><p>Heavy duty pump</p></div>
                <address>450 Market Street, San Francisco, CA 94105</address>
            </div></div>
        </body></html>
        """
        adapter = ScraplingHTMLParserAdapter()
        res = adapter.parse(html, base_url="https://example.com/")
        sections = res["structured_sections"]
        assert any("Pump X1" in row for row in sections["table_rows"])
        assert any("Hydraulic Pump X1" in card for card in sections["product_cards"])
        assert any("450 Market Street" in addr for addr in sections["address_texts"])


# ---------------------------------------------------------------------------
# B. Parser Routing & Fallback Tests
# ---------------------------------------------------------------------------

class TestParserRouting:
    def test_default_selects_legacy(self, monkeypatch):
        monkeypatch.delenv("WEBSITE_HTML_PARSER", raising=False)
        assert get_configured_parser_name() == "legacy"
        res = DeterministicHTMLExtractor.extract("<html><body><h1>Hi</h1></body></html>", "https://example.com/")
        assert res["parser_diagnostics"]["requested_parser"] == "legacy"
        assert res["parser_diagnostics"]["effective_parser"] == "legacy"
        assert res["parser_diagnostics"]["fallback_triggered"] is False

    def test_explicit_legacy_selects_legacy(self, monkeypatch):
        monkeypatch.setenv("WEBSITE_HTML_PARSER", "legacy")
        assert get_configured_parser_name() == "legacy"
        assert isinstance(HTMLParserFactory.get_adapter(), LegacyHTMLParserAdapter)

    def test_explicit_scrapling_selects_scrapling(self, monkeypatch):
        monkeypatch.setenv("WEBSITE_HTML_PARSER", "scrapling")
        assert get_configured_parser_name() == "scrapling"
        assert isinstance(HTMLParserFactory.get_adapter(), ScraplingHTMLParserAdapter)
        res = DeterministicHTMLExtractor.extract("<html><body><h1>Hi</h1></body></html>", "https://example.com/")
        assert res["parser_diagnostics"]["requested_parser"] == "scrapling"
        assert res["parser_diagnostics"]["effective_parser"] == "scrapling"
        assert res["parser_diagnostics"]["fallback_triggered"] is False

    def test_scrapling_failure_triggers_legacy_fallback(self, monkeypatch):
        monkeypatch.setenv("WEBSITE_HTML_PARSER", "scrapling")
        with patch.object(ScraplingHTMLParserAdapter, "parse", side_effect=RuntimeError("simulated lxml crash")):
            res = DeterministicHTMLExtractor.extract("<html><body><h1>Recovered</h1></body></html>", "https://example.com/")
        diag = res["parser_diagnostics"]
        assert diag["requested_parser"] == "scrapling"
        assert diag["effective_parser"] == "legacy"
        assert diag["fallback_triggered"] is True
        assert "simulated lxml crash" in diag["fallback_reason"]
        assert "Recovered" in res["headings"]

    def test_invalid_parser_config_raises_clear_error(self, monkeypatch):
        monkeypatch.setenv("WEBSITE_HTML_PARSER", "playwright_magic")
        with pytest.raises(ParserConfigError, match="Invalid WEBSITE_HTML_PARSER"):
            DeterministicHTMLExtractor.extract("<html><body><h1>Hi</h1></body></html>", "https://example.com/")


# ---------------------------------------------------------------------------
# C. Content Extraction Regression Tests (Scrapling -> PageArtifact -> Extractors)
# ---------------------------------------------------------------------------

class TestContentExtractionRegression:
    def _build_artifact(self, html: str, url: str = "https://acme-mfg.example/contact", page_type: str = "contact") -> PageArtifact:
        extracted = DeterministicHTMLExtractor.extract(html, base_url=url, parser_override="scrapling")
        return PageArtifact(
            requested_url=url,
            final_url=url,
            http_status=200,
            page_type=page_type,
            content_hash=DeterministicHTMLExtractor.compute_sha256(html.encode("utf-8")),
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

    def test_contacts_locations_and_offerings_via_scrapling(self):
        html = """
        <html>
        <head>
            <title>Acme Manufacturing Inc.</title>
            <script type="application/ld+json">{"@type": "Product", "name": "Robotic Welding Cells", "description": "Automated industrial welding systems"}</script>
        </head>
        <body>
            <nav><a href="/products">Products</a><a href="/contact">Contact Us</a></nav>
            <section>
                <h1>Industrial Automation Systems</h1>
                <p>Acme Manufacturing Inc. manufactures Robotic Welding Cells and CNC Milling Machines.</p>
                <p>We provide Predictive Maintenance Services for factory floors.</p>
            </section>
            <footer>
                <address>742 Evergreen Street, Chicago, IL 60601, United States</address>
                <p>Contact us: <a href="mailto:sales@acme-mfg.example">sales@acme-mfg.example</a> | +1-312-555-0199</p>
            </footer>
        </body>
        </html>
        """
        home_art = self._build_artifact(html, url="https://acme-mfg.example/", page_type="home")
        contact_art = self._build_artifact(html, url="https://acme-mfg.example/contact", page_type="contact")

        contacts = ContactExtractor.extract_from_artifacts([home_art, contact_art])
        assert any(e.value == "sales@acme-mfg.example" for e in contacts.emails)
        assert len(contacts.phones) >= 1

        locations = LocationExtractor.extract_from_artifacts([home_art, contact_art])
        assert len(locations.locations) >= 1
        loc = locations.locations[0]
        assert loc.locality and "Chicago" in loc.locality.value

        offerings = OfferingExtractor.extract_from_artifacts([home_art, contact_art])
        all_names = [
            (o.name.value if hasattr(o.name, "value") else str(o.name)).lower()
            for o in offerings
        ]
        assert any("robotic welding" in n or "cnc milling" in n or "predictive maintenance" in n for n in all_names)


# ---------------------------------------------------------------------------
# E. Security Boundary Regression Tests
# ---------------------------------------------------------------------------

class TestSecurityBoundaries:
    def test_scrapling_makes_zero_network_calls(self):
        """Verify Scrapling parser never opens sockets or imports network fetchers."""
        with patch.object(socket, "socket", side_effect=AssertionError("Network socket access forbidden during parsing")):
            res = DeterministicHTMLExtractor.extract(
                "<html><body><h1>Offline</h1></body></html>",
                base_url="https://offline.example/",
                parser_override="scrapling",
            )
        assert res["headings"] == ["Offline"]

        # Confirm Scrapling browser/network modules are not imported by parser
        assert "scrapling.fetchers" not in sys.modules

"""
tests/test_milestone4_3_locations.py
Comprehensive test suite for Phase 4 Milestone 4.3: Business Location & Physical Address Extraction.
Tests Schema.org PostalAddress extraction, structured visible text parsing, multiple office handling,
strict distinction between business location and hosting/server infrastructure, and deduplication.
"""

from unittest.mock import patch
import pytest

from app.intelligence.extractors.location_extractor import LocationExtractor
from app.intelligence.models import (
    EvidenceTuple,
    ExtractedBusinessLocation,
    ExtractedLocationResult,
    ExtractionMethod,
    PageArtifact,
)


class TestLocationExtractor:

    def test_complete_postal_address_json_ld(self):
        """Verify extraction of complete Schema.org PostalAddress from JSON-LD."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="loc1",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "Organization",
                "name": "Acme Global Solutions",
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": "100 Technology Square, Suite 400",
                    "addressLocality": "Cambridge",
                    "addressRegion": "MA",
                    "postalCode": "02139",
                    "addressCountry": "USA",
                },
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        assert len(result.locations) == 1
        loc = result.locations[0]
        assert loc.street_address.value == "100 Technology Square, Suite 400"
        assert loc.locality.value == "Cambridge"
        assert loc.region.value == "MA"
        assert loc.postal_code.value == "02139"
        assert loc.country.value == "USA"
        assert loc.confidence >= 0.95
        assert len(loc.evidence) >= 1
        assert loc.evidence[0].extraction_method == ExtractionMethod.STRUCTURED_JSON_LD

    def test_partial_postal_address_preserves_none_fields(self):
        """Verify that missing address fields remain None and are never guessed."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="loc2",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "Organization",
                "name": "Austin Tech Solutions",
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": "50 Innovation Way",
                    "addressLocality": "Austin",
                    # region, postalCode, and country are missing
                },
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        assert len(result.locations) == 1
        loc = result.locations[0]
        assert loc.street_address.value == "50 Innovation Way"
        assert loc.locality.value == "Austin"
        assert loc.region is None
        assert loc.postal_code is None
        assert loc.country is None

    def test_multiple_office_addresses_json_ld(self):
        """Verify extraction and preservation of multiple physical office locations."""
        artifact = PageArtifact(
            requested_url="https://example.com/locations",
            final_url="https://example.com/locations",
            http_status=200,
            page_type="about",
            content_hash="loc3",
            json_ld_blocks=[{
                "@type": "Organization",
                "name": "Global Tech Corp",
                "address": [
                    {
                        "@type": "PostalAddress",
                        "name": "North American Headquarters",
                        "streetAddress": "100 Broadway",
                        "addressLocality": "New York",
                        "addressRegion": "NY",
                        "postalCode": "10005",
                        "addressCountry": "USA",
                    },
                    {
                        "@type": "PostalAddress",
                        "name": "European Operations",
                        "streetAddress": "25 Bank Street",
                        "addressLocality": "London",
                        "postalCode": "E14 5JP",
                        "addressCountry": "UK",
                    },
                ],
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        assert len(result.locations) == 2
        cities = {loc.locality.value for loc in result.locations}
        assert "New York" in cities
        assert "London" in cities

    def test_structured_text_address_on_contact_page(self):
        """Verify extraction of US address format from visible text on a contact page."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact-us",
            final_url="https://example.com/contact-us",
            http_status=200,
            page_type="contact",
            content_hash="loc4",
            clean_body_text="Visit our office at 450 North Michigan Avenue, Suite 1200, Chicago, IL 60611, USA. Parking available.",
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        assert len(result.locations) == 1
        loc = result.locations[0]
        assert "450 North Michigan Avenue" in loc.street_address.value
        assert loc.locality.value == "Chicago"
        assert loc.region.value == "IL"
        assert loc.postal_code.value == "60611"
        assert loc.country.value == "USA"
        assert loc.evidence[0].extraction_method == ExtractionMethod.REGEX_BODY_TEXT

    def test_uk_structured_text_address(self):
        """Verify extraction of UK address format from visible contact text."""
        artifact = PageArtifact(
            requested_url="https://example.co.uk/contact",
            final_url="https://example.co.uk/contact",
            http_status=200,
            page_type="contact",
            content_hash="loc5",
            clean_body_text="Registered office: 10 Downing Street, London, SW1A 2AA. Open Monday to Friday.",
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        assert len(result.locations) == 1
        loc = result.locations[0]
        assert "10 Downing Street" in loc.street_address.value
        assert loc.locality.value == "London"
        assert loc.postal_code.value == "SW1A 2AA"
        assert loc.country.value == "UK"

    def test_hosting_vs_business_location_distinction(self):
        """Strict guard: server headers and CDN proxy signals are NEVER treated as company physical locations."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="loc6",
            headers={
                "server": "cloudflare",
                "cf-ray": "84a123-ORD",  # ORD is Chicago airport datacenter code
                "x-served-by": "cache-iad-kiad1234-IAD",  # IAD is Northern Virginia datacenter
            },
            clean_body_text="Welcome to our cloud-native enterprise application platform.",
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        # Datacenter, edge proxy, and CDN headers must NOT be extracted as business addresses
        assert len(result.locations) == 0

    def test_location_deduplication(self):
        """Verify that identical addresses declared across multiple pages are deduplicated and combine evidence."""
        art1 = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="loc7a",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "Organization",
                "name": "Boulder Innovations",
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": "700 Innovation Drive",
                    "addressLocality": "Boulder",
                    "addressRegion": "CO",
                    "postalCode": "80301",
                    "addressCountry": "USA",
                },
            }],
        )
        art2 = PageArtifact(
            requested_url="https://example.com/contact-us",
            final_url="https://example.com/contact-us",
            http_status=200,
            page_type="contact",
            content_hash="loc7b",
            clean_body_text="HQ: 700 Innovation Drive, Boulder, CO 80301, USA.",
        )

        combined = LocationExtractor.extract_from_artifacts([art1, art2])

        assert len(combined.locations) == 1
        loc = combined.locations[0]
        assert loc.locality.value == "Boulder"
        # Evidence from both JSON-LD and contact text must be preserved
        assert len(loc.evidence) == 2
        methods = {e.extraction_method for e in loc.evidence}
        assert ExtractionMethod.STRUCTURED_JSON_LD in methods
        assert ExtractionMethod.REGEX_BODY_TEXT in methods

    def test_malformed_json_ld_address_handling(self):
        """Verify that malformed or non-dictionary address nodes fail safely without crashing."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="loc8",
            json_ld_blocks=[
                {"@type": "Organization", "address": "Not a dict address"},
                {"@type": "PostalAddress", "invalid_key": 12345},
            ],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        assert len(result.locations) == 0

    def test_location_evidence_provenance_and_score_bounds(self):
        """Verify evidence provenance completeness and score bounds in [0.0, 1.0]."""
        artifact = PageArtifact(
            requested_url="https://example.com/about",
            final_url="https://example.com/about",
            http_status=200,
            content_hash="loc9",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "Corporation",
                "name": "Seattle Tech Inc",
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": "1 First Street",
                    "addressLocality": "Seattle",
                    "postalCode": "98101",
                },
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)
        loc = result.locations[0]

        assert 0.0 <= loc.confidence <= 1.0
        assert len(loc.evidence) >= 1
        for ev in loc.evidence:
            assert 0.0 <= ev.heuristic_score <= 1.0
            assert ev.source_url == "https://example.com/about"
            assert ev.supporting_text != ""

    def test_no_network_calls_during_location_extraction(self):
        """Verify that LocationExtractor operates strictly in-memory without initiating network calls."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            page_type="contact",
            content_hash="loc10",
            clean_body_text="Office: 100 Main St, Austin, TX 78701, USA.",
        )

        with patch("urllib3.connectionpool.HTTPConnectionPool.urlopen") as mock_url:
            mock_url.side_effect = RuntimeError("Network call attempted during location extraction!")
            res = LocationExtractor.extract_from_artifact(artifact)
            assert res.total_locations_detected == 1
            mock_url.assert_not_called()

    def test_deterministic_repeated_location_extraction(self):
        """Verify 100% deterministic results across consecutive runs."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            page_type="contact",
            content_hash="loc11",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "Organization",
                "name": "Market HQ",
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": "200 Market Street",
                    "addressLocality": "San Francisco",
                    "addressRegion": "CA",
                    "postalCode": "94105",
                    "addressCountry": "USA",
                },
            }],
        )

        run1 = LocationExtractor.extract_from_artifact(artifact)
        for _ in range(5):
            run2 = LocationExtractor.extract_from_artifact(artifact)
            assert run1.total_locations_detected == run2.total_locations_detected
            assert run1.locations[0].street_address.value == run2.locations[0].street_address.value
            assert run1.locations[0].locality.value == run2.locations[0].locality.value
            assert run1.locations[0].confidence == run2.locations[0].confidence

    def test_non_location_bearing_pages_ignored_for_text_regex(self):
        """Verify that non-contact / non-about pages (e.g. blog comments, generic articles) ignore text address regex."""
        artifact = PageArtifact(
            requested_url="https://example.com/blog/article-1",
            final_url="https://example.com/blog/article-1",
            http_status=200,
            page_type="other",
            content_hash="loc12",
            clean_body_text="In an example story, a character walked down 123 Fake Street, Springfield, IL 62701, USA in the novel.",
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        # Page is not a contact/about page, so incidental text addresses in blog posts are ignored
        assert len(result.locations) == 0

    def test_local_business_with_nested_postal_address(self):
        """M-01: Verify LocalBusiness with nested PostalAddress is accepted as legitimate company location."""
        artifact = PageArtifact(
            requested_url="https://example.com/store",
            final_url="https://example.com/store",
            http_status=200,
            content_hash="loc_lb",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "LocalBusiness",
                "name": "Downtown Hardware Store",
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": "350 Elm Street",
                    "addressLocality": "Portland",
                    "addressRegion": "OR",
                    "postalCode": "97201",
                    "addressCountry": "USA",
                },
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        assert len(result.locations) == 1
        loc = result.locations[0]
        assert loc.street_address.value == "350 Elm Street"
        assert loc.locality.value == "Portland"
        assert loc.region.value == "OR"
        assert loc.postal_code.value == "97201"

    def test_event_venue_address_rejected(self):
        """M-01: Verify addresses belonging to Event entities are rejected and never attributed as company offices."""
        artifact = PageArtifact(
            requested_url="https://example.com/events/annual-summit",
            final_url="https://example.com/events/annual-summit",
            http_status=200,
            content_hash="loc_event",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "Event",
                "name": "Global Tech Summit 2026",
                "location": {
                    "@type": "Place",
                    "name": "Metropolitan Convention Center",
                    "address": {
                        "@type": "PostalAddress",
                        "streetAddress": "800 Convention Blvd",
                        "addressLocality": "Las Vegas",
                        "addressRegion": "NV",
                        "postalCode": "89109",
                        "addressCountry": "USA",
                    },
                },
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        # Event venue must NOT be attributed as a company office
        assert len(result.locations) == 0

    def test_job_posting_address_rejected(self):
        """M-01: Verify addresses belonging to JobPosting entities are rejected."""
        artifact = PageArtifact(
            requested_url="https://example.com/careers/lead-developer",
            final_url="https://example.com/careers/lead-developer",
            http_status=200,
            content_hash="loc_job",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "JobPosting",
                "title": "Lead Software Engineer",
                "jobLocation": {
                    "@type": "Place",
                    "address": {
                        "@type": "PostalAddress",
                        "streetAddress": "999 Remote Work Hub Way",
                        "addressLocality": "Denver",
                        "addressRegion": "CO",
                        "postalCode": "80202",
                        "addressCountry": "USA",
                    },
                },
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        # Job posting site must NOT be attributed as a company office
        assert len(result.locations) == 0

    def test_standalone_postal_address_rejected_without_company_context(self):
        """M-01: Verify standalone PostalAddress without enclosing company entity is rejected."""
        artifact = PageArtifact(
            requested_url="https://example.com/some-page",
            final_url="https://example.com/some-page",
            http_status=200,
            content_hash="loc_standalone",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@type": "PostalAddress",
                "streetAddress": "404 Generic Lane",
                "addressLocality": "Nowhere",
                "postalCode": "00000",
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        # Standalone PostalAddress has no corporate attribution
        assert len(result.locations) == 0

    def test_graph_structure_with_company_and_event(self):
        """M-01: Verify in @graph structures, company address is retained while event address is rejected."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="loc_graph",
            json_ld_blocks=[{
                "@context": "https://schema.org",
                "@graph": [
                    {
                        "@type": "Organization",
                        "name": "Valid Enterprise Inc",
                        "address": {
                            "@type": "PostalAddress",
                            "streetAddress": "100 Corporate Plaza",
                            "addressLocality": "Dallas",
                            "addressRegion": "TX",
                            "postalCode": "75201",
                            "addressCountry": "USA",
                        },
                    },
                    {
                        "@type": "Event",
                        "name": "Sponsored Webinar Dinner",
                        "location": {
                            "@type": "Place",
                            "address": {
                                "@type": "PostalAddress",
                                "streetAddress": "555 Dining Row",
                                "addressLocality": "Austin",
                                "addressRegion": "TX",
                                "postalCode": "78701",
                            },
                        },
                    },
                ],
            }],
        )
        result = LocationExtractor.extract_from_artifact(artifact)

        assert len(result.locations) == 1
        loc = result.locations[0]
        assert loc.street_address.value == "100 Corporate Plaza"
        assert loc.locality.value == "Dallas"

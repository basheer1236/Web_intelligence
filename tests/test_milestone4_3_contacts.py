"""
tests/test_milestone4_3_contacts.py
Comprehensive test suite for Phase 4 Milestone 4.3: Business Contact & Social Intelligence Extraction.
Tests email extraction, phone normalization, social profile verification, false-positive rejection,
contact page identification, multi-page aggregation, and evidence provenance.
"""

from unittest.mock import patch
import pytest

from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.models import (
    EvidenceTuple,
    ExtractedContactResult,
    ExtractionMethod,
    PageArtifact,
    SocialPlatform,
)


class TestContactExtractor:

    def test_extract_mailto_link_email(self):
        """Verify extraction and normalization of email from mailto: anchor link."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h1",
            anchor_links=[
                ("mailto:Support@ExampleCorp.com?subject=Help%20Request", "Contact Customer Support"),
            ],
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.emails) == 1
        em = result.emails[0]
        assert em.value == "support@examplecorp.com"
        assert em.raw_value == "Support@ExampleCorp.com"
        assert em.confidence >= 0.95
        assert len(em.evidence) == 1
        assert em.evidence[0].extraction_method == ExtractionMethod.REGEX_ANCHOR
        assert em.evidence[0].source_url == "https://example.com/contact"
        assert "Support@ExampleCorp.com" in em.evidence[0].supporting_text

    def test_extract_visible_text_email(self):
        """Verify extraction of valid business email address from visible body text."""
        artifact = PageArtifact(
            requested_url="https://example.com/about",
            final_url="https://example.com/about",
            http_status=200,
            content_hash="h2",
            clean_body_text="For corporate media inquiries please reach out to press.office@globaltech-solutions.org directly.",
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.emails) == 1
        em = result.emails[0]
        assert em.value == "press.office@globaltech-solutions.org"
        assert em.confidence >= 0.85
        assert em.evidence[0].extraction_method == ExtractionMethod.REGEX_BODY_TEXT

    def test_extract_obfuscated_email(self):
        """Verify deterministic de-obfuscation of [at] and [dot] email patterns."""
        artifact = PageArtifact(
            requested_url="https://example.com/team",
            final_url="https://example.com/team",
            http_status=200,
            content_hash="h3",
            clean_body_text="Send partnership proposals to business.dev [at] acme-robotics [dot] io at anytime.",
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.emails) == 1
        em = result.emails[0]
        assert em.value == "business.dev@acme-robotics.io"
        assert em.evidence[0].extraction_method == ExtractionMethod.DETERMINISTIC_HEURISTIC
        assert em.evidence[0].is_directly_observed is False
        assert em.confidence == 0.80

    def test_reject_invalid_and_placeholder_emails(self):
        """Verify that dummy emails, template placeholders, and image filenames are strictly rejected."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h4",
            anchor_links=[
                ("mailto:name@domain.com", "Dummy link"),
                ("mailto:user@example.com", "Template link"),
                ("https://example.com/assets/banner@2x.png", "Image asset"),
            ],
            clean_body_text="Contact someone@test.com or test@test.com or support@example.com for dummy info.",
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.emails) == 0

    def test_email_deduplication_and_multi_page_aggregation(self):
        """Verify emails on multiple pages are normalized, deduplicated, and preserve all source URLs."""
        art1 = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h5a",
            anchor_links=[("mailto:info@acme.com", "Email us")],
        )
        art2 = PageArtifact(
            requested_url="https://example.com/contact-us",
            final_url="https://example.com/contact-us",
            http_status=200,
            page_type="contact",
            content_hash="h5b",
            clean_body_text="Direct inquiries: INFO@ACME.COM.",
        )

        combined = ContactExtractor.extract_from_artifacts([art1, art2])

        assert len(combined.emails) == 1
        em = combined.emails[0]
        assert em.value == "info@acme.com"
        assert em.is_contact_page is True
        assert len(em.source_pages) == 2
        assert "https://example.com/" in em.source_pages
        assert "https://example.com/contact-us" in em.source_pages
        assert len(em.evidence) == 2

    def test_extract_tel_link_phone(self):
        """Verify extraction and normalization of telephone from tel: anchor link."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h6",
            anchor_links=[("tel:+18005550199", "Call Toll-Free (800) 555-0199")],
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.phones) == 1
        phone = result.phones[0]
        assert phone.value == "+1-800-555-0199"
        assert "800" in phone.raw_value
        assert phone.phone_type == "toll_free"
        assert phone.confidence >= 0.95
        assert phone.evidence[0].extraction_method == ExtractionMethod.REGEX_ANCHOR

    def test_extract_json_ld_phone(self):
        """Verify extraction of telephone from Schema.org Organization JSON-LD."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h7",
            json_ld_blocks=[{
                "@type": "Organization",
                "name": "Acme Corp",
                "telephone": "+1 (512) 555-4321",
            }],
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.phones) == 1
        phone = result.phones[0]
        assert phone.value == "+1-512-555-4321"
        assert phone.raw_value == "+1 (512) 555-4321"
        assert phone.phone_type == "office"
        assert phone.confidence >= 0.95
        assert phone.evidence[0].extraction_method == ExtractionMethod.STRUCTURED_JSON_LD

    def test_reject_short_numbers_and_years(self):
        """Verify rejection of dates, years, product SKUs, and short numbers."""
        artifact = PageArtifact(
            requested_url="https://example.com/products",
            final_url="https://example.com/products",
            http_status=200,
            content_hash="h8",
            clean_body_text="Founded in 1999 and updated in 2024. SKU-12345. Price: $1,234.56. Call 000-000-0000.",
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.phones) == 0

    def test_international_phone_preservation(self):
        """Verify international telephone format normalization with leading plus."""
        artifact = PageArtifact(
            requested_url="https://uk.example.com/contact",
            final_url="https://uk.example.com/contact",
            http_status=200,
            content_hash="h9",
            clean_body_text="London Headquarters: +44 20 7946 0958 for international operations.",
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.phones) == 1
        phone = result.phones[0]
        assert phone.value.startswith("+")
        assert "442079460958" in phone.value.replace("-", "")

    def test_social_linkedin_normalization(self):
        """Verify LinkedIn company profile normalization and query param stripping."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h10",
            anchor_links=[
                ("https://www.linkedin.com/company/acme-innovations-inc/?trk=public_profile", "LinkedIn"),
            ],
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.social_links) == 1
        link = result.social_links[0]
        assert link.platform == SocialPlatform.LINKEDIN
        assert link.url == "https://www.linkedin.com/company/acme-innovations-inc"
        assert link.handle == "acme-innovations-inc"
        assert link.confidence >= 0.95

    def test_social_all_five_platforms(self):
        """Verify extraction and classification across all 5 supported social platforms."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h11",
            anchor_links=[
                ("https://www.linkedin.com/company/techcorp", "LinkedIn"),
                ("https://facebook.com/techcorp-official", "Facebook"),
                ("https://instagram.com/techcorp_life", "Instagram"),
                ("https://youtube.com/@TechCorpMedia", "YouTube"),
                ("https://x.com/TechCorpGlobal", "Twitter"),
            ],
        )
        result = ContactExtractor.extract_from_artifact(artifact)
        platform_map = {s.platform: s for s in result.social_links}

        assert len(platform_map) == 5
        assert SocialPlatform.LINKEDIN in platform_map
        assert SocialPlatform.FACEBOOK in platform_map
        assert SocialPlatform.INSTAGRAM in platform_map
        assert SocialPlatform.YOUTUBE in platform_map
        assert SocialPlatform.TWITTER_X in platform_map

        assert platform_map[SocialPlatform.TWITTER_X].handle == "techcorpglobal"
        assert platform_map[SocialPlatform.YOUTUBE].handle == "TechCorpMedia"

    def test_social_false_positive_and_spoofed_domains(self):
        """Verify rejection of spoofed domains containing platform names."""
        artifact = PageArtifact(
            requested_url="https://example.com/",
            final_url="https://example.com/",
            http_status=200,
            content_hash="h12",
            anchor_links=[
                ("https://faketwitter.com/acme", "Fake Twitter"),
                ("https://linkedin.attacker.com/company/acme", "Spoofed LinkedIn"),
                ("https://myfacebook.com/acme", "Spoofed Facebook"),
            ],
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.social_links) == 0

    def test_social_share_and_intent_links_exclusion(self):
        """Verify exclusion of social sharing, login, and root platform URLs."""
        artifact = PageArtifact(
            requested_url="https://example.com/blog/article",
            final_url="https://example.com/blog/article",
            http_status=200,
            content_hash="h13",
            anchor_links=[
                ("https://twitter.com/intent/tweet?text=Great+article", "Tweet this"),
                ("https://www.linkedin.com/shareArticle?mini=true&url=...", "Share on LinkedIn"),
                ("https://www.facebook.com/sharer/sharer.php?u=...", "Share on FB"),
                ("https://facebook.com/", "Generic FB Root"),
                ("https://instagram.com/", "Generic IG Root"),
            ],
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.social_links) == 0

    def test_contact_pages_discovery(self):
        """Verify detection of dedicated contact page URLs."""
        art1 = PageArtifact(
            requested_url="https://example.com/about/contact-us",
            final_url="https://example.com/about/contact-us",
            http_status=200,
            page_type="contact",
            content_hash="h14a",
        )
        art2 = PageArtifact(
            requested_url="https://example.com/get-in-touch",
            final_url="https://example.com/get-in-touch",
            http_status=200,
            page_type="other",
            content_hash="h14b",
        )
        art3 = PageArtifact(
            requested_url="https://example.com/products",
            final_url="https://example.com/products",
            http_status=200,
            page_type="products",
            content_hash="h14c",
        )

        result = ContactExtractor.extract_from_artifacts([art1, art2, art3])

        assert len(result.contact_pages) == 2
        assert "https://example.com/about/contact-us" in result.contact_pages
        assert "https://example.com/get-in-touch" in result.contact_pages
        assert "https://example.com/products" not in result.contact_pages

    def test_no_network_calls_during_contact_extraction(self):
        """Verify that ContactExtractor operates 100% in-memory without initiating network calls."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h15",
            anchor_links=[
                ("mailto:info@acme.com", "Email"),
                ("tel:+15551234567", "Phone"),
                ("https://twitter.com/acme", "Twitter"),
            ],
        )

        with patch("urllib3.connectionpool.HTTPConnectionPool.urlopen") as mock_url:
            mock_url.side_effect = RuntimeError("Network call attempted during contact extraction!")
            res = ContactExtractor.extract_from_artifact(artifact)
            assert res.total_emails_detected == 1
            assert res.total_phones_detected == 1
            assert res.total_social_links_detected == 1
            mock_url.assert_not_called()

    def test_linkedin_personal_profiles_rejected_m02(self):
        """M-02: Verify LinkedIn /in/ personal profiles are rejected while /company/ and /school/ are accepted."""
        artifact = PageArtifact(
            requested_url="https://example.com/team",
            final_url="https://example.com/team",
            http_status=200,
            content_hash="h_soc_m02",
            anchor_links=[
                ("https://www.linkedin.com/in/john-doe-ceo", "CEO Profile"),
                ("https://www.linkedin.com/company/acme-corp", "Acme LinkedIn"),
                ("https://www.linkedin.com/school/mit", "MIT Alumni"),
            ],
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.social_links) == 2
        urls = {s.url for s in result.social_links}
        assert "https://www.linkedin.com/company/acme-corp" in urls
        assert "https://www.linkedin.com/school/mit" in urls
        assert not any("/in/" in s.url for s in result.social_links)

    def test_multiple_mailto_recipients_comma_and_semicolon_l01(self):
        """L-01: Verify multi-recipient mailto: links separated by comma or semicolon are correctly parsed."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h_email_l01",
            anchor_links=[
                ("mailto:sales@acme.com, support@acme.com?subject=Inquiry", "Sales & Support"),
                ("mailto:press@acme.com;media@acme.com", "Media Contacts"),
            ],
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.emails) == 4
        emails = {e.value for e in result.emails}
        assert "sales@acme.com" in emails
        assert "support@acme.com" in emails
        assert "press@acme.com" in emails
        assert "media@acme.com" in emails

    def test_phone_extensions_parsing_l02(self):
        """L-02: Verify phone extensions (ext. 101, x204, ;ext=) are parsed into extension field without corrupting digits."""
        artifact = PageArtifact(
            requested_url="https://example.com/contact",
            final_url="https://example.com/contact",
            http_status=200,
            content_hash="h_phone_l02",
            anchor_links=[
                ("tel:+15551234567;ext=204", "Direct Dial with Extension"),
            ],
            clean_body_text="For corporate billing, call +1 (555) 987-6543 ext. 101 during business hours.",
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.phones) == 2
        p_by_val = {p.value: p for p in result.phones}
        
        # Verify first phone (tel: anchor link)
        assert "+1-555-123-4567" in p_by_val
        p1 = p_by_val["+1-555-123-4567"]
        assert p1.extension == "204"

        # Verify second phone (visible text with ext.)
        assert "+1-555-987-6543" in p_by_val
        p2 = p_by_val["+1-555-987-6543"]
        assert p2.extension == "101"

    def test_domestic_international_phone_formats_l03(self):
        """L-03: Verify Indian domestic mobile/landline and UK domestic numbers extract without inventing country codes."""
        artifact = PageArtifact(
            requested_url="https://example.com/locations",
            final_url="https://example.com/locations",
            http_status=200,
            content_hash="h_phone_l03",
            clean_body_text=(
                "Delhi Office: 011-23456789. "
                "India Support Mobile: 98765 43210. "
                "London UK Office: 020 7946 0958."
            ),
        )
        result = ContactExtractor.extract_from_artifact(artifact)

        assert len(result.phones) == 3
        p_by_val = {p.value: p for p in result.phones}

        # Indian landline: 011-23456789 (no +91 invented)
        assert "011-23456789" in p_by_val
        p_in_land = p_by_val["011-23456789"]
        assert p_in_land.phone_type == "office"
        assert not p_in_land.value.startswith("+")

        # Indian mobile: 98765-43210 (no +91 invented)
        assert "98765-43210" in p_by_val
        p_in_mob = p_by_val["98765-43210"]
        assert p_in_mob.phone_type == "mobile"
        assert not p_in_mob.value.startswith("+")

        # UK domestic: 020-7946-0958 (no +44 invented)
        assert "020-7946-0958" in p_by_val
        p_uk = p_by_val["020-7946-0958"]
        assert p_uk.phone_type == "office"
        assert not p_uk.value.startswith("+")

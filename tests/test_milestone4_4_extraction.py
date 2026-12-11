"""
tests/test_milestone4_4_extraction.py
Comprehensive test suite for Phase 4 Milestone 4.4.2:
1. Anchor B Deterministic Offering Extraction (OfferingExtractor)
2. Anchor C Legal Entity Normalization & Identity Reconciliation (legal_name_normalizer)
"""

import pytest

from app.intelligence.extractors.legal_name_normalizer import (
    normalize_legal_name,
    reconcile_company_identity,
)
from app.intelligence.extractors.offering_extractor import OfferingExtractor
from app.intelligence.models import (
    CompanyIdentity,
    EvidenceTuple,
    ExtractedProduct,
    ExtractedService,
    ExtractedSolution,
    ExtractedUnclassifiedOffering,
    ExtractedValue,
    ExtractionMethod,
    IdentityReconciliationState,
    OfferingOwnership,
    OfferingType,
    PageArtifact,
)


# ============================================================================
# 1. ANCHOR B TESTS: DETERMINISTIC OFFERING EXTRACTION
# ============================================================================

class TestAnchorBExtraction:

    def test_multi_word_technical_name_with_internal_preposition(self):
        """Verify 'Sensor with Modbus Interface' protects internal 'with' and extracts cleanly."""
        artifact = PageArtifact(
            requested_url="https://example.com/products",
            final_url="https://example.com/products",
            http_status=200,
            content_hash="h1",
            clean_body_text="We engineer the Sensor with Modbus Interface at our Munich lab.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Sensor with Modbus Interface"
        assert off.offering_type == OfferingType.PRODUCT
        assert off.ownership == OfferingOwnership.PROPRIETARY
        assert off.confidence >= 0.85

    def test_multi_word_platform_for_enterprises_purpose_stripped(self):
        """Verify 'CloudGate Platform for enterprises' extracts 'CloudGate Platform' and strips context."""
        artifact = PageArtifact(
            requested_url="https://example.com/solutions",
            final_url="https://example.com/solutions",
            http_status=200,
            content_hash="h2",
            clean_body_text="We develop the CloudGate Platform for enterprises in Berlin.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "CloudGate Platform"
        assert off.offering_type == OfferingType.UNCLASSIFIED
        assert isinstance(off, ExtractedUnclassifiedOffering)
        assert off.ownership == OfferingOwnership.PROPRIETARY

    def test_two_item_coordinated_list(self):
        """Verify 'Our products include Titan-500 and Titan-600.' extracts two distinct offerings."""
        artifact = PageArtifact(
            requested_url="https://example.com/home",
            final_url="https://example.com/home",
            http_status=200,
            content_hash="h3",
            clean_body_text="Our products include Titan-500 and Titan-600.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 2
        names = {o.name for o in offerings}
        assert names == {"Titan-500", "Titan-600"}
        for o in offerings:
            assert o.offering_type == OfferingType.PRODUCT
            assert o.ownership == OfferingOwnership.PROPRIETARY

    def test_three_item_coordinated_list(self):
        """Verify 'We develop Alpha, Beta, and Gamma.' extracts 3 items."""
        artifact = PageArtifact(
            requested_url="https://example.com/about",
            final_url="https://example.com/about",
            http_status=200,
            content_hash="h4",
            clean_body_text="We develop Alpha, Beta, and Gamma at our Munich facility.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 3
        names = {o.name for o in offerings}
        assert names == {"Alpha", "Beta", "Gamma"}

    def test_four_item_coordinated_list(self):
        """Verify 4 items in a list: 'We engineer Model A, Model B, Model C, and Model D.'"""
        artifact = PageArtifact(
            requested_url="https://example.com/models",
            final_url="https://example.com/models",
            http_status=200,
            content_hash="h5",
            clean_body_text="We engineer Model A, Model B, Model C, and Model D.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 4
        names = {o.name for o in offerings}
        assert names == {"Model A", "Model B", "Model C", "Model D"}

    def test_eight_item_maximum_accepted(self):
        """Verify coordinated list with exactly 8 items is accepted."""
        text = "Our products include Item 1, Item 2, Item 3, Item 4, Item 5, Item 6, Item 7, and Item 8."
        artifact = PageArtifact(
            requested_url="https://example.com/catalog",
            final_url="https://example.com/catalog",
            http_status=200,
            content_hash="h6",
            clean_body_text=text,
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 8

    def test_nine_item_rejection_fails_closed(self):
        """Verify coordinated list with >8 items (9 items) fails closed to avoid navigation dumps."""
        text = "Our products include Item 1, Item 2, Item 3, Item 4, Item 5, Item 6, Item 7, Item 8, and Item 9."
        artifact = PageArtifact(
            requested_url="https://example.com/nav",
            final_url="https://example.com/nav",
            http_status=200,
            content_hash="h7",
            clean_body_text=text,
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        # Exceeds 8-item ceiling -> fails closed
        assert len(offerings) == 0

    def test_action_verb_rejection(self):
        """Verify standalone action verbs are rejected as offering names."""
        artifact = PageArtifact(
            requested_url="https://example.com/goals",
            final_url="https://example.com/goals",
            http_status=200,
            content_hash="h8",
            clean_body_text="Our products include manage, support, and distribute.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 0

    def test_compound_predicate_manufacturing_vs_reseller(self):
        """Verify 'We manufacture industrial pumps and distribute Siemens controllers.' splits agency."""
        artifact = PageArtifact(
            requested_url="https://example.com/offerings",
            final_url="https://example.com/offerings",
            http_status=200,
            content_hash="h9",
            clean_body_text="We manufacture industrial pumps and distribute Siemens controllers.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 2

        by_name = {o.name: o for o in offerings}
        assert "industrial pumps" in by_name
        assert "Siemens controllers" in by_name

        assert by_name["industrial pumps"].ownership == OfferingOwnership.PROPRIETARY
        assert by_name["industrial pumps"].confidence >= 0.85

        assert by_name["Siemens controllers"].ownership == OfferingOwnership.RESELLER_CATALOG
        assert by_name["Siemens controllers"].confidence == 0.50

    def test_compound_predicate_develop_and_resell(self):
        """Verify 'We develop CloudGate and resell Cisco routers.'"""
        artifact = PageArtifact(
            requested_url="https://example.com/tech",
            final_url="https://example.com/tech",
            http_status=200,
            content_hash="h10",
            clean_body_text="We develop CloudGate and resell Cisco routers.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 2

        by_name = {o.name: o for o in offerings}
        assert by_name["CloudGate"].ownership == OfferingOwnership.PROPRIETARY
        assert by_name["Cisco routers"].ownership == OfferingOwnership.RESELLER_CATALOG

    def test_passive_attributive_third_party_classified_correctly(self):
        """Verify 'OptiSensor is manufactured by External Supplier Ltd' attributes as THIRD_PARTY."""
        artifact = PageArtifact(
            requested_url="https://example.com/parts",
            final_url="https://example.com/parts",
            http_status=200,
            content_hash="h11",
            clean_body_text="The OptiSensor is manufactured by External Supplier Ltd.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "OptiSensor"
        assert off.ownership == OfferingOwnership.THIRD_PARTY
        assert off.confidence == 0.45

    def test_passive_attributive_proprietary_when_agent_matches(self):
        """Verify 'The Titan-500 is manufactured by Acme Corp' attributes as PROPRIETARY."""
        artifact = PageArtifact(
            requested_url="https://example.com/about",
            final_url="https://example.com/about",
            http_status=200,
            content_hash="h12",
            clean_body_text="The Titan-500 is manufactured by Acme Corp.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Titan-500"
        assert off.ownership == OfferingOwnership.PROPRIETARY
        assert off.confidence >= 0.85

    def test_product_service_solution_distinctions(self):
        """Verify lexical categorization into Product, Service, and Solution."""
        artifact = PageArtifact(
            requested_url="https://example.com/services",
            final_url="https://example.com/services",
            http_status=200,
            content_hash="h13",
            clean_body_text=(
                "Our offerings include Predictive Maintenance Consulting, "
                "SmartFactory Enterprise Suite, and Fiber Laser 500."
            ),
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 3

        by_name = {o.name: o for o in offerings}
        assert isinstance(by_name["Predictive Maintenance Consulting"], ExtractedService)
        assert isinstance(by_name["SmartFactory Enterprise Suite"], ExtractedSolution)
        assert isinstance(by_name["Fiber Laser 500"], ExtractedProduct)

    def test_schema_org_json_ld_product_extraction(self):
        """Verify structured Product extraction from JSON-LD blocks."""
        artifact = PageArtifact(
            requested_url="https://example.com/product/101",
            final_url="https://example.com/product/101",
            http_status=200,
            content_hash="h14",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "RoboArm Pro 200",
                    "sku": "ROBO-200-X",
                    "description": "6-axis industrial articulated robot arm",
                    "category": "Robotics",
                    "brand": {"@type": "Brand", "name": "Acme Corp"},
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert isinstance(off, ExtractedProduct)
        assert off.name == "RoboArm Pro 200"
        assert off.sku == "ROBO-200-X"
        assert off.ownership == OfferingOwnership.PROPRIETARY
        assert off.confidence == 0.85
        assert len(off.evidence) == 1
        assert off.evidence[0].extraction_method == ExtractionMethod.STRUCTURED_JSON_LD

    def test_disallowed_page_types_excluded(self):
        """Verify blog, news, jobs, and privacy pages are excluded from offering extraction."""
        artifact = PageArtifact(
            requested_url="https://example.com/blog/trends",
            final_url="https://example.com/blog/trends",
            http_status=200,
            content_hash="h15",
            page_type="blog",
            clean_body_text="We manufacture the BlogWidget 3000.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact)
        assert len(offerings) == 0

    def test_corroboration_boost_across_distinct_urls(self):
        """Verify +0.05 corroboration boost when candidate is discovered across >=2 distinct URLs."""
        art1 = PageArtifact(
            requested_url="https://example.com/page1",
            final_url="https://example.com/page1",
            http_status=200,
            content_hash="h16",
            clean_body_text="We manufacture the Alpha Laser in Munich.",
        )
        art2 = PageArtifact(
            requested_url="https://example.com/page2",
            final_url="https://example.com/page2",
            http_status=200,
            content_hash="h17",
            clean_body_text="Our products include Alpha Laser for industrial use.",
        )
        offerings = OfferingExtractor.extract_from_artifacts([art1, art2])
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Alpha Laser"
        assert len(off.source_pages) == 2
        # Base 0.85 + 0.05 corroboration boost = 0.90
        assert off.confidence == 0.90

    def test_boilerplate_deduplication_prevents_inflation(self):
        """Verify identical boilerplate repeating across >=3 URLs does not inflate score."""
        arts = [
            PageArtifact(
                requested_url=f"https://example.com/page{i}",
                final_url=f"https://example.com/page{i}",
                http_status=200,
                content_hash=f"hb{i}",
                clean_body_text="We manufacture the Common Footer Tool.",
            )
            for i in range(4)
        ]
        offerings = OfferingExtractor.extract_from_artifacts(arts)
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Common Footer Tool"
        # Since evidence text is identical on >=3 pages, it is flagged as boilerplate
        # and does NOT receive the +0.05 cross-URL corroboration boost.
        assert off.confidence == 0.85

    def test_ownership_conflict_penalty(self):
        """Verify -0.15 conflict penalty when item is claimed as proprietary but also tagged as reseller."""
        # 1. Cross-page conflict: Base 0.85 + 0.05 (2 URLs) - 0.15 (penalty) = 0.75
        art1 = PageArtifact(
            requested_url="https://example.com/mfg",
            final_url="https://example.com/mfg",
            http_status=200,
            content_hash="hc1",
            clean_body_text="We manufacture the DualItem.",
        )
        art2 = PageArtifact(
            requested_url="https://example.com/dist",
            final_url="https://example.com/dist",
            http_status=200,
            content_hash="hc2",
            clean_body_text="We develop MainTool and distribute DualItem.",
        )
        offerings = OfferingExtractor.extract_from_artifacts([art1, art2])
        by_name = {o.name: o for o in offerings}
        assert "DualItem" in by_name
        dual = by_name["DualItem"]
        assert dual.ownership == OfferingOwnership.RESELLER_CATALOG
        assert dual.confidence == 0.75

        # 2. Single-page conflict: Base 0.85 + 0.00 (single URL) - 0.15 (penalty) = 0.70
        art_single = PageArtifact(
            requested_url="https://example.com/catalog",
            final_url="https://example.com/catalog",
            http_status=200,
            content_hash="hc3",
            clean_body_text="We manufacture the HybridUnit and distribute HybridUnit.",
        )
        offerings_single = OfferingExtractor.extract_from_artifact(art_single)
        by_name_single = {o.name: o for o in offerings_single}
        assert "HybridUnit" in by_name_single
        assert by_name_single["HybridUnit"].confidence == 0.70


# ============================================================================
# 2. ANCHOR C TESTS: LEGAL ENTITY NAME NORMALIZATION & IDENTITY
# ============================================================================

class TestAnchorCNormalization:

    @pytest.mark.parametrize(
        "raw_name,expected_stem",
        [
            ("Apex LLC", "apex"),
            ("Apex L.L.C.", "apex"),
            ("Apex SARL", "apex"),
            ("Apex S.A.R.L.", "apex"),
            ("Zagreb Inženjering D.O.O.", "zagreb inženjering"),
            ("Polskie Maszyny Sp. z o.o.", "polskie maszyny"),
            ("SAP SE", "sap"),
            ("SAP AG", "sap"),
            ("ООО Яндекс", "яндекс"),
            ("Яндекс", "яндекс"),
            ("Bharat Heavy Tech Pvt. Ltd.", "bharat heavy tech"),
            ("Siemens Aktiengesellschaft", "siemens"),
            ("Bayerische Motoren Werke AG", "bayerische motoren werke"),
            ("Incorporated Technologies Inc.", "incorporated technologies"),
            ("Company Store Co.", "company store"),
            ("Apex Limited Partners", "apex limited partners"),
            ("Limited", "limited"),
            ("Company", "company"),
        ],
    )
    def test_legal_name_normalization_dictionary(self, raw_name, expected_stem):
        """Verify legal name normalization across international jurisdictions."""
        assert normalize_legal_name(raw_name) == expected_stem

    def test_unicode_case_folding_and_diacritics(self):
        """Verify NFKC and case folding preserve Cyrillic, German umlauts, and non-Latin scripts."""
        assert normalize_legal_name("Münchner Rückversicherungs-Gesellschaft AG") == "münchner rückversicherungs gesellschaft"
        assert normalize_legal_name("ЗАО Квант") == "квант"

    def test_identity_reconciliation_exact_match(self):
        """Verify exact match reconciliation between master and website names."""
        web_val = ExtractedValue(
            value="Apex Robotics Technologies, Inc.",
            evidence=EvidenceTuple(
                source_url="https://example.com",
                supporting_text="Apex Robotics Technologies, Inc.",
                extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                heuristic_score=0.95,
                is_directly_observed=True,
            ),
        )
        ident = reconcile_company_identity(
            master_exhibitor_name="Apex Robotics Technologies GmbH",
            website_declared_name=web_val,
        )
        assert ident.master_exhibitor_name == "Apex Robotics Technologies GmbH"
        assert ident.reconciliation_state == IdentityReconciliationState.MATCH
        assert ident.confidence == 0.95
        assert ident.unreconciled_display_name is None

    def test_identity_reconciliation_disagreement_preserves_master(self):
        """Verify divergent declared name does not overwrite master exhibitor name."""
        web_val = ExtractedValue(
            value="Completely Different Rebranded Firm Ltd",
            evidence=EvidenceTuple(
                source_url="https://example.com",
                supporting_text="Completely Different Rebranded Firm Ltd",
                extraction_method=ExtractionMethod.DOM_HEADING,
                heuristic_score=0.85,
                is_directly_observed=True,
            ),
        )
        ident = reconcile_company_identity(
            master_exhibitor_name="Original Exhibitor AG",
            website_declared_name=web_val,
        )
        # Master exhibitor name must NEVER be overwritten
        assert ident.master_exhibitor_name == "Original Exhibitor AG"
        assert ident.reconciliation_state == IdentityReconciliationState.DISAGREEMENT
        assert ident.unreconciled_display_name == "Completely Different Rebranded Firm Ltd"
        assert ident.confidence == 0.40
        assert any("IDENTITY_STEM_MISMATCH" in d for d in ident.diagnostics)

    def test_identity_reconciliation_standalone_default(self):
        """Verify standalone state when no website identity evidence is present."""
        ident = reconcile_company_identity(master_exhibitor_name="Solo Corp")
        assert ident.master_exhibitor_name == "Solo Corp"
        assert ident.reconciliation_state == IdentityReconciliationState.STANDALONE
        assert ident.confidence == 1.0


# ============================================================================
# 3. MILESTONE 4.4.2 TARGETED HARDENING TESTS (M-01, M-02, L-01, L-02)
# ============================================================================

class TestMilestone442TargetedHardening:

    # ------------------------------------------------------------------------
    # M-01: Schema.org Product Ownership Attribution
    # ------------------------------------------------------------------------

    def test_schema_org_proprietary_matching_brand(self):
        """Verify product with matching brand attribution is PROPRIETARY with 0.85 score."""
        artifact = PageArtifact(
            requested_url="https://example.com/products/1",
            final_url="https://example.com/products/1",
            http_status=200,
            content_hash="m01_1",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Acme LaserCutter 9000",
                    "brand": {"@type": "Brand", "name": "Acme Technologies GmbH"},
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Technologies Inc.")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Acme LaserCutter 9000"
        assert off.ownership == OfferingOwnership.PROPRIETARY
        assert off.confidence == 0.85

    def test_schema_org_third_party_brand_reseller(self):
        """Verify product with third-party brand on reseller website is RESELLER_CATALOG with 0.50 score."""
        artifact = PageArtifact(
            requested_url="https://reseller.com/products/siemens",
            final_url="https://reseller.com/products/siemens",
            http_status=200,
            content_hash="m01_2",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Simatic S7-1200 Controller",
                    "brand": {"@type": "Brand", "name": "Siemens AG"},
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Premier Automation Supply LLC")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Simatic S7-1200 Controller"
        assert off.ownership == OfferingOwnership.RESELLER_CATALOG
        assert off.confidence == 0.50

    def test_schema_org_missing_brand_and_mfg_fails_closed(self):
        """Verify product with missing brand and manufacturer fails closed to AMBIGUOUS_OWNERSHIP."""
        artifact = PageArtifact(
            requested_url="https://example.com/product/anonymous",
            final_url="https://example.com/product/anonymous",
            http_status=200,
            content_hash="m01_3",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Generic Pneumatic Valve",
                    "sku": "GPV-100",
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Generic Pneumatic Valve"
        assert off.ownership == OfferingOwnership.AMBIGUOUS_OWNERSHIP
        assert off.confidence == 0.40

    def test_schema_org_conflicting_brand_and_mfg(self):
        """Verify conflicting brand and manufacturer is classified as RESELLER_CATALOG."""
        artifact = PageArtifact(
            requested_url="https://example.com/product/oem",
            final_url="https://example.com/product/oem",
            http_status=200,
            content_hash="m01_4",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Cobot Arm 50",
                    "brand": "Acme Robotics",
                    "manufacturer": "External Contract MFG Corp",
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Robotics Ltd.")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Cobot Arm 50"
        assert off.ownership == OfferingOwnership.RESELLER_CATALOG
        assert off.confidence == 0.50

    def test_schema_org_graph_with_parent_org_match(self):
        """Verify product without brand in @graph inherits PROPRIETARY if parent Organization matches."""
        artifact = PageArtifact(
            requested_url="https://example.com/graph-product",
            final_url="https://example.com/graph-product",
            http_status=200,
            content_hash="m01_5",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@graph": [
                        {
                            "@type": "Organization",
                            "name": "Starlight Photonics GmbH",
                        },
                        {
                            "@type": "Product",
                            "name": "Starlight Diode 808nm",
                        },
                    ],
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Starlight Photonics")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Starlight Diode 808nm"
        assert off.ownership == OfferingOwnership.PROPRIETARY
        assert off.confidence == 0.80

    # ------------------------------------------------------------------------
    # Passive Ownership Safeguards
    # ------------------------------------------------------------------------

    def test_passive_first_person_proprietary(self):
        """Verify first-person passive attribution confers PROPRIETARY ownership."""
        artifact = PageArtifact(
            requested_url="https://example.com/page1",
            final_url="https://example.com/page1",
            http_status=200,
            content_hash="pass_1",
            clean_body_text="The Titan Engine is manufactured by our team in Detroit.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Titan Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Titan Engine"
        assert off.ownership == OfferingOwnership.PROPRIETARY
        assert off.confidence >= 0.85

    def test_passive_named_mfg_matching_master(self):
        """Verify non-generic named manufacturer matching master stem confers PROPRIETARY ownership."""
        artifact = PageArtifact(
            requested_url="https://example.com/page2",
            final_url="https://example.com/page2",
            http_status=200,
            content_hash="pass_2",
            clean_body_text="The Titan Engine is manufactured by Titan Dynamics Inc.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Titan Dynamics Ltd.")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Titan Engine"
        assert off.ownership == OfferingOwnership.PROPRIETARY
        assert off.confidence >= 0.85

    def test_passive_generic_stem_fails_closed(self):
        """Verify generic company stem in passive agent fails closed to AMBIGUOUS_OWNERSHIP."""
        artifact = PageArtifact(
            requested_url="https://example.com/page3",
            final_url="https://example.com/page3",
            http_status=200,
            content_hash="pass_3",
            clean_body_text="The Alpha Sensor is engineered by Technologies Group.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Technologies Group LLC")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Alpha Sensor"
        assert off.ownership == OfferingOwnership.AMBIGUOUS_OWNERSHIP
        assert off.confidence == 0.40

    def test_passive_short_stem_fails_closed(self):
        """Verify short company stem (<= 3 chars) in passive agent fails closed to AMBIGUOUS_OWNERSHIP."""
        artifact = PageArtifact(
            requested_url="https://example.com/page4",
            final_url="https://example.com/page4",
            http_status=200,
            content_hash="pass_4",
            clean_body_text="The Alpha Sensor is engineered by Sys.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Sys AG")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Alpha Sensor"
        assert off.ownership == OfferingOwnership.AMBIGUOUS_OWNERSHIP
        assert off.confidence == 0.40

    def test_passive_third_party_mfg(self):
        """Verify passive agent naming a distinct third-party firm is THIRD_PARTY with 0.50 score."""
        artifact = PageArtifact(
            requested_url="https://example.com/page5",
            final_url="https://example.com/page5",
            http_status=200,
            content_hash="pass_5",
            clean_body_text="The Control Module is developed by Siemens AG.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Apex Robotics Inc.")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Control Module"
        assert off.ownership == OfferingOwnership.THIRD_PARTY
        assert off.confidence == 0.45

    # ------------------------------------------------------------------------
    # M-02: Context-Aware Offering Classification
    # ------------------------------------------------------------------------

    def test_classification_saas_with_pricing_is_product(self):
        """Verify SaaS platform with pricing / subscription cues classifies as PRODUCT."""
        artifact = PageArtifact(
            requested_url="https://example.com/pricing",
            final_url="https://example.com/pricing",
            http_status=200,
            content_hash="m02_1",
            clean_body_text="We develop the CloudFlow Platform. Pricing is $49 per month subscription with free trial.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="CloudFlow Inc.")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "CloudFlow Platform"
        assert off.offering_type == OfferingType.PRODUCT
        assert isinstance(off, ExtractedProduct)

    def test_classification_vertical_use_case_is_solution(self):
        """Verify vertical use-case phrase classifies as SOLUTION."""
        artifact = PageArtifact(
            requested_url="https://example.com/solutions",
            final_url="https://example.com/solutions",
            http_status=200,
            content_hash="m02_2",
            clean_body_text="Our offerings include Telemetry Solution for Hospitals and Smart Grid Automation.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="HealthTech")
        assert len(offerings) == 2
        names = {o.name for o in offerings}
        assert "Telemetry Solution for Hospitals" in names
        telemetry_off = next(o for o in offerings if o.name == "Telemetry Solution for Hospitals")
        assert telemetry_off.offering_type == OfferingType.SOLUTION
        assert isinstance(telemetry_off, ExtractedSolution)

    def test_classification_consulting_is_service(self):
        """Verify advisory and consulting offerings classify as SERVICE."""
        artifact = PageArtifact(
            requested_url="https://example.com/services",
            final_url="https://example.com/services",
            http_status=200,
            content_hash="m02_3",
            clean_body_text="Our services include Cloud Architecture Consulting Services and Migration Advisory.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Advisory Group")
        assert len(offerings) == 2
        for off in offerings:
            assert off.offering_type == OfferingType.SERVICE
            assert isinstance(off, ExtractedService)

    def test_classification_mixed_bundle_splits_product_and_service(self):
        """Verify mixed bundle splits cleanly into ExtractedProduct and ExtractedService."""
        artifact = PageArtifact(
            requested_url="https://example.com/enterprise",
            final_url="https://example.com/enterprise",
            http_status=200,
            content_hash="m02_4",
            clean_body_text="We engineer the Apex CRM Platform with Enterprise Implementation Services.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Apex Corp")
        assert len(offerings) == 2
        names = {o.name for o in offerings}
        assert "Apex CRM Platform" in names
        assert "Enterprise Implementation Services" in names

        prod_off = next(o for o in offerings if o.name == "Apex CRM Platform")
        assert prod_off.offering_type == OfferingType.PRODUCT
        assert isinstance(prod_off, ExtractedProduct)

        srv_off = next(o for o in offerings if o.name == "Enterprise Implementation Services")
        assert srv_off.offering_type == OfferingType.SERVICE
        assert isinstance(srv_off, ExtractedService)

    def test_classification_ambiguous_platform_is_unclassified(self):
        """Verify standalone platform description without SaaS pricing or solution cues is UNCLASSIFIED."""
        artifact = PageArtifact(
            requested_url="https://example.com/tech",
            final_url="https://example.com/tech",
            http_status=200,
            content_hash="m02_5",
            clean_body_text="Our products include the Core Platform.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Core Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Core Platform"
        assert off.offering_type == OfferingType.UNCLASSIFIED
        assert isinstance(off, ExtractedUnclassifiedOffering)

    # ------------------------------------------------------------------------
    # L-01: Quoted Coordinated Lists & Internal Commas
    # ------------------------------------------------------------------------

    def test_unquoted_two_item_spec_with_commas(self):
        """Verify unquoted 2-item spec coordination preserves internal specification commas."""
        artifact = PageArtifact(
            requested_url="https://example.com/hardware",
            final_url="https://example.com/hardware",
            http_status=200,
            content_hash="l01_1",
            clean_body_text="Our products include Acme Pro, 100W Edition and Acme Pro, 200W Edition.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Inc")
        assert len(offerings) == 2
        names = [o.name for o in offerings]
        assert "Acme Pro, 100W Edition" in names
        assert "Acme Pro, 200W Edition" in names

    def test_quoted_coordinated_list_internal_commas(self):
        """Verify quoted list preserves internal commas and parses 3 items."""
        artifact = PageArtifact(
            requested_url="https://example.com/spec-products",
            final_url="https://example.com/spec-products",
            http_status=200,
            content_hash="l01_2",
            clean_body_text='Our products include "Titan-500, High Power", "Titan-600, Low Power", and Model X.',
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Titan Inc")
        assert len(offerings) == 3
        names = [o.name for o in offerings]
        assert "Titan-500, High Power" in names
        assert "Titan-600, Low Power" in names
        assert "Model X" in names

    # ------------------------------------------------------------------------
    # L-02: Negative Ownership & Exclusion Tests
    # ------------------------------------------------------------------------

    def test_negative_competitor_comparison_excluded(self):
        """Verify competitor mention is excluded while proprietary product in same sentence is extractable."""
        artifact = PageArtifact(
            requested_url="https://example.com/compare",
            final_url="https://example.com/compare",
            http_status=200,
            content_hash="l02_1",
            clean_body_text="Unlike Siemens, we manufacture the Titan-500 in Munich.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Titan Robotics")
        # Competitor 'Siemens' must NOT be extracted; proprietary Titan-500 MUST be extracted
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Titan-500"
        assert off.ownership == OfferingOwnership.PROPRIETARY

    def test_negative_customer_case_study_excluded(self):
        """Verify client or customer case study manufacturing statements are excluded."""
        artifact = PageArtifact(
            requested_url="https://example.com/case-studies",
            final_url="https://example.com/case-studies",
            http_status=200,
            content_hash="l02_2",
            clean_body_text="Our client Acme Corp manufactures industrial widgets and automotive parts.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Agency XYZ")
        assert len(offerings) == 0

    def test_negative_partner_integration_excluded(self):
        """Verify integration partner statements are excluded from company offerings."""
        artifact = PageArtifact(
            requested_url="https://example.com/integrations",
            final_url="https://example.com/integrations",
            http_status=200,
            content_hash="l02_3",
            clean_body_text="Our platform integrates with Salesforce, Slack, and Jira.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Connect Corp")
        assert len(offerings) == 0


# ============================================================================
# 4. FINAL TARGETED CORRECTIONS TESTS (A-01, A-02, A-03)
# ============================================================================

class TestMilestone442FinalTargetedCorrections:

    # ------------------------------------------------------------------------
    # A-01: Fix Page-Level SaaS Context Bleed
    # ------------------------------------------------------------------------

    def test_a01_page_with_priced_saas_and_separate_ambiguous_platform(self):
        """1. A page containing a priced SaaS product and a separate ambiguous platform."""
        body = (
            "We develop the CloudFlow Platform. Pricing is $49 per month subscription with free trial.\n\n"
            + (" " * 300)
            + "Our offerings include the Core Platform."
        )
        artifact = PageArtifact(
            requested_url="https://example.com/products",
            final_url="https://example.com/products",
            http_status=200,
            content_hash="a01_1",
            clean_body_text=body,
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        names = {o.name: o for o in offerings}
        assert "CloudFlow Platform" in names
        assert "Core Platform" in names

        # CloudFlow Platform has localized pricing evidence -> PRODUCT
        assert names["CloudFlow Platform"].offering_type == OfferingType.PRODUCT
        assert isinstance(names["CloudFlow Platform"], ExtractedProduct)

        # Core Platform is far from pricing and has no local pricing cues -> UNCLASSIFIED
        assert names["Core Platform"].offering_type == OfferingType.UNCLASSIFIED
        assert isinstance(names["Core Platform"], ExtractedUnclassifiedOffering)

    def test_a01_page_with_priced_saas_and_independent_service(self):
        """2. A page containing a priced SaaS product and an independently evidenced service."""
        body = (
            "We develop the CloudFlow Platform. Pricing is $49 per month subscription.\n\n"
            "Our services include Cloud Migration Consulting Services and Architecture Advisory."
        )
        artifact = PageArtifact(
            requested_url="https://example.com/catalog",
            final_url="https://example.com/catalog",
            http_status=200,
            content_hash="a01_2",
            clean_body_text=body,
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        names = {o.name: o for o in offerings}
        assert names["CloudFlow Platform"].offering_type == OfferingType.PRODUCT
        assert names["Cloud Migration Consulting Services"].offering_type == OfferingType.SERVICE
        assert isinstance(names["Cloud Migration Consulting Services"], ExtractedService)

    def test_a01_page_with_multiple_products_separate_pricing(self):
        """3. A page containing multiple products with separate pricing evidence."""
        body = (
            "We develop the CloudFlow App. Subscription is $29 per month billed annually.\n\n"
            "We engineer the Enterprise Portal. Pricing starts at $99 per user per month."
        )
        artifact = PageArtifact(
            requested_url="https://example.com/saas-all",
            final_url="https://example.com/saas-all",
            http_status=200,
            content_hash="a01_3",
            clean_body_text=body,
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        names = {o.name: o for o in offerings}
        assert names["CloudFlow App"].offering_type == OfferingType.PRODUCT
        assert names["Enterprise Portal"].offering_type == OfferingType.PRODUCT

    def test_a01_ambiguous_platform_unrelated_pricing_elsewhere(self):
        """4. An ambiguous platform with unrelated pricing elsewhere on the page."""
        body = (
            "Check out our pricing page for details.\n\n"
            + ("Some other unrelated company news and press releases.\n" * 10)
            + "Our products include the DataBridge Platform."
        )
        artifact = PageArtifact(
            requested_url="https://example.com/platform-unrelated",
            final_url="https://example.com/platform-unrelated",
            http_status=200,
            content_hash="a01_4",
            clean_body_text=body,
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "DataBridge Platform"
        # Must remain UNCLASSIFIED because pricing is unrelated and distant
        assert off.offering_type == OfferingType.UNCLASSIFIED
        assert isinstance(off, ExtractedUnclassifiedOffering)

    def test_a01_saas_product_pricing_near_description(self):
        """5. A clearly evidenced SaaS product whose pricing appears near its description."""
        body = "We develop the ApexCRM Software. Pricing is $15 per month per user."
        artifact = PageArtifact(
            requested_url="https://example.com/apexcrm",
            final_url="https://example.com/apexcrm",
            http_status=200,
            content_hash="a01_5",
            clean_body_text=body,
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Apex Corp")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "ApexCRM Software"
        assert off.offering_type == OfferingType.PRODUCT
        assert isinstance(off, ExtractedProduct)

    # ------------------------------------------------------------------------
    # A-02: Reduce Negative-Filter Over-Suppression
    # ------------------------------------------------------------------------

    def test_a02_introductory_competitor_comparison_extracts_proprietary(self):
        """1. 'Unlike Siemens, we manufacture the Titan-500 in Munich.' Proprietary remains extractable."""
        artifact = PageArtifact(
            requested_url="https://example.com/mfg1",
            final_url="https://example.com/mfg1",
            http_status=200,
            content_hash="a02_1",
            clean_body_text="Unlike Siemens, we manufacture the Titan-500 in Munich.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Titan Inc")
        assert len(offerings) == 1
        assert offerings[0].name == "Titan-500"
        assert offerings[0].ownership == OfferingOwnership.PROPRIETARY

    def test_a02_customer_case_study_not_proprietary(self):
        """2. 'Our client Acme manufactures industrial pumps.' Must not become proprietary."""
        artifact = PageArtifact(
            requested_url="https://example.com/cases",
            final_url="https://example.com/cases",
            http_status=200,
            content_hash="a02_2",
            clean_body_text="Our client Acme manufactures industrial pumps.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Agency Corp")
        assert len(offerings) == 0

    def test_a02_pure_integration_statement_not_proprietary(self):
        """3. 'Our platform integrates with Salesforce.' Must not become proprietary."""
        artifact = PageArtifact(
            requested_url="https://example.com/integrations",
            final_url="https://example.com/integrations",
            http_status=200,
            content_hash="a02_3",
            clean_body_text="Our platform integrates with Salesforce.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 0

    def test_a02_third_party_mention_and_separate_proprietary_product(self):
        """4. Sentence containing both third-party mention and separately identifiable proprietary product."""
        artifact = PageArtifact(
            requested_url="https://example.com/mfg2",
            final_url="https://example.com/mfg2",
            http_status=200,
            content_hash="a02_4",
            clean_body_text="We manufacture the Titan-500 which integrates with Salesforce.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Titan Corp")
        assert len(offerings) == 1
        assert offerings[0].name == "Titan-500"
        assert offerings[0].ownership == OfferingOwnership.PROPRIETARY

    def test_a02_ambiguous_comparison_fails_closed(self):
        """5. Ambiguous comparison statements must still fail closed."""
        artifact = PageArtifact(
            requested_url="https://example.com/mfg3",
            final_url="https://example.com/mfg3",
            http_status=200,
            content_hash="a02_5",
            clean_body_text="We offer better performance versus Siemens systems.",
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Corp")
        assert len(offerings) == 0

    # ------------------------------------------------------------------------
    # A-03: Harden Schema.org Generic Brand Matching
    # ------------------------------------------------------------------------

    def test_a03_generic_master_name_and_matching_generic_brand_fails_closed(self):
        """1. Generic master name and matching generic brand must fail closed to AMBIGUOUS_OWNERSHIP."""
        artifact = PageArtifact(
            requested_url="https://example.com/p1",
            final_url="https://example.com/p1",
            http_status=200,
            content_hash="a03_1",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Industrial Router 5000",
                    "brand": {"@type": "Brand", "name": "Technologies Group"},
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Technologies Group LLC")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Industrial Router 5000"
        assert off.ownership == OfferingOwnership.AMBIGUOUS_OWNERSHIP
        assert off.confidence == 0.40

    def test_a03_short_master_name_and_matching_short_brand_fails_closed(self):
        """2. Short master name (<= 3 chars) and matching short brand fails closed to AMBIGUOUS_OWNERSHIP."""
        artifact = PageArtifact(
            requested_url="https://example.com/p2",
            final_url="https://example.com/p2",
            http_status=200,
            content_hash="a03_2",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Smart Switch 100",
                    "brand": "Sys",
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Sys AG")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Smart Switch 100"
        assert off.ownership == OfferingOwnership.AMBIGUOUS_OWNERSHIP
        assert off.confidence == 0.40

    def test_a03_generic_manufacturer_name_fails_closed(self):
        """3. Generic manufacturer name fails closed to AMBIGUOUS_OWNERSHIP."""
        artifact = PageArtifact(
            requested_url="https://example.com/p3",
            final_url="https://example.com/p3",
            http_status=200,
            content_hash="a03_3",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Server Rack 42U",
                    "manufacturer": "Holdings",
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Holdings Inc")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Server Rack 42U"
        assert off.ownership == OfferingOwnership.AMBIGUOUS_OWNERSHIP
        assert off.confidence == 0.40

    def test_a03_valid_non_generic_corporate_attribution(self):
        """4. Valid non-generic corporate attribution grants PROPRIETARY with 0.85 score."""
        artifact = PageArtifact(
            requested_url="https://example.com/p4",
            final_url="https://example.com/p4",
            http_status=200,
            content_hash="a03_4",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Laser Welder 3000",
                    "brand": {"@type": "Brand", "name": "Starlight Photonics GmbH"},
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Starlight Photonics AG")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Laser Welder 3000"
        assert off.ownership == OfferingOwnership.PROPRIETARY
        assert off.confidence == 0.85

    def test_a03_conflicting_brand_and_manufacturer(self):
        """5. Conflicting brand and manufacturer classifies as RESELLER_CATALOG with 0.50 score."""
        artifact = PageArtifact(
            requested_url="https://example.com/p5",
            final_url="https://example.com/p5",
            http_status=200,
            content_hash="a03_5",
            json_ld_blocks=[
                {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Cobot Arm 50",
                    "brand": "Acme Robotics",
                    "manufacturer": "Foxconn Contract OEM",
                }
            ],
        )
        offerings = OfferingExtractor.extract_from_artifact(artifact, master_exhibitor_name="Acme Robotics Ltd.")
        assert len(offerings) == 1
        off = offerings[0]
        assert off.name == "Cobot Arm 50"
        assert off.ownership == OfferingOwnership.RESELLER_CATALOG
        assert off.confidence == 0.50


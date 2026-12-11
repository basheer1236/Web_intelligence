"""
tests/test_milestone4_4_models.py
Unit test suite for Phase 4 Milestone 4.4.1: Business Profile & Offering Models.
Tests cover:
1. Valid and invalid model construction
2. Product / Service / Solution distinctions
3. Ownership classifications (Proprietary, Third-Party, Reseller, Ambiguous)
4. Company identity preservation and disagreement handling
5. Operational industry vs. customer-market separation
6. Diversified business profiles
7. Unknown and ambiguous classifications
8. Evidence provenance and confidence validation
9. Pydantic serialization and deserialization roundtrips
"""

from datetime import datetime, timezone
import pytest
from pydantic import ValidationError

from app.intelligence.models import (
    BaseExtractedOffering,
    BusinessOrientation,
    CompanyIdentity,
    EvidenceTuple,
    ExtractedBusinessProfileResult,
    ExtractedCompanyProfile,
    ExtractedIndustry,
    ExtractedProduct,
    ExtractedService,
    ExtractedSolution,
    ExtractedTargetMarket,
    ExtractedValue,
    ExtractionMethod,
    IdentityReconciliationState,
    IndustryClassificationType,
    OfferingOwnership,
    OfferingType,
)


@pytest.fixture
def sample_evidence():
    """Provides a valid EvidenceTuple fixture."""
    return EvidenceTuple(
        source_url="https://example.com/products/laser-cutter",
        supporting_text="We manufacture the Titan-5000 precision laser cutter in Munich.",
        extraction_method=ExtractionMethod.DOM_MARKER,
        heuristic_score=0.95,
        is_directly_observed=True,
    )


# ============================================================================
# 1. OFFERING MODELS TESTS (PRODUCT, SERVICE, SOLUTION, OWNERSHIP)
# ============================================================================

class TestOfferingModels:

    def test_product_valid_instantiation(self, sample_evidence):
        prod = ExtractedProduct(
            name="Titan-5000",
            sku="SKU-T5000-X",
            model_number="MOD-5000",
            ownership=OfferingOwnership.PROPRIETARY,
            description="Precision industrial fiber laser cutting system",
            category="Industrial Machinery",
            confidence=0.95,
            evidence=[sample_evidence],
            source_pages=["https://example.com/products/titan-5000"],
        )
        assert prod.name == "Titan-5000"
        assert prod.offering_type == OfferingType.PRODUCT
        assert prod.ownership == OfferingOwnership.PROPRIETARY
        assert prod.sku == "SKU-T5000-X"
        assert prod.model_number == "MOD-5000"
        assert prod.confidence == 0.95
        assert len(prod.evidence) == 1
        assert prod.evidence[0].source_url == "https://example.com/products/laser-cutter"

    def test_service_valid_instantiation(self, sample_evidence):
        srv = ExtractedService(
            name="Predictive Maintenance 24/7",
            service_tier="Enterprise SLA",
            ownership=OfferingOwnership.PROPRIETARY,
            description="Continuous IoT telemetry monitoring and preventive maintenance",
            category="Industrial Services",
            confidence=0.85,
            evidence=[sample_evidence],
        )
        assert srv.name == "Predictive Maintenance 24/7"
        assert srv.offering_type == OfferingType.SERVICE
        assert srv.service_tier == "Enterprise SLA"
        assert srv.ownership == OfferingOwnership.PROPRIETARY
        assert srv.confidence == 0.85

    def test_solution_valid_instantiation(self, sample_evidence):
        sol = ExtractedSolution(
            name="SmartFactory Telemetry Suite",
            target_industry="Automotive & Aerospace",
            ownership=OfferingOwnership.PROPRIETARY,
            description="End-to-end telemetry and digital twin integration for assembly lines",
            category="Enterprise Solutions",
            confidence=0.90,
            evidence=[sample_evidence],
        )
        assert sol.name == "SmartFactory Telemetry Suite"
        assert sol.offering_type == OfferingType.SOLUTION
        assert sol.target_industry == "Automotive & Aerospace"
        assert sol.confidence == 0.90

    def test_offering_ownership_variants(self):
        # 1. Proprietary
        o1 = ExtractedProduct(name="Acme Sensor", ownership=OfferingOwnership.PROPRIETARY, confidence=0.95)
        assert o1.ownership == OfferingOwnership.PROPRIETARY

        # 2. Third Party Mention
        o2 = ExtractedProduct(name="Siemens Controller", ownership=OfferingOwnership.THIRD_PARTY, confidence=0.60)
        assert o2.ownership == OfferingOwnership.THIRD_PARTY

        # 3. Reseller Catalog
        o3 = ExtractedProduct(name="Bosch Laser Tool", ownership=OfferingOwnership.RESELLER_CATALOG, confidence=0.50)
        assert o3.ownership == OfferingOwnership.RESELLER_CATALOG

        # 4. Ambiguous (Default)
        o4 = ExtractedProduct(name="Standard Widget", confidence=0.40)
        assert o4.ownership == OfferingOwnership.AMBIGUOUS_OWNERSHIP

    def test_offering_name_length_validation(self):
        # Name too short (< 2 chars)
        with pytest.raises(ValidationError):
            ExtractedProduct(name="X", confidence=0.8)

        # Name too long (> 150 chars)
        with pytest.raises(ValidationError):
            ExtractedProduct(name="A" * 151, confidence=0.8)

    def test_offering_confidence_bounds_validation(self):
        # Confidence < 0.0
        with pytest.raises(ValidationError):
            ExtractedProduct(name="Valid Name", confidence=-0.1)

        # Confidence > 1.0
        with pytest.raises(ValidationError):
            ExtractedProduct(name="Valid Name", confidence=1.05)

    def test_extracted_product_discriminator_rejection(self):
        """ExtractedProduct must reject SERVICE and SOLUTION discriminators."""
        with pytest.raises(ValidationError):
            ExtractedProduct(name="Product A", offering_type=OfferingType.SERVICE, confidence=0.8)
        with pytest.raises(ValidationError):
            ExtractedProduct(name="Product A", offering_type=OfferingType.SOLUTION, confidence=0.8)

    def test_extracted_service_discriminator_rejection(self):
        """ExtractedService must reject PRODUCT and SOLUTION discriminators."""
        with pytest.raises(ValidationError):
            ExtractedService(name="Service A", offering_type=OfferingType.PRODUCT, confidence=0.8)
        with pytest.raises(ValidationError):
            ExtractedService(name="Service A", offering_type=OfferingType.SOLUTION, confidence=0.8)

    def test_extracted_solution_discriminator_rejection(self):
        """ExtractedSolution must reject PRODUCT and SERVICE discriminators."""
        with pytest.raises(ValidationError):
            ExtractedSolution(name="Solution A", offering_type=OfferingType.PRODUCT, confidence=0.8)
        with pytest.raises(ValidationError):
            ExtractedSolution(name="Solution A", offering_type=OfferingType.SERVICE, confidence=0.8)

    def test_offering_concrete_subclass_serialization_roundtrip(self):
        """Verify each offering subclass serializes and rehydrates preserving literal offering_type."""
        p = ExtractedProduct(name="Product P", sku="SKU-1", confidence=0.9)
        s = ExtractedService(name="Service S", service_tier="Enterprise", confidence=0.85)
        sol = ExtractedSolution(name="Solution Sol", target_industry="Automotive", confidence=0.8)

        p_rehydrated = ExtractedProduct.model_validate_json(p.model_dump_json())
        assert p_rehydrated.offering_type == OfferingType.PRODUCT
        assert p_rehydrated.sku == "SKU-1"

        s_rehydrated = ExtractedService.model_validate_json(s.model_dump_json())
        assert s_rehydrated.offering_type == OfferingType.SERVICE
        assert s_rehydrated.service_tier == "Enterprise"

        sol_rehydrated = ExtractedSolution.model_validate_json(sol.model_dump_json())
        assert sol_rehydrated.offering_type == OfferingType.SOLUTION
        assert sol_rehydrated.target_industry == "Automotive"


# ============================================================================
# 2. COMPANY IDENTITY PRESERVATION TESTS
# ============================================================================

class TestCompanyIdentityModels:

    def test_company_identity_match(self, sample_evidence):
        ident = CompanyIdentity(
            master_exhibitor_name="Apex Robotics Technologies GmbH",
            website_declared_name=ExtractedValue(
                value="Apex Robotics",
                evidence=sample_evidence
            ),
            legal_name=ExtractedValue(
                value="Apex Robotics Technologies GmbH",
                evidence=sample_evidence
            ),
            trading_names=[
                ExtractedValue(value="ApexBot", evidence=sample_evidence)
            ],
            reconciliation_state=IdentityReconciliationState.MATCH,
            confidence=0.98,
        )
        assert ident.master_exhibitor_name == "Apex Robotics Technologies GmbH"
        assert ident.reconciliation_state == IdentityReconciliationState.MATCH
        assert ident.website_declared_name.value == "Apex Robotics"
        assert ident.legal_name.value == "Apex Robotics Technologies GmbH"
        assert len(ident.trading_names) == 1

    def test_company_identity_disagreement_preserves_master(self, sample_evidence):
        """In disagreement, master exhibitor name is preserved while divergent name is recorded."""
        ident = CompanyIdentity(
            master_exhibitor_name="Original Exhibitor AG",
            reconciliation_state=IdentityReconciliationState.DISAGREEMENT,
            unreconciled_display_name="Completely Different Rebranded Corp",
            confidence=0.40,
            diagnostics=["IDENTITY_STEM_MISMATCH: Master 'Original' != Declared 'Different'"],
        )
        # Master exhibitor name is never overwritten
        assert ident.master_exhibitor_name == "Original Exhibitor AG"
        assert ident.reconciliation_state == IdentityReconciliationState.DISAGREEMENT
        assert ident.unreconciled_display_name == "Completely Different Rebranded Corp"
        assert len(ident.diagnostics) == 1

    def test_company_identity_disagreement_requires_unreconciled_display_name(self):
        """DISAGREEMENT state must fail closed if unreconciled_display_name is missing."""
        with pytest.raises(ValidationError, match="unreconciled_display_name must be provided"):
            CompanyIdentity(
                master_exhibitor_name="Original Exhibitor AG",
                reconciliation_state=IdentityReconciliationState.DISAGREEMENT,
                unreconciled_display_name=None,
            )

    def test_company_identity_standalone_default(self):
        ident = CompanyIdentity(master_exhibitor_name="Solo Exhibitor Ltd")
        assert ident.reconciliation_state == IdentityReconciliationState.STANDALONE
        assert ident.confidence == 1.0
        assert ident.unreconciled_display_name is None

    def test_master_exhibitor_name_immutability(self):
        """Reassigning master_exhibitor_name must raise a validation error due to field freezing."""
        ident = CompanyIdentity(master_exhibitor_name="Original Immutable Exhibitor")
        with pytest.raises(ValidationError, match="Field is frozen"):
            ident.master_exhibitor_name = "New Mutated Name"

    def test_company_identity_other_fields_mutability(self):
        """Non-frozen fields in CompanyIdentity remain mutable as intended."""
        ident = CompanyIdentity(master_exhibitor_name="Stable Corp")
        ident.reconciliation_state = IdentityReconciliationState.DISAGREEMENT
        ident.unreconciled_display_name = "Disagreement Name"
        ident.confidence = 0.5
        ident.diagnostics.append("NEW_DIAGNOSTIC")

        assert ident.master_exhibitor_name == "Stable Corp"
        assert ident.reconciliation_state == IdentityReconciliationState.DISAGREEMENT
        assert ident.unreconciled_display_name == "Disagreement Name"
        assert ident.confidence == 0.5
        assert "NEW_DIAGNOSTIC" in ident.diagnostics


# ============================================================================
# 3. INDUSTRY & TARGET MARKET MODELS TESTS
# ============================================================================

class TestIndustryAndTargetMarketModels:

    def test_extracted_primary_industry_valid(self, sample_evidence):
        ind = ExtractedIndustry(
            vertical_id="V01",
            vertical_name="Information Technology & Software",
            classification_type=IndustryClassificationType.PRIMARY,
            is_primary=True,
            confidence=0.85,
            evidence=[sample_evidence],
            diagnostics=["High-confidence Schema.org knowsAbout and corporate header clustering"],
        )
        assert ind.vertical_id == "V01"
        assert ind.is_primary is True
        assert ind.confidence >= 0.75

    def test_extracted_secondary_industry_valid(self, sample_evidence):
        ind = ExtractedIndustry(
            vertical_id="V04",
            vertical_name="Telecommunications & Networking",
            classification_type=IndustryClassificationType.SECONDARY,
            is_primary=False,
            confidence=0.72,
            evidence=[sample_evidence],
        )
        assert ind.vertical_id == "V04"
        assert ind.is_primary is False
        assert ind.confidence >= 0.70

    def test_industry_primary_confidence_gating_validation(self):
        """Primary industry requires confidence >= 0.75."""
        with pytest.raises(ValidationError, match="must meet or exceed 0.75 gating threshold"):
            ExtractedIndustry(
                vertical_id="V01",
                vertical_name="Information Technology & Software",
                classification_type=IndustryClassificationType.PRIMARY,
                is_primary=True,
                confidence=0.73,  # Below 0.75 threshold
            )

    def test_industry_secondary_confidence_gating_validation(self):
        """Secondary industry requires confidence >= 0.70."""
        with pytest.raises(ValidationError, match="must meet or exceed 0.70 threshold"):
            ExtractedIndustry(
                vertical_id="V04",
                vertical_name="Telecommunications & Networking",
                classification_type=IndustryClassificationType.SECONDARY,
                is_primary=False,
                confidence=0.68,  # Below 0.70 threshold
            )

    def test_industry_is_primary_mismatch_validation(self):
        """is_primary must match classification_type."""
        with pytest.raises(ValidationError, match="is_primary .* must match classification_type"):
            ExtractedIndustry(
                vertical_id="V01",
                vertical_name="IT",
                classification_type=IndustryClassificationType.PRIMARY,
                is_primary=False,  # Mismatch!
                confidence=0.85,
            )

    def test_target_market_operational_separation(self, sample_evidence):
        """Verify target markets separate customer industries from operational industries."""
        tm = ExtractedTargetMarket(
            customer_segments=[
                ExtractedValue(value="Enterprise Tier-1 Suppliers", evidence=sample_evidence),
                ExtractedValue(value="Small & Medium Machine Shops", evidence=sample_evidence),
            ],
            industries_served=[
                ExtractedValue(value="Automotive Manufacturing", evidence=sample_evidence),
                ExtractedValue(value="Aerospace Engineering", evidence=sample_evidence),
            ],
            geographic_markets=[
                ExtractedValue(value="European Union", evidence=sample_evidence),
                ExtractedValue(value="North America", evidence=sample_evidence),
            ],
            evidence=[sample_evidence],
        )
        assert len(tm.customer_segments) == 2
        assert len(tm.industries_served) == 2
        assert len(tm.geographic_markets) == 2
        assert tm.industries_served[0].value == "Automotive Manufacturing"


# ============================================================================
# 4. COMPANY PROFILE & BUSINESS ORIENTATION TESTS
# ============================================================================

class TestCompanyProfileModels:

    def test_company_profile_valid_single_industry(self, sample_evidence):
        identity = CompanyIdentity(master_exhibitor_name="Acme Software Corp")
        primary_ind = ExtractedIndustry(
            vertical_id="V01",
            vertical_name="Information Technology & Software",
            classification_type=IndustryClassificationType.PRIMARY,
            is_primary=True,
            confidence=0.88,
            evidence=[sample_evidence],
        )
        profile = ExtractedCompanyProfile(
            identity=identity,
            business_orientation=BusinessOrientation.B2B,
            business_orientation_confidence=0.85,
            business_orientation_evidence=[sample_evidence],
            operational_industries=[primary_ind],
            is_diversified=False,
        )
        assert profile.identity.master_exhibitor_name == "Acme Software Corp"
        assert profile.business_orientation == BusinessOrientation.B2B
        assert profile.business_orientation_confidence == 0.85
        assert len(profile.operational_industries) == 1
        assert profile.is_diversified is False

    def test_company_profile_diversified_multi_industry(self, sample_evidence):
        """Diversified company with 1 primary and 2 secondary industries."""
        identity = CompanyIdentity(master_exhibitor_name="Siemens AG")
        ind1 = ExtractedIndustry(
            vertical_id="V01",
            vertical_name="Information Technology & Software",
            classification_type=IndustryClassificationType.PRIMARY,
            is_primary=True,
            confidence=0.90,
            evidence=[sample_evidence],
        )
        ind2 = ExtractedIndustry(
            vertical_id="V03",
            vertical_name="Industrial Manufacturing & Machinery",
            classification_type=IndustryClassificationType.SECONDARY,
            is_primary=False,
            confidence=0.85,
            evidence=[sample_evidence],
        )
        ind3 = ExtractedIndustry(
            vertical_id="V06",
            vertical_name="Energy, Utilities & Clean Technology",
            classification_type=IndustryClassificationType.SECONDARY,
            is_primary=False,
            confidence=0.78,
            evidence=[sample_evidence],
        )
        profile = ExtractedCompanyProfile(
            identity=identity,
            business_orientation=BusinessOrientation.B2B,
            business_orientation_confidence=0.90,
            operational_industries=[ind1, ind2, ind3],
            is_diversified=True,
            diagnostics=["DIVERSIFIED_CONGLOMERATE: Validated unified corporate parent identity"],
        )
        assert profile.is_diversified is True
        assert len(profile.operational_industries) == 3
        primaries = [ind for ind in profile.operational_industries if ind.is_primary]
        assert len(primaries) == 1

    def test_company_profile_multiple_primaries_rejected(self, sample_evidence):
        """Profile cannot have more than one primary industry."""
        identity = CompanyIdentity(master_exhibitor_name="Conflict Corp")
        ind1 = ExtractedIndustry(
            vertical_id="V01",
            vertical_name="IT",
            classification_type=IndustryClassificationType.PRIMARY,
            is_primary=True,
            confidence=0.80,
        )
        ind2 = ExtractedIndustry(
            vertical_id="V02",
            vertical_name="Healthcare",
            classification_type=IndustryClassificationType.PRIMARY,
            is_primary=True,
            confidence=0.79,
        )
        with pytest.raises(ValidationError, match="more than one primary industry"):
            ExtractedCompanyProfile(
                identity=identity,
                operational_industries=[ind1, ind2],
            )

    def test_company_profile_more_than_two_secondaries_rejected(self, sample_evidence):
        """Profile cannot have more than two secondary industries."""
        identity = CompanyIdentity(master_exhibitor_name="Multi Corp")
        ind_p = ExtractedIndustry(
            vertical_id="V01",
            vertical_name="IT",
            classification_type=IndustryClassificationType.PRIMARY,
            is_primary=True,
            confidence=0.85,
        )
        ind_s1 = ExtractedIndustry(
            vertical_id="V03",
            vertical_name="Mfg",
            classification_type=IndustryClassificationType.SECONDARY,
            is_primary=False,
            confidence=0.75,
        )
        ind_s2 = ExtractedIndustry(
            vertical_id="V04",
            vertical_name="Telecom",
            classification_type=IndustryClassificationType.SECONDARY,
            is_primary=False,
            confidence=0.72,
        )
        ind_s3 = ExtractedIndustry(
            vertical_id="V06",
            vertical_name="Energy",
            classification_type=IndustryClassificationType.SECONDARY,
            is_primary=False,
            confidence=0.70,
        )
        with pytest.raises(ValidationError, match="more than two secondary industries"):
            ExtractedCompanyProfile(
                identity=identity,
                operational_industries=[ind_p, ind_s1, ind_s2, ind_s3],
            )

    def test_company_profile_duplicate_vertical_ids_rejected(self):
        """Duplicate vertical IDs in operational_industries must be rejected."""
        identity = CompanyIdentity(master_exhibitor_name="Dupe Corp")
        ind1 = ExtractedIndustry(
            vertical_id="V01",
            vertical_name="IT Software",
            classification_type=IndustryClassificationType.PRIMARY,
            is_primary=True,
            confidence=0.85,
        )
        ind2 = ExtractedIndustry(
            vertical_id="V01",
            vertical_name="IT Services",
            classification_type=IndustryClassificationType.SECONDARY,
            is_primary=False,
            confidence=0.75,
        )
        with pytest.raises(ValidationError, match="Duplicate vertical_id"):
            ExtractedCompanyProfile(
                identity=identity,
                operational_industries=[ind1, ind2],
            )

    def test_company_profile_secondary_without_primary_rejected(self):
        """Secondary industry cannot exist without an established primary industry."""
        identity = CompanyIdentity(master_exhibitor_name="No Primary Corp")
        ind_s = ExtractedIndustry(
            vertical_id="V03",
            vertical_name="Mfg",
            classification_type=IndustryClassificationType.SECONDARY,
            is_primary=False,
            confidence=0.72,
        )
        with pytest.raises(ValidationError, match="Secondary industries cannot be designated without an established primary"):
            ExtractedCompanyProfile(
                identity=identity,
                operational_industries=[ind_s],
            )

    def test_company_profile_unknown_orientation_fallback(self):
        """Unknown business orientation when evidence is ambiguous or absent."""
        identity = CompanyIdentity(master_exhibitor_name="Ambiguous Inc")
        profile = ExtractedCompanyProfile(
            identity=identity,
            business_orientation=BusinessOrientation.UNKNOWN,
            business_orientation_confidence=0.0,
            diagnostics=["INSUFFICIENT_ORIENTATION_EVIDENCE"],
        )
        assert profile.business_orientation == BusinessOrientation.UNKNOWN
        assert profile.business_orientation_confidence == 0.0
        assert "INSUFFICIENT_ORIENTATION_EVIDENCE" in profile.diagnostics


# ============================================================================
# 5. BUSINESS PROFILE RESULT & SERIALIZATION TESTS
# ============================================================================

class TestBusinessProfileResultAndSerialization:

    def test_result_count_auto_synchronization(self, sample_evidence):
        identity = CompanyIdentity(master_exhibitor_name="AutoCount AG")
        profile = ExtractedCompanyProfile(identity=identity)

        prod1 = ExtractedProduct(name="P1", confidence=0.8)
        prod2 = ExtractedProduct(name="P2", confidence=0.9)
        srv1 = ExtractedService(name="S1", confidence=0.75)
        sol1 = ExtractedSolution(name="Sol1", confidence=0.85)

        result = ExtractedBusinessProfileResult(
            company_profile=profile,
            products=[prod1, prod2],
            services=[srv1],
            solutions=[sol1],
        )

        assert result.total_products_detected == 2
        assert result.total_services_detected == 1
        assert result.total_solutions_detected == 1
        assert result.total_offerings_detected == 4

    def test_pydantic_serialization_roundtrip(self, sample_evidence):
        """Verify full JSON serialization and deserialization preserves all fields and types."""
        identity = CompanyIdentity(
            master_exhibitor_name="Apex Robotics Technologies GmbH",
            website_declared_name=ExtractedValue(value="Apex Robotics", evidence=sample_evidence),
            legal_name=ExtractedValue(value="Apex Robotics GmbH", evidence=sample_evidence),
            reconciliation_state=IdentityReconciliationState.MATCH,
        )
        industry = ExtractedIndustry(
            vertical_id="V03",
            vertical_name="Industrial Manufacturing & Machinery",
            classification_type=IndustryClassificationType.PRIMARY,
            is_primary=True,
            confidence=0.88,
            evidence=[sample_evidence],
        )
        target_market = ExtractedTargetMarket(
            customer_segments=[ExtractedValue(value="Automotive Tier-1", evidence=sample_evidence)],
            industries_served=[ExtractedValue(value="Automotive", evidence=sample_evidence)],
            geographic_markets=[ExtractedValue(value="DACH Region", evidence=sample_evidence)],
        )
        profile = ExtractedCompanyProfile(
            identity=identity,
            business_orientation=BusinessOrientation.B2B,
            business_orientation_confidence=0.85,
            business_orientation_evidence=[sample_evidence],
            operational_industries=[industry],
            target_market=target_market,
            is_diversified=False,
            diagnostics=["DIAGNOSTIC_VERIFIED"],
        )
        product = ExtractedProduct(
            name="ApexRobo 500",
            sku="AR-500",
            ownership=OfferingOwnership.PROPRIETARY,
            confidence=0.95,
            evidence=[sample_evidence],
            source_pages=["https://example.com/p1"],
        )

        original_result = ExtractedBusinessProfileResult(
            company_profile=profile,
            products=[product],
        )

        # 1. Dump to JSON string
        json_str = original_result.model_dump_json()
        assert "Apex Robotics Technologies GmbH" in json_str
        assert "Industrial Manufacturing & Machinery" in json_str
        assert "PROPRIETARY" in json_str

        # 2. Rehydrate from JSON string
        rehydrated = ExtractedBusinessProfileResult.model_validate_json(json_str)

        assert rehydrated.company_profile.identity.master_exhibitor_name == original_result.company_profile.identity.master_exhibitor_name
        assert rehydrated.company_profile.business_orientation == BusinessOrientation.B2B
        assert rehydrated.company_profile.operational_industries[0].vertical_id == "V03"
        assert rehydrated.company_profile.operational_industries[0].confidence == 0.88
        assert len(rehydrated.products) == 1
        assert rehydrated.products[0].name == "ApexRobo 500"
        assert rehydrated.products[0].ownership == OfferingOwnership.PROPRIETARY
        assert rehydrated.total_offerings_detected == 1

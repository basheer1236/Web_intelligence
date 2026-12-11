"""
app/intelligence/extractors
Specialized deterministic intelligence extractors for Phase 4.
"""

from app.intelligence.extractors.contact_extractor import ContactExtractor
from app.intelligence.extractors.legal_name_normalizer import (
    normalize_legal_name,
    reconcile_company_identity,
)
from app.intelligence.extractors.location_extractor import LocationExtractor
from app.intelligence.extractors.metadata_extractor import MetadataExtractor
from app.intelligence.extractors.offering_extractor import OfferingExtractor
from app.intelligence.extractors.technology_extractor import TechnologyExtractor
from app.intelligence.extractors.technology_registry import (
    DetectionRule,
    TECHNOLOGY_REGISTRY,
    TechnologySignature,
)

__all__ = [
    "ContactExtractor",
    "DetectionRule",
    "LocationExtractor",
    "MetadataExtractor",
    "OfferingExtractor",
    "TechnologyExtractor",
    "TECHNOLOGY_REGISTRY",
    "TechnologySignature",
    "normalize_legal_name",
    "reconcile_company_identity",
]

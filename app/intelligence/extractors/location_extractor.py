"""
app/intelligence/extractors/location_extractor.py
Deterministic business location and physical address extractor for Phase 4 Milestone 4.3.
Extracts declared commercial addresses (street, city, state/region, postal code, country)
from in-memory PageArtifact Schema.org JSON-LD and structured contact text.
Strictly distinguishes commercial business locations from network/hosting server infrastructure.
"""

from datetime import datetime, timezone
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from app.intelligence.models import (
    EvidenceTuple,
    ExtractedBusinessLocation,
    ExtractedLocationResult,
    ExtractedValue,
    ExtractionMethod,
    PageArtifact,
)

logger = logging.getLogger(__name__)

# Structured address component regex patterns for visible text on contact pages
US_ADDRESS_REGEX = re.compile(
    r"\b(\d{1,5}\s+[A-Za-z0-9\s.,#-]+?(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Way|Court|Ct|Place|Pl|Square|Sq|Parkway|Pkwy)(?:[\s,]+(?:Suite|Ste|Unit|Apt|Floor|Fl|Building|Bldg|#)\s*[A-Za-z0-9-]+)?)\s*,\s*([A-Za-z\s]+?)\s*,\s*([A-Z]{2})\s+([0-9]{5}(?:-[0-9]{4})?)(?:\s*,\s*([A-Za-z\s]+?))?(?=[.,;\s]|$)",
    re.IGNORECASE,
)

UK_ADDRESS_REGEX = re.compile(
    r"\b(\d{1,5}\s+[A-Za-z0-9\s.,#-]+?(?:Street|St|Road|Rd|Lane|Ln|Avenue|Ave|Way))\s*,\s*([A-Za-z\s]+?)\s*,\s*([A-Z]{1,2}[0-9][0-9A-Z]?\s+[0-9][A-Z]{2})\b",
    re.IGNORECASE,
)

INDIA_ADDRESS_REGEX = re.compile(
    r"\b((?:Plot|Survey|Phase|Sector|GIDC|Road|Street|Block|Bldg|Unit|Flat|Shop|Shed|No\.?)[\s\w.,#/-]+?),\s*([A-Za-z\s]+?)\s*-\s*([1-9][0-9]{5})\s+([A-Za-z\s]+?)(?:\s*\((?:India|INDIA)\)|\s*,?\s*India)?\b",
    re.IGNORECASE,
)

INDIA_INDUSTRIAL_PIN_REGEX = re.compile(
    r"\b((?:[A-Za-z]{1,4}[-/]\d+[A-Za-z0-9/-]*|(?:Plot|Survey|Phase|Sector|Site|GIDC|Industrial\s+Area|Ind\.?\s*Area|Road|Street|Block|Bldg|Unit|Flat|Shop|Shed|No\.?)\b)[\w\s.,#/-]{3,90}?)\s*(?:,\s*|\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\s*-\s*([1-9][0-9]{5})\s*,\s*([A-Za-z\s]{2,40}?)(?:\s*,\s*India|\s*\(\s*India\s*\))",
    re.IGNORECASE,
)

# Supported Schema.org company entity types
COMPANY_ENTITY_TYPES = frozenset({
    "organization",
    "corporation",
    "localbusiness",
    "store",
    "automotivedealer",
    "automotivebusiness",
    "educationalorganization",
    "ngo",
    "governmentorganization",
    "medicalorganization",
    "financialservice",
    "professionalservice",
    "professionalbusiness",
    "restaurant",
    "hotel",
    "lodgingbusiness",
    "company",
    "enterprise",
    "wholesalestore",
    "distributor",
    "employmentagency",
    "entertainmentbusiness",
    "foodestablishment",
    "healthandbeautybusiness",
    "homeandconstructionbusiness",
    "legalservice",
    "library",
    "radiostation",
    "realestateagent",
    "recyclingcenter",
    "selfstorage",
    "shoppingcenter",
    "sportsactivitylocation",
    "televisionstation",
    "touristinformationcenter",
    "travelagency",
})

# Disallowed Schema.org entity types that must NOT be attributed as company business locations
DISALLOWED_ENTITY_TYPES = frozenset({
    "event",
    "businessevent",
    "childrensevent",
    "comedyevent",
    "courseinstance",
    "danceevent",
    "deliveryevent",
    "educationalevent",
    "exhibitionevent",
    "festival",
    "foodevent",
    "hackathon",
    "literaryevent",
    "musicevent",
    "publicationevent",
    "saleevent",
    "screeningevent",
    "socialevent",
    "sportsevent",
    "theaterevent",
    "visualartsevent",
    "jobposting",
    "review",
    "product",
    "person",
    "creativework",
    "newsarticle",
    "blogposting",
    "webpage",
    "website",
})

# Obvious CMS / theme placeholder strings that must not be extracted as corporate locations
PLACEHOLDER_LOCATION_STRINGS = frozenset({
    "your city",
    "your country",
    "your state",
    "your street",
    "your street address",
    "city name",
    "country name",
    "state name",
    "street name",
    "address here",
    "street address here",
    "city here",
    "country here",
    "insert address",
    "insert street",
    "insert city",
    "lorem ipsum",
    "123 main st",
    "123 main street",
    "anytown",
    "any city",
    "sample city",
    "demo city",
})


class LocationExtractor:
    """
    Deterministic business address and physical location extraction engine.
    Extracts headquarters, branch offices, and operational facilities from PageArtifacts.
    """

    @classmethod
    def _is_placeholder_text(cls, text: Optional[str]) -> bool:
        """Checks if a string is an obvious CMS or theme template placeholder."""
        if not text:
            return False
        clean = text.strip().lower()
        if clean in PLACEHOLDER_LOCATION_STRINGS:
            return True
        words = clean.split()
        if len(words) >= 2 and words[0] == "your" and words[1] in ("city", "country", "state", "street", "address", "town"):
            return True
        if clean.startswith("lorem ipsum"):
            return True
        return False

    @classmethod
    def extract_from_artifact(cls, artifact: PageArtifact) -> ExtractedLocationResult:
        """Extracts business locations from a single PageArtifact."""
        return cls.extract_from_artifacts([artifact])

    @classmethod
    def extract_from_artifacts(
        cls, artifacts: List[PageArtifact]
    ) -> ExtractedLocationResult:
        """
        Extracts, validates, and deduplicates declared physical business locations
        across multiple PageArtifacts representing a company crawl.
        """
        result = ExtractedLocationResult()
        # Deduplication map: normalized composite address key -> ExtractedBusinessLocation data
        loc_map: Dict[str, Dict] = {}

        for art in artifacts:
            source_url = art.final_url or art.requested_url

            # 1. Extract from Schema.org JSON-LD
            for raw_addr in cls._extract_from_json_ld(art):
                key = cls._create_location_key(raw_addr)
                if not key:
                    continue
                if key not in loc_map:
                    loc_map[key] = {
                        "location_type": raw_addr.location_type,
                        "raw_address": raw_addr.raw_address,
                        "street_address": raw_addr.street_address,
                        "locality": raw_addr.locality,
                        "region": raw_addr.region,
                        "postal_code": raw_addr.postal_code,
                        "country": raw_addr.country,
                        "evidence": [],
                        "seen_evidence_keys": set(),
                    }
                entry = loc_map[key]
                for ev in raw_addr.evidence:
                    ev_key = (ev.source_url, ev.supporting_text, ev.extraction_method)
                    if ev_key not in entry["seen_evidence_keys"]:
                        entry["seen_evidence_keys"].add(ev_key)
                        entry["evidence"].append(ev)

            # 2. Extract from structured body text on contact pages
            if cls._is_location_bearing_page(art):
                for text_addr in cls._extract_from_text(art):
                    key = cls._create_location_key(text_addr)
                    if not key:
                        continue
                    if key not in loc_map:
                        loc_map[key] = {
                            "location_type": text_addr.location_type,
                            "raw_address": text_addr.raw_address,
                            "street_address": text_addr.street_address,
                            "locality": text_addr.locality,
                            "region": text_addr.region,
                            "postal_code": text_addr.postal_code,
                            "country": text_addr.country,
                            "evidence": [],
                            "seen_evidence_keys": set(),
                        }
                    entry = loc_map[key]
                    for ev in text_addr.evidence:
                        ev_key = (ev.source_url, ev.supporting_text, ev.extraction_method)
                        if ev_key not in entry["seen_evidence_keys"]:
                            entry["seen_evidence_keys"].add(ev_key)
                            entry["evidence"].append(ev)

        # Build final validated ExtractedBusinessLocation models
        for key, data in sorted(loc_map.items()):
            evidence_list = data["evidence"]
            confidence = cls._calculate_confidence(evidence_list)
            loc = ExtractedBusinessLocation(
                location_type=data["location_type"],
                raw_address=data["raw_address"],
                street_address=data["street_address"],
                locality=data["locality"],
                region=data["region"],
                postal_code=data["postal_code"],
                country=data["country"],
                evidence=evidence_list,
                confidence=confidence,
            )
            result.locations.append(loc)

        result.total_locations_detected = len(result.locations)
        return result

    # ========================================================================
    # JSON-LD EXTRACTION INTERNALS
    # ========================================================================

    @classmethod
    def _get_node_types(cls, node: Dict[str, Any]) -> Set[str]:
        """Extracts normalized lowercase Schema.org @type values from a node."""
        raw_type = node.get("@type", "")
        if isinstance(raw_type, list):
            return {
                str(t).lower().replace("schema:", "").replace("http://schema.org/", "").replace("https://schema.org/", "")
                for t in raw_type
            }
        elif isinstance(raw_type, str):
            return {
                raw_type.lower().replace("schema:", "").replace("http://schema.org/", "").replace("https://schema.org/", "")
            }
        return set()

    @classmethod
    def _is_disallowed_entity(cls, node: Dict[str, Any]) -> bool:
        """Returns True if the node represents an entity whose address must not be extracted as a company office."""
        types = cls._get_node_types(node)
        for t in types:
            if t in DISALLOWED_ENTITY_TYPES or any(dis in t for dis in ("event", "jobposting", "review", "product")):
                return True
        return False

    @classmethod
    def _is_company_entity(cls, node: Dict[str, Any]) -> bool:
        """Returns True if the node represents an authorized company business entity."""
        if cls._is_disallowed_entity(node):
            return False
        types = cls._get_node_types(node)
        for t in types:
            if t in COMPANY_ENTITY_TYPES or any(comp in t for comp in ("organization", "corporation", "business", "store", "company")):
                return True
        return False

    @classmethod
    def _extract_from_json_ld(cls, artifact: PageArtifact) -> List[ExtractedBusinessLocation]:
        """Extracts PostalAddress structures from JSON-LD blocks belonging to company entities."""
        extracted: List[ExtractedBusinessLocation] = []
        source_url = artifact.final_url or artifact.requested_url

        for block in artifact.json_ld_blocks:
            addr_nodes = cls._find_address_nodes(block)
            for addr_dict in addr_nodes:
                loc = cls._parse_postal_address_dict(addr_dict, source_url)
                if loc:
                    extracted.append(loc)

        return extracted

    @classmethod
    def _find_address_nodes(cls, node: Any, parent_is_company: bool = False) -> List[Dict[str, Any]]:
        """
        Finds all PostalAddress dictionary nodes within a JSON-LD structure
        preserving Schema.org company entity context.
        Rejects addresses under Event, JobPosting, and other disallowed entities.
        Rejects standalone PostalAddress nodes without company context.
        """
        addrs: List[Dict[str, Any]] = []
        if isinstance(node, list):
            for item in node:
                addrs.extend(cls._find_address_nodes(item, parent_is_company=parent_is_company))
            return addrs

        if not isinstance(node, dict):
            return addrs

        # If this node represents a disallowed entity (Event, JobPosting, etc.), reject its entire subtree
        if cls._is_disallowed_entity(node):
            return addrs

        # Handle @graph structures
        if "@graph" in node and isinstance(node["@graph"], list):
            for item in node["@graph"]:
                addrs.extend(cls._find_address_nodes(item, parent_is_company=False))
            return addrs

        is_company = cls._is_company_entity(node)
        raw_types = cls._get_node_types(node)

        # If this node itself is a PostalAddress or an address dictionary under a company entity:
        has_addr_fields = any(
            k in node for k in ("streetAddress", "addressLocality", "postalCode", "addressCountry", "addressRegion")
        )
        if any("postaladdress" in t for t in raw_types) or (parent_is_company and has_addr_fields):
            if parent_is_company:
                addrs.append(node)
            return addrs

        # If this node IS a company entity:
        if is_company:
            # 1. Direct address field (single or list)
            raw_addr = node.get("address")
            if isinstance(raw_addr, dict):
                addrs.extend(cls._find_address_nodes(raw_addr, parent_is_company=True))
            elif isinstance(raw_addr, list):
                for item in raw_addr:
                    if isinstance(item, dict):
                        addrs.extend(cls._find_address_nodes(item, parent_is_company=True))

            # 2. location field (Place or PostalAddress)
            raw_loc = node.get("location")
            if isinstance(raw_loc, dict):
                if "address" in raw_loc:
                    addrs.extend(cls._find_address_nodes(raw_loc["address"], parent_is_company=True))
                else:
                    addrs.extend(cls._find_address_nodes(raw_loc, parent_is_company=True))
            elif isinstance(raw_loc, list):
                for item in raw_loc:
                    if isinstance(item, dict):
                        if "address" in item:
                            addrs.extend(cls._find_address_nodes(item["address"], parent_is_company=True))
                        else:
                            addrs.extend(cls._find_address_nodes(item, parent_is_company=True))

            # 3. Sub-organizations / departments / branches
            for sub_key in ("subOrganization", "department", "branch", "suborganization"):
                sub_val = node.get(sub_key)
                if isinstance(sub_val, dict):
                    addrs.extend(cls._find_address_nodes(sub_val, parent_is_company=True))
                elif isinstance(sub_val, list):
                    for sub_item in sub_val:
                        if isinstance(sub_item, dict):
                            addrs.extend(cls._find_address_nodes(sub_item, parent_is_company=True))
        else:
            # Node is not a company entity and not disallowed (e.g. WebSite, WebPage, generic container)
            # Traverse children looking for company entities
            for k, val in node.items():
                if k in ("@context", "@id"):
                    continue
                if isinstance(val, (dict, list)):
                    addrs.extend(cls._find_address_nodes(val, parent_is_company=parent_is_company))

        return addrs

    @classmethod
    def _parse_postal_address_dict(
        cls, addr_node: Dict[str, Any], source_url: str
    ) -> Optional[ExtractedBusinessLocation]:
        """Parses a Schema.org PostalAddress dictionary node into an ExtractedBusinessLocation."""
        has_fields = any(
            k in addr_node for k in ("streetAddress", "addressLocality", "postalCode", "addressCountry", "addressRegion")
        )
        if not has_fields and "name" not in addr_node:
            return None

        ev_tuple = EvidenceTuple(
            source_url=source_url,
            supporting_text=f"JSON-LD PostalAddress: {str(addr_node)[:300]}",
            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
            heuristic_score=0.95,
            is_directly_observed=True,
            extracted_at=datetime.now(timezone.utc),
        )

        def make_field(field_key: str) -> Optional[ExtractedValue[str]]:
            val = addr_node.get(field_key)
            if val and isinstance(val, (str, int)):
                clean_str = str(val).strip()
                if clean_str and not cls._is_placeholder_text(clean_str):
                    return ExtractedValue(
                        value=clean_str,
                        evidence=EvidenceTuple(
                            source_url=source_url,
                            supporting_text=f"PostalAddress.{field_key}: {clean_str}",
                            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                            heuristic_score=0.95,
                            is_directly_observed=True,
                            extracted_at=datetime.now(timezone.utc),
                        ),
                    )
            return None

        # Country handling (can be string or {"name": "..."})
        country_val = None
        raw_country = addr_node.get("addressCountry")
        if isinstance(raw_country, dict):
            c_name = raw_country.get("name") or raw_country.get("@id")
            if c_name and isinstance(c_name, str):
                c_clean = c_name.strip()
                if not cls._is_placeholder_text(c_clean):
                    country_val = ExtractedValue(
                        value=c_clean,
                        evidence=EvidenceTuple(
                            source_url=source_url,
                            supporting_text=f"PostalAddress.addressCountry.name: {c_clean}",
                            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                            heuristic_score=0.95,
                            is_directly_observed=True,
                            extracted_at=datetime.now(timezone.utc),
                        ),
                    )
        elif raw_country and isinstance(raw_country, str):
            if not cls._is_placeholder_text(raw_country):
                country_val = make_field("addressCountry")

        raw_addr_val = None
        raw_name = addr_node.get("name") or addr_node.get("description")
        if raw_name and isinstance(raw_name, str) and raw_name.strip():
            raw_clean = raw_name.strip()
            if not cls._is_placeholder_text(raw_clean):
                raw_addr_val = ExtractedValue(
                    value=raw_clean,
                    evidence=EvidenceTuple(
                        source_url=source_url,
                        supporting_text=f"PostalAddress.name: {raw_clean}",
                        extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                        heuristic_score=0.90,
                        is_directly_observed=True,
                        extracted_at=datetime.now(timezone.utc),
                    ),
                )

        street = make_field("streetAddress")
        locality = make_field("addressLocality")
        region = make_field("addressRegion")
        postal = make_field("postalCode")

        # Must have at least a street, a locality, or a raw address
        if not (street or locality or postal or raw_addr_val):
            return None

        return ExtractedBusinessLocation(
            location_type="OFFICE",
            raw_address=raw_addr_val,
            street_address=street,
            locality=locality,
            region=region,
            postal_code=postal,
            country=country_val,
            evidence=[ev_tuple],
            confidence=0.95,
        )

    # ========================================================================
    # STRUCTURED TEXT EXTRACTION INTERNALS
    # ========================================================================

    @classmethod
    def _extract_from_text(cls, artifact: PageArtifact) -> List[ExtractedBusinessLocation]:
        """Extracts structured commercial addresses from visible text on contact pages."""
        extracted: List[ExtractedBusinessLocation] = []
        source_url = artifact.final_url or artifact.requested_url
        text_corpus = f"{artifact.lead_snippet} {artifact.clean_body_text}"

        # 1. Match US formatted addresses: Street, City, State ZIP, Country
        for match in US_ADDRESS_REGEX.finditer(text_corpus):
            street, city, state, zipcode, country = (
                match.group(1), match.group(2), match.group(3), match.group(4), match.group(5)
            )
            raw_block = match.group(0).strip()
            if cls._is_placeholder_text(city) or cls._is_placeholder_text(country) or cls._is_placeholder_text(street) or cls._is_placeholder_text(raw_block):
                continue
            ev_tuple = EvidenceTuple(
                source_url=source_url,
                supporting_text=f"Contact page text address: {raw_block}",
                extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                heuristic_score=0.85,
                is_directly_observed=True,
                extracted_at=datetime.now(timezone.utc),
            )

            def make_txt_val(val_str: Optional[str], field_name: str) -> Optional[ExtractedValue[str]]:
                if val_str and val_str.strip():
                    clean = val_str.strip()
                    if not cls._is_placeholder_text(clean):
                        return ExtractedValue(
                            value=clean,
                            evidence=EvidenceTuple(
                                source_url=source_url,
                                supporting_text=f"Address.{field_name}: {clean}",
                                extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                                heuristic_score=0.85,
                                is_directly_observed=True,
                                extracted_at=datetime.now(timezone.utc),
                            ),
                        )
                return None

            loc = ExtractedBusinessLocation(
                location_type="OFFICE",
                raw_address=make_txt_val(raw_block, "raw_address"),
                street_address=make_txt_val(street, "street"),
                locality=make_txt_val(city, "city"),
                region=make_txt_val(state, "state"),
                postal_code=make_txt_val(zipcode, "postal_code"),
                country=make_txt_val(country or "USA", "country"),
                evidence=[ev_tuple],
                confidence=0.85,
            )
            extracted.append(loc)

        # 2. Match UK formatted addresses: Street, City, Postcode
        for match in UK_ADDRESS_REGEX.finditer(text_corpus):
            street, city, postcode = match.group(1), match.group(2), match.group(3)
            raw_block = match.group(0).strip()
            if cls._is_placeholder_text(city) or cls._is_placeholder_text(street) or cls._is_placeholder_text(raw_block):
                continue
            ev_tuple = EvidenceTuple(
                source_url=source_url,
                supporting_text=f"UK contact text address: {raw_block}",
                extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                heuristic_score=0.85,
                is_directly_observed=True,
                extracted_at=datetime.now(timezone.utc),
            )

            def make_uk_val(val_str: Optional[str], field_name: str) -> Optional[ExtractedValue[str]]:
                if val_str and val_str.strip():
                    clean = val_str.strip()
                    if not cls._is_placeholder_text(clean):
                        return ExtractedValue(
                            value=clean,
                            evidence=EvidenceTuple(
                                source_url=source_url,
                                supporting_text=f"Address.{field_name}: {clean}",
                                extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                                heuristic_score=0.85,
                                is_directly_observed=True,
                                extracted_at=datetime.now(timezone.utc),
                            ),
                        )
                return None

            loc = ExtractedBusinessLocation(
                location_type="OFFICE",
                raw_address=make_uk_val(raw_block, "raw_address"),
                street_address=make_uk_val(street, "street"),
                locality=make_uk_val(city, "city"),
                region=None,
                postal_code=make_uk_val(postcode, "postal_code"),
                country=make_uk_val("UK", "country"),
                evidence=[ev_tuple],
                confidence=0.85,
            )
            extracted.append(loc)

        # 3. Match India formatted addresses: Plot/Street, City - Pincode State (India)
        india_matched_pins: Set[str] = set()
        for pat in (INDIA_ADDRESS_REGEX, INDIA_INDUSTRIAL_PIN_REGEX):
            for match in pat.finditer(text_corpus):
                street, city, pincode, state = (
                    match.group(1), match.group(2), match.group(3), match.group(4)
                )
                raw_block = match.group(0).strip()
                if pincode in india_matched_pins:
                    continue
                if cls._is_placeholder_text(city) or cls._is_placeholder_text(street) or cls._is_placeholder_text(raw_block):
                    continue
                india_matched_pins.add(pincode)
                ev_tuple = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"India contact text address: {raw_block}",
                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                    heuristic_score=0.90,
                    is_directly_observed=True,
                    extracted_at=datetime.now(timezone.utc),
                )

                def make_in_val(val_str: Optional[str], field_name: str) -> Optional[ExtractedValue[str]]:
                    if val_str and val_str.strip():
                        clean = val_str.strip()
                        if not cls._is_placeholder_text(clean):
                            return ExtractedValue(
                                value=clean,
                                evidence=EvidenceTuple(
                                    source_url=source_url,
                                    supporting_text=f"Address.{field_name}: {clean}",
                                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                                    heuristic_score=0.90,
                                    is_directly_observed=True,
                                    extracted_at=datetime.now(timezone.utc),
                                ),
                            )
                    return None

                loc = ExtractedBusinessLocation(
                    location_type="OFFICE",
                    raw_address=make_in_val(raw_block, "raw_address"),
                    street_address=make_in_val(street, "street"),
                    locality=make_in_val(city, "city"),
                    region=make_in_val(state, "state"),
                    postal_code=make_in_val(pincode, "postal_code"),
                    country=make_in_val("India", "country"),
                    evidence=[ev_tuple],
                    confidence=0.90,
                )
                extracted.append(loc)

        return extracted

    # ========================================================================
    # HELPER UTILITIES
    # ========================================================================

    @classmethod
    def _create_location_key(cls, loc: ExtractedBusinessLocation) -> str:
        """Constructs a composite normalization key for deduplication."""
        parts = []
        if loc.street_address and loc.street_address.value:
            parts.append(re.sub(r"[^\w\s]", "", loc.street_address.value.lower()).strip())
        if loc.locality and loc.locality.value:
            parts.append(loc.locality.value.lower().strip())
        if loc.postal_code and loc.postal_code.value:
            parts.append(re.sub(r"\s+", "", loc.postal_code.value.lower()))
        if loc.country and loc.country.value:
            parts.append(loc.country.value.lower().strip())

        if not parts and loc.raw_address and loc.raw_address.value:
            raw_val = loc.raw_address.value.lower().strip()
            if cls._is_placeholder_text(raw_val):
                return ""
            return re.sub(r"[^\w\s]", "", raw_val).strip()

        # If every extracted part was a placeholder, reject the location
        valid_parts = [p for p in parts if not cls._is_placeholder_text(p)]
        if not valid_parts:
            return ""

        return "|".join(parts)

    @classmethod
    def _is_location_bearing_page(cls, artifact: PageArtifact) -> bool:
        """Determines whether a page is likely to contain physical business address information."""
        if artifact.page_type in ("contact", "contact_us", "about", "company"):
            return True
        url_lower = (artifact.final_url or artifact.requested_url).lower()
        return any(term in url_lower for term in ("contact", "about", "location", "office", "headquarter"))

    @classmethod
    def _flatten_nodes(cls, json_data: Any) -> List[Dict[str, Any]]:
        """Recursively flattens JSON-LD dictionary/list nodes and @graph structures."""
        nodes: List[Dict[str, Any]] = []
        if isinstance(json_data, dict):
            if "@graph" in json_data and isinstance(json_data["@graph"], list):
                for item in json_data["@graph"]:
                    nodes.extend(cls._flatten_nodes(item))
            else:
                nodes.append(json_data)
                for val in json_data.values():
                    if isinstance(val, (dict, list)):
                        nodes.extend(cls._flatten_nodes(val))
        elif isinstance(json_data, list):
            for item in json_data:
                nodes.extend(cls._flatten_nodes(item))
        return nodes

    @classmethod
    def _calculate_confidence(cls, evidence_list: List[EvidenceTuple]) -> float:
        """Calculates deterministic confidence score on [0.0, 1.0]."""
        if not evidence_list:
            return 0.0

        max_conf = max(ev.heuristic_score for ev in evidence_list)
        direct_methods = {
            ev.extraction_method
            for ev in evidence_list
            if ev.is_directly_observed and ev.extraction_method != ExtractionMethod.DETERMINISTIC_HEURISTIC
        }
        boost = 0.05 if len(direct_methods) >= 2 else 0.0
        return min(1.0, round(max_conf + boost, 2))

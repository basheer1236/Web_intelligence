"""
app/intelligence/extractors/metadata_extractor.py
Deterministic metadata extractor for Phase 4 Milestone 4.1.
Extracts and normalizes Schema.org JSON-LD (Organizations, Products, PostalAddresses),
Open Graph tags, standard HTML meta tags, and script references with strict evidence provenance.
"""

from datetime import datetime, timezone
import logging
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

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

logger = logging.getLogger(__name__)

# Known Schema.org organization subtype keywords
ORGANIZATION_TYPES: Set[str] = {
    "organization",
    "corporation",
    "localbusiness",
    "company",
    "enterprise",
    "store",
    "automotivedealer",
    "educationalorganization",
    "ngo",
    "governmentorganization",
    "medicalorganization",
    "financialservice",
}

# Known Schema.org product/service subtype keywords
PRODUCT_TYPES: Set[str] = {
    "product",
    "service",
    "offercatalog",
    "individualproduct",
    "productmodel",
    "softwareapplication",
}


class MetadataExtractor:
    """
    Deterministic metadata extraction engine.
    Extracts structured schema.org entities and HTML/OG metadata from PageArtifacts.
    Guarantees that missing fields are never invented and all values carry verified provenance.

    Important: All heuristic scores represent deterministic rule-based weights on [0.0, 1.0]
    reflecting signal specificity and provenance quality. They are NOT statistical or calibrated
    probabilities.
    """

    @classmethod
    def _create_evidence(
        cls,
        source_url: str,
        supporting_text: str,
        method: ExtractionMethod,
        heuristic_score: float,
        is_directly_observed: bool = True,
    ) -> EvidenceTuple:
        """Helper to construct standardized EvidenceTuple."""
        return EvidenceTuple(
            source_url=source_url,
            supporting_text=supporting_text[:1500],
            extraction_method=method,
            heuristic_score=round(heuristic_score, 2),
            is_directly_observed=is_directly_observed,
            extracted_at=datetime.now(timezone.utc),
        )

    @classmethod
    def _create_extracted_value(
        cls,
        value: str,
        source_url: str,
        supporting_text: str,
        method: ExtractionMethod,
        heuristic_score: float,
        is_directly_observed: bool = True,
    ) -> ExtractedValue[str]:
        """Helper to construct ExtractedValue[str] paired with EvidenceTuple."""
        evidence = cls._create_evidence(
            source_url=source_url,
            supporting_text=supporting_text,
            method=method,
            heuristic_score=heuristic_score,
            is_directly_observed=is_directly_observed,
        )
        return ExtractedValue(value=str(value).strip(), evidence=evidence)

    @classmethod
    def _normalize_type_string(cls, raw_type: Any) -> Set[str]:
        """
        Normalizes Schema.org @type values into a set of lowercased short names.
        Handles: "Organization", ["Organization", "LocalBusiness"], "https://schema.org/Product"
        """
        types_set = set()
        if not raw_type:
            return types_set

        raw_list = raw_type if isinstance(raw_type, list) else [raw_type]
        for t in raw_list:
            if isinstance(t, str):
                cleaned = t.strip().rstrip("/").split("/")[-1].lower()
                if cleaned:
                    types_set.add(cleaned)
        return types_set

    @classmethod
    def _flatten_nodes(cls, json_data: Any) -> List[Dict[str, Any]]:
        """
        Recursively extracts all dictionary nodes from JSON-LD data,
        transparently traversing single objects, lists, and nested @graph structures.
        """
        nodes: List[Dict[str, Any]] = []

        if isinstance(json_data, dict):
            # Check for @graph wrapper
            if "@graph" in json_data and isinstance(json_data["@graph"], list):
                for item in json_data["@graph"]:
                    nodes.extend(cls._flatten_nodes(item))
            else:
                nodes.append(json_data)
                # Also check nested objects (e.g. organization with sub-departments or publisher)
                for val in json_data.values():
                    if isinstance(val, (dict, list)):
                        nodes.extend(cls._flatten_nodes(val))

        elif isinstance(json_data, list):
            for item in json_data:
                nodes.extend(cls._flatten_nodes(item))

        return nodes

    @classmethod
    def _extract_postal_address(
        cls, addr_node: Dict[str, Any], source_url: str
    ) -> Optional[ExtractedPostalAddress]:
        """Extracts structured PostalAddress from a JSON-LD node."""
        if not isinstance(addr_node, dict):
            return None

        types = cls._normalize_type_string(addr_node.get("@type"))
        has_address_fields = any(
            k in addr_node for k in ("streetAddress", "addressLocality", "postalCode", "addressCountry")
        )

        if not ("postaladdress" in types or has_address_fields):
            return None

        evidence = cls._create_evidence(
            source_url=source_url,
            supporting_text=f"JSON-LD PostalAddress node: {str(addr_node)[:300]}",
            method=ExtractionMethod.STRUCTURED_JSON_LD,
            heuristic_score=0.95,
        )

        def make_val(field_name: str) -> Optional[ExtractedValue[str]]:
            raw = addr_node.get(field_name)
            if raw and isinstance(raw, (str, int)):
                return cls._create_extracted_value(
                    value=str(raw),
                    source_url=source_url,
                    supporting_text=f"PostalAddress.{field_name}: {raw}",
                    method=ExtractionMethod.STRUCTURED_JSON_LD,
                    heuristic_score=0.95,
                )
            return None

        country_val = None
        raw_country = addr_node.get("addressCountry")
        if isinstance(raw_country, dict):
            c_name = raw_country.get("name") or raw_country.get("@id")
            if c_name:
                country_val = cls._create_extracted_value(
                    value=str(c_name),
                    source_url=source_url,
                    supporting_text=f"PostalAddress.addressCountry.name: {c_name}",
                    method=ExtractionMethod.STRUCTURED_JSON_LD,
                    heuristic_score=0.95,
                )
        elif raw_country:
            country_val = make_val("addressCountry")

        raw_val = None
        if "name" in addr_node and isinstance(addr_node["name"], str) and addr_node["name"].strip():
            raw_val = cls._create_extracted_value(
                value=addr_node["name"].strip(),
                source_url=source_url,
                supporting_text=f"PostalAddress.name: {addr_node['name'].strip()}",
                method=ExtractionMethod.STRUCTURED_JSON_LD,
                heuristic_score=0.90,
                is_directly_observed=True,
            )
        elif "description" in addr_node and isinstance(addr_node["description"], str) and addr_node["description"].strip():
            raw_val = cls._create_extracted_value(
                value=addr_node["description"].strip(),
                source_url=source_url,
                supporting_text=f"PostalAddress.description inferred as raw address: {addr_node['description'].strip()}",
                method=ExtractionMethod.DETERMINISTIC_HEURISTIC,
                heuristic_score=0.60,
                is_directly_observed=False,
            )

        return ExtractedPostalAddress(
            raw_address=raw_val,
            street_address=make_val("streetAddress"),
            address_locality=make_val("addressLocality"),
            address_region=make_val("addressRegion"),
            postal_code=make_val("postalCode"),
            address_country=country_val,
            evidence=evidence,
        )

    @classmethod
    def _extract_organization(
        cls, node: Dict[str, Any], source_url: str
    ) -> Optional[ExtractedOrganizationMetadata]:
        """Extracts Schema.org Organization/LocalBusiness from a node."""
        types = cls._normalize_type_string(node.get("@type"))
        matched_types = types.intersection(ORGANIZATION_TYPES)
        if not matched_types:
            return None

        org_type = sorted(matched_types)[0].capitalize()

        evidence = cls._create_evidence(
            source_url=source_url,
            supporting_text=f"JSON-LD {org_type} node: {str(node)[:300]}",
            method=ExtractionMethod.STRUCTURED_JSON_LD,
            heuristic_score=0.95,
            is_directly_observed=True,
        )

        def make_val(key: str) -> Optional[ExtractedValue[str]]:
            raw = node.get(key)
            if raw and isinstance(raw, str) and raw.strip():
                return cls._create_extracted_value(
                    value=raw.strip(),
                    source_url=source_url,
                    supporting_text=f"{org_type}.{key}: {raw.strip()}",
                    method=ExtractionMethod.STRUCTURED_JSON_LD,
                    heuristic_score=0.95,
                    is_directly_observed=True,
                )
            return None

        # Handle legal_name: directly observed if declared as legalName, inferred fallback if alternateName
        legal_name_val = None
        if "legalName" in node and isinstance(node["legalName"], str) and node["legalName"].strip():
            legal_name_val = cls._create_extracted_value(
                value=node["legalName"].strip(),
                source_url=source_url,
                supporting_text=f"{org_type}.legalName: {node['legalName'].strip()}",
                method=ExtractionMethod.STRUCTURED_JSON_LD,
                heuristic_score=0.95,
                is_directly_observed=True,
            )
        elif "alternateName" in node and isinstance(node["alternateName"], str) and node["alternateName"].strip():
            legal_name_val = cls._create_extracted_value(
                value=node["alternateName"].strip(),
                source_url=source_url,
                supporting_text=f"{org_type}.alternateName inferred as legal name: {node['alternateName'].strip()}",
                method=ExtractionMethod.DETERMINISTIC_HEURISTIC,
                heuristic_score=0.75,
                is_directly_observed=False,
            )

        # Extract sameAs links
        same_as_list: List[ExtractedValue[str]] = []
        raw_same_as = node.get("sameAs")
        if isinstance(raw_same_as, str) and raw_same_as.strip():
            same_as_list.append(
                cls._create_extracted_value(
                    value=raw_same_as.strip(),
                    source_url=source_url,
                    supporting_text=f"{org_type}.sameAs: {raw_same_as.strip()}",
                    method=ExtractionMethod.STRUCTURED_JSON_LD,
                    heuristic_score=0.95,
                )
            )
        elif isinstance(raw_same_as, list):
            for link in raw_same_as:
                if isinstance(link, str) and link.strip():
                    same_as_list.append(
                        cls._create_extracted_value(
                            value=link.strip(),
                            source_url=source_url,
                            supporting_text=f"{org_type}.sameAs: {link.strip()}",
                            method=ExtractionMethod.STRUCTURED_JSON_LD,
                            heuristic_score=0.95,
                        )
                    )

        # Extract logo URL
        logo_val = None
        raw_logo = node.get("logo")
        if isinstance(raw_logo, str) and raw_logo.strip():
            logo_val = cls._create_extracted_value(
                value=raw_logo.strip(),
                source_url=source_url,
                supporting_text=f"{org_type}.logo: {raw_logo.strip()}",
                method=ExtractionMethod.STRUCTURED_JSON_LD,
                heuristic_score=0.95,
            )
        elif isinstance(raw_logo, dict) and raw_logo.get("url"):
            logo_url = str(raw_logo["url"]).strip()
            logo_val = cls._create_extracted_value(
                value=logo_url,
                source_url=source_url,
                supporting_text=f"{org_type}.logo.url: {logo_url}",
                method=ExtractionMethod.STRUCTURED_JSON_LD,
                heuristic_score=0.95,
            )

        # Extract nested address if present
        address = None
        raw_address = node.get("address")
        if isinstance(raw_address, dict):
            address = cls._extract_postal_address(raw_address, source_url)

        return ExtractedOrganizationMetadata(
            name=make_val("name"),
            legal_name=legal_name_val,
            description=make_val("description"),
            url=make_val("url"),
            logo=logo_val,
            email=make_val("email"),
            telephone=make_val("telephone"),
            same_as=same_as_list,
            address=address,
            organization_type=org_type,
            evidence=evidence,
        )

    @classmethod
    def _extract_product(
        cls, node: Dict[str, Any], source_url: str
    ) -> Optional[ExtractedProductMetadata]:
        """Extracts Schema.org Product or Service from a node."""
        types = cls._normalize_type_string(node.get("@type"))
        matched_types = types.intersection(PRODUCT_TYPES)
        if not matched_types:
            return None

        name_raw = node.get("name")
        if not (name_raw and isinstance(name_raw, str) and name_raw.strip()):
            return None

        p_type = sorted(matched_types)[0].capitalize()
        name_clean = name_raw.strip()

        evidence = cls._create_evidence(
            source_url=source_url,
            supporting_text=f"JSON-LD {p_type} node: {str(node)[:300]}",
            method=ExtractionMethod.STRUCTURED_JSON_LD,
            heuristic_score=0.90,
            is_directly_observed=True,
        )
        name_val = cls._create_extracted_value(
            value=name_clean,
            source_url=source_url,
            supporting_text=f"{p_type}.name: {name_clean}",
            method=ExtractionMethod.STRUCTURED_JSON_LD,
            heuristic_score=0.90,
        )

        def make_val(key: str) -> Optional[ExtractedValue[str]]:
            raw = node.get(key)
            if raw and isinstance(raw, str) and raw.strip():
                return cls._create_extracted_value(
                    value=raw.strip(),
                    source_url=source_url,
                    supporting_text=f"{p_type}.{key}: {raw.strip()}",
                    method=ExtractionMethod.STRUCTURED_JSON_LD,
                    heuristic_score=0.90,
                )
            return None

        # Extract offers URL if present
        offers_url = None
        raw_offers = node.get("offers")
        if isinstance(raw_offers, dict) and raw_offers.get("url"):
            offers_url = cls._create_extracted_value(
                value=str(raw_offers["url"]).strip(),
                source_url=source_url,
                supporting_text=f"{p_type}.offers.url: {str(raw_offers['url']).strip()}",
                method=ExtractionMethod.STRUCTURED_JSON_LD,
                heuristic_score=0.90,
            )

        return ExtractedProductMetadata(
            name=name_val,
            description=make_val("description"),
            sku=make_val("sku"),
            category=make_val("category"),
            offers_url=offers_url,
            evidence=evidence,
        )

    @classmethod
    def extract_from_artifact(cls, artifact: PageArtifact) -> ExtractedMetadataResult:
        """
        Extracts structured Schema.org JSON-LD, Open Graph, and meta tags from a single PageArtifact.
        """
        result = ExtractedMetadataResult()
        source_url = artifact.final_url or artifact.requested_url

        # 1. Parse JSON-LD Blocks
        total_blocks = 0
        for block in artifact.json_ld_blocks:
            total_blocks += 1
            nodes = cls._flatten_nodes(block)
            for node in nodes:
                # Attempt Organization extraction
                org = cls._extract_organization(node, source_url)
                if org and org.name:
                    result.organizations.append(org)

                # Attempt Product extraction
                prod = cls._extract_product(node, source_url)
                if prod:
                    result.products.append(prod)

                # Attempt standalone PostalAddress extraction
                addr = cls._extract_postal_address(node, source_url)
                if addr and (addr.street_address or addr.address_locality or addr.raw_address):
                    result.addresses.append(addr)

        result.total_json_ld_blocks_parsed = total_blocks

        # 2. Extract Open Graph Metadata
        og_keys = (
            "og:site_name",
            "og:title",
            "og:description",
            "og:type",
            "og:url",
            "og:image",
        )
        for k in og_keys:
            val = artifact.meta_tags.get(k)
            if val:
                result.open_graph[k] = cls._create_extracted_value(
                    value=val,
                    source_url=source_url,
                    supporting_text=f'<meta property="{k}" content="{val}">',
                    method=ExtractionMethod.OPEN_GRAPH,
                    heuristic_score=0.85,
                )

        # 3. Extract Standard Meta Tags
        standard_keys = (
            "description",
            "author",
            "generator",
            "keywords",
            "application-name",
            "twitter:title",
            "twitter:description",
            "twitter:site",
        )
        for k in standard_keys:
            val = artifact.meta_tags.get(k)
            if val:
                result.standard_meta[k] = cls._create_extracted_value(
                    value=val,
                    source_url=source_url,
                    supporting_text=f'<meta name="{k}" content="{val}">',
                    method=ExtractionMethod.META_TAG,
                    heuristic_score=0.80,
                )

        # 4. Record Script Sources with Provenance
        for src in artifact.script_sources:
            result.script_sources.append(
                cls._create_extracted_value(
                    value=src,
                    source_url=source_url,
                    supporting_text=f'<script src="{src}">',
                    method=ExtractionMethod.SCRIPT_SIGNATURE,
                    heuristic_score=0.90,
                )
            )

        return result

    @classmethod
    def extract_from_artifacts(
        cls, artifacts: List[PageArtifact]
    ) -> ExtractedMetadataResult:
        """
        Aggregates and deduplicates metadata across multiple PageArtifacts
        representing a complete company crawl.
        """
        combined = ExtractedMetadataResult()
        seen_org_names: Set[str] = set()
        seen_prod_names: Set[str] = set()
        seen_script_urls: Set[str] = set()

        for art in artifacts:
            single = cls.extract_from_artifact(art)
            combined.total_json_ld_blocks_parsed += single.total_json_ld_blocks_parsed

            # Merge Organizations without duplicates
            for org in single.organizations:
                if org.name:
                    norm_name = org.name.value.lower()
                    if norm_name not in seen_org_names:
                        seen_org_names.add(norm_name)
                        combined.organizations.append(org)

            # Merge Products without duplicates
            for prod in single.products:
                norm_prod = prod.name.value.lower()
                if norm_prod not in seen_prod_names:
                    seen_prod_names.add(norm_prod)
                    combined.products.append(prod)

            # Merge Postal Addresses
            for addr in single.addresses:
                combined.addresses.append(addr)

            # Merge Open Graph (homepage values take priority if already present)
            for k, val in single.open_graph.items():
                if k not in combined.open_graph or art.page_type == "homepage":
                    combined.open_graph[k] = val

            # Merge Standard Meta (homepage values take priority)
            for k, val in single.standard_meta.items():
                if k not in combined.standard_meta or art.page_type == "homepage":
                    combined.standard_meta[k] = val

            # Merge Script Sources
            for script_val in single.script_sources:
                if script_val.value not in seen_script_urls:
                    seen_script_urls.add(script_val.value)
                    combined.script_sources.append(script_val)

        return combined

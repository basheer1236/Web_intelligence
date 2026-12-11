"""
app/intelligence/extractors/offering_extractor.py
Deterministic commercial offering extraction engine (Milestone 4.4 Anchor B & C Hardened).
Extracts products, services, solutions, and unclassified offerings from in-memory PageArtifacts.
Implements finite-state grammar, quoted list boundary protection, context-aware classification precedence,
Schema.org brand/manufacturer ownership validation, and strict negative ownership exclusions.
"""

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from app.intelligence.extractors.legal_name_normalizer import normalize_legal_name
from app.intelligence.models import (
    BaseExtractedOffering,
    EvidenceTuple,
    ExtractedProduct,
    ExtractedService,
    ExtractedSolution,
    ExtractedUnclassifiedOffering,
    ExtractionMethod,
    OfferingOwnership,
    OfferingType,
    PageArtifact,
)

logger = logging.getLogger(__name__)

# ============================================================================
# VOCABULARY & REGEX RULES FOR FINITE-STATE ANCHOR B GRAMMAR
# ============================================================================

# Manufacturing / Engineering Verbs
MFG_VERBS_ACTIVE = frozenset({
    "manufacture", "manufactures", "manufactured",
    "engineer", "engineers", "engineered",
    "develop", "develops", "developed",
    "fabricate", "fabricates", "fabricated",
    "build", "builds", "built",
    "produce", "produces", "produced",
})

# Reseller / Distribution Verbs
RESELLER_VERBS = frozenset({
    "distribute", "distributes", "distributed",
    "resell", "resells", "resold",
    "supply", "supplies", "supplied",
    "stock", "stocks", "stocked",
    "retail", "retails", "retailed",
})

# Action verbs that must NEVER be classified as offering names
ACTION_VERBS_STOPWORDS = frozenset({
    "manage", "support", "distribute", "create", "deliver", "maintain",
    "operate", "provide", "improve", "enhance", "optimize", "accelerate",
    "maximize", "streamline", "enable", "empower", "transform", "connect",
    "integrate", "innovate", "serve", "protect", "secure", "ensure",
    "help", "offer", "use", "make", "work", "find",
})

# Generic words that cannot stand alone as an offering name
GENERIC_STOPWORDS = frozenset({
    "solutions", "products", "services", "offerings", "technologies",
    "capabilities", "items", "systems", "tools", "features", "options",
    "equipment", "hardware", "software", "portfolio", "selection",
})

# Generic company name stems that cannot establish proprietary ownership alone
GENERIC_COMPANY_STEMS = frozenset({
    "group", "holding", "holdings", "technologies", "international",
    "industries", "solutions", "enterprises", "company", "corporation",
    "services", "systems", "products", "global", "ventures",
})

# Service classification keywords
SERVICE_KEYWORDS = frozenset({
    "consulting", "consultancy", "maintenance", "advisory", "training",
    "support", "inspection", "audit", "installation", "repair", "managed",
    "sla", "professional services", "custom engineering", "field service",
    "implementation services",
})

# Solution classification keywords
SOLUTION_KEYWORDS = frozenset({
    "solution", "solutions", "suite", "architecture", "ecosystem",
    "framework", "end-to-end", "enterprise suite",
})

# SaaS / Pricing cues for Product classification
SAAS_PRICING_CUES = frozenset({
    "subscription", "saas", "pricing", "monthly", "annual plan", "per user",
    "freemium", "license", "tier", "free trial", "billed annually", "per month",
})

# Disallowed page types for corporate offering extraction
DISALLOWED_PAGE_TYPES = frozenset({
    "news", "blog", "press", "events", "careers", "jobs", "privacy", "terms"
})

# Navigation, CTA, and UI boilerplate phrases that must NEVER become offerings
NAV_AND_UI_STOPWORDS = frozenset({
    "home", "about", "about us", "company", "contact", "contact us", "get in touch",
    "read more", "learn more", "view more", "view all", "see more", "explore",
    "privacy policy", "terms", "terms of use", "terms and conditions", "cookie policy",
    "menu", "search", "login", "sign in", "sign up", "register", "cart", "checkout",
    "download", "downloads", "brochure", "gallery", "blog", "news", "events",
    "careers", "faq", "faqs", "sitemap", "copyright", "all rights reserved",
    "get quote", "request quote", "enquire now", "inquiry", "follow us",
    "skip to content", "skip to main content", "back to top", "our products",
    "our services", "our solutions", "all products", "all services",
    "featured products", "key features", "why choose us", "testimonials", "clients",
})

OFFERING_SECTION_HEADERS = frozenset({
    "our products", "products", "product range", "product catalog", "featured products",
    "our services", "services", "service offerings",
    "our solutions", "solutions", "industry solutions",
})

# Regex to split text into clean sentences
SENTENCE_SPLIT_REGEX = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])")


class OfferingExtractor:
    """
    Deterministic offering extraction engine implementing Milestone 4.4 Anchor B.
    Extracts, categorizes, and bounds commercial products, services, solutions,
    and unclassified offerings from crawled PageArtifacts without LLM dependencies.
    """

    @classmethod
    def extract_from_artifact(
        cls,
        artifact: PageArtifact,
        master_exhibitor_name: Optional[str] = None,
    ) -> List[BaseExtractedOffering]:
        """Extracts offerings from a single PageArtifact."""
        return cls.extract_from_artifacts([artifact], master_exhibitor_name=master_exhibitor_name)

    @classmethod
    def extract_from_artifacts(
        cls,
        artifacts: List[PageArtifact],
        master_exhibitor_name: Optional[str] = None,
    ) -> List[BaseExtractedOffering]:
        """
        Extracts, deduplicates, corroborates, and scores commercial offerings across
        a set of crawled PageArtifacts.
        """
        master_stem = normalize_legal_name(master_exhibitor_name or "")
        raw_candidates: List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]] = []

        # Track occurrence across URLs for cross-page boilerplate detection
        url_distribution: Dict[str, Set[str]] = {}

        # Sort artifacts so product/service/solution pages are processed before general pages
        def _page_priority(art: PageArtifact) -> int:
            pt = (getattr(art, "page_type", "") or "").lower()
            url = (art.final_url or art.requested_url or "").lower()
            if pt in ("product", "products", "service", "services", "solutions") or any(
                seg in url for seg in ("/product", "/service", "/solution", "/catalog", "/equipment")
            ):
                return 0
            if pt == "home":
                return 1
            return 2

        # 1. First pass: extract raw candidates from all eligible artifacts
        for artifact in sorted(artifacts, key=_page_priority):
            page_type = getattr(artifact, "page_type", "").lower()
            if page_type in DISALLOWED_PAGE_TYPES:
                continue

            source_url = artifact.final_url or artifact.requested_url
            cls._extract_from_json_ld(artifact, source_url, master_stem, raw_candidates, url_distribution)
            cls._extract_from_clean_text(artifact, source_url, master_stem, raw_candidates, url_distribution)
            cls._extract_from_headings_and_lists(artifact, source_url, raw_candidates, url_distribution)

        # 2. Second pass: group by canonical offering name and consolidate evidence
        consolidated = cls._consolidate_offerings(raw_candidates, url_distribution)

        return consolidated

    # ========================================================================
    # PRIVATE EXTRACTION METHODS: SCHEMA.ORG JSON-LD (M-01)
    # ========================================================================

    @classmethod
    def _extract_from_json_ld(
        cls,
        artifact: PageArtifact,
        source_url: str,
        master_stem: str,
        candidates: List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]],
        url_dist: Dict[str, Set[str]],
    ) -> None:
        """
        Extracts declared Product and Service nodes from Schema.org JSON-LD blocks.
        Hardened against third-party attribution: validates brand, manufacturer,
        and parent organization context rather than defaulting to PROPRIETARY.
        """
        for block in getattr(artifact, "json_ld_blocks", []):
            if not isinstance(block, dict):
                continue

            nodes = block.get("@graph", [block]) if "@graph" in block else [block]

            # Check if there is a parent organization node in this block matching master_stem
            has_parent_org_match = False
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                node_type = str(node.get("@type", "")).lower()
                if any(t in node_type for t in ("organization", "corporation", "localbusiness")):
                    org_name = node.get("name") or node.get("legalName")
                    if org_name and normalize_legal_name(str(org_name)) == master_stem:
                        has_parent_org_match = True
                        break

            for node in nodes:
                if not isinstance(node, dict):
                    continue

                raw_type = node.get("@type", "")
                types = [raw_type.lower()] if isinstance(raw_type, str) else [t.lower() for t in raw_type if isinstance(t, str)]

                is_product = any(t in ("product", "individualproduct", "productmodel", "softwareapplication") for t in types)
                is_service = any(t in ("service", "professionalservice", "financialservice") for t in types)

                if not (is_product or is_service):
                    continue

                name = node.get("name")
                if not name or not isinstance(name, str) or len(name.strip()) < 2:
                    continue

                clean_name = cls._clean_candidate_name(name)
                if not clean_name:
                    continue

                description = node.get("description")
                sku = str(node.get("sku", "")).strip() or None

                # Extract declared brand and manufacturer
                brand_name = cls._get_name_from_nested(node.get("brand"))
                mfg_name = cls._get_name_from_nested(node.get("manufacturer"))

                brand_stem = normalize_legal_name(brand_name) if brand_name else None
                mfg_stem = normalize_legal_name(mfg_name) if mfg_name else None

                # Ownership Determination based on available evidence (M-01 / A-03)
                ownership: OfferingOwnership
                heuristic_score: float

                if brand_stem and mfg_stem:
                    # Both present: check consistency
                    if brand_stem == master_stem and mfg_stem == master_stem:
                        if cls._is_generic_or_weak_stem(brand_stem) or cls._is_generic_or_weak_stem(mfg_stem):
                            ownership = OfferingOwnership.AMBIGUOUS_OWNERSHIP
                            heuristic_score = 0.40
                        else:
                            ownership = OfferingOwnership.PROPRIETARY
                            heuristic_score = 0.85
                    elif brand_stem != master_stem and mfg_stem != master_stem:
                        # Reseller selling third-party product
                        ownership = OfferingOwnership.RESELLER_CATALOG
                        heuristic_score = 0.50
                    else:
                        # Conflicting brand and manufacturer (e.g. Acme brand manufactured by Foxconn)
                        ownership = OfferingOwnership.RESELLER_CATALOG
                        heuristic_score = 0.50
                elif brand_stem:
                    if brand_stem == master_stem:
                        if cls._is_generic_or_weak_stem(brand_stem):
                            ownership = OfferingOwnership.AMBIGUOUS_OWNERSHIP
                            heuristic_score = 0.40
                        else:
                            ownership = OfferingOwnership.PROPRIETARY
                            heuristic_score = 0.85
                    else:
                        ownership = OfferingOwnership.RESELLER_CATALOG
                        heuristic_score = 0.50
                elif mfg_stem:
                    if mfg_stem == master_stem:
                        if cls._is_generic_or_weak_stem(mfg_stem):
                            ownership = OfferingOwnership.AMBIGUOUS_OWNERSHIP
                            heuristic_score = 0.40
                        else:
                            ownership = OfferingOwnership.PROPRIETARY
                            heuristic_score = 0.85
                    else:
                        ownership = OfferingOwnership.THIRD_PARTY
                        heuristic_score = 0.50
                else:
                    # Neither brand nor manufacturer declared
                    if has_parent_org_match and not cls._is_generic_or_weak_stem(master_stem):
                        ownership = OfferingOwnership.PROPRIETARY
                        heuristic_score = 0.80
                    else:
                        # Fail closed when ownership evidence is completely missing
                        ownership = OfferingOwnership.AMBIGUOUS_OWNERSHIP
                        heuristic_score = 0.40

                offering_type = OfferingType.SERVICE if is_service else OfferingType.PRODUCT

                evidence = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"Schema.org @type: {types[0]}, name: {clean_name}" + (f", brand: {brand_name}" if brand_name else ""),
                    extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                    heuristic_score=heuristic_score,
                    is_directly_observed=True,
                )

                candidates.append((clean_name, offering_type, ownership, description, sku, evidence))
                url_dist.setdefault(clean_name.casefold(), set()).add(source_url)

    @classmethod
    def _get_name_from_nested(cls, val: Any) -> Optional[str]:
        """Extracts text name from string or Schema.org entity dict/list."""
        if isinstance(val, str):
            return val.strip() or None
        if isinstance(val, dict):
            name = val.get("name") or val.get("legalName")
            return str(name).strip() if name else None
        if isinstance(val, list) and val:
            return cls._get_name_from_nested(val[0])
        return None

    @classmethod
    def _is_generic_or_weak_stem(cls, stem: Optional[str]) -> bool:
        """Determines if a normalized company/brand stem is too weak, short, or generic to prove ownership alone."""
        if not stem:
            return True
        if len(stem) <= 3:
            return True
        if stem in GENERIC_COMPANY_STEMS:
            return True
        tokens = set(stem.split())
        if tokens and tokens.issubset(GENERIC_COMPANY_STEMS):
            return True
        return False

    # ========================================================================
    # PRIVATE EXTRACTION METHODS: CLEAN TEXT & GRAMMAR (ANCHOR B)
    # ========================================================================

    @classmethod
    def _extract_from_clean_text(
        cls,
        artifact: PageArtifact,
        source_url: str,
        master_stem: str,
        candidates: List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]],
        url_dist: Dict[str, Set[str]],
    ) -> None:
        """Extracts offerings from clean body text using finite-state grammar."""
        text = getattr(artifact, "clean_body_text", "")
        if not text or len(text.strip()) < 20:
            return

        sentences = SENTENCE_SPLIT_REGEX.split(text)
        for sentence in sentences:
            cleaned_sentence = sentence.strip()
            if not cleaned_sentence or len(cleaned_sentence) < 10 or len(cleaned_sentence) > 500:
                continue

            # Strip introductory competitor comparisons (A-02):
            # e.g., "Unlike Siemens, we manufacture the Titan-500 in Munich." -> "we manufacture the Titan-500 in Munich."
            cleaned_sentence = re.sub(
                r"^(?:unlike|compared\s+to|better\s+than|versus|vs\.?)\s+[A-Za-z0-9\s\-]+?,\s*",
                "",
                cleaned_sentence,
                flags=re.IGNORECASE,
            ).strip()

            # Strip trailing competitor comparisons:
            # e.g., "We manufacture the Titan-500, unlike Siemens." -> "We manufacture the Titan-500."
            cleaned_sentence = re.sub(
                r",\s*(?:unlike|compared\s+to|better\s+than|versus|vs\.?)\s+[A-Za-z0-9\s\-]+(?:\.|\;|\!|\?|$)",
                ".",
                cleaned_sentence,
                flags=re.IGNORECASE,
            ).strip()

            # Strip trailing partner integration clauses:
            # e.g., "We manufacture the Titan-500 which integrates with Salesforce." -> "We manufacture the Titan-500."
            cleaned_sentence = re.sub(
                r"(?:,?\s*which\s+integrates\s+with|,\s*compatible\s+with|,\s*integrating\s+with)\s+[A-Za-z0-9\s\-.,]+(?:\.|\;|\!|\?|$)",
                ".",
                cleaned_sentence,
                flags=re.IGNORECASE,
            ).strip()

            # Check explicit negative exclusion triggers (L-02 / A-02)
            # 1. Competitor comparisons that remain embedded/ambiguous must fail closed
            if re.search(r"\b(?:unlike|compared\s+to|better\s+than|versus|vs\.?)\s+[A-Za-z0-9\s\-]+", cleaned_sentence, re.IGNORECASE):
                continue

            # 2. Customer case studies (client's products, not company's)
            if re.search(r"\b(?:our\s+client|our\s+customer|case\s+study)\s+[A-Za-z0-9\s\-]+?\s+(?:manufactures|develops|uses|deployed)", cleaned_sentence, re.IGNORECASE):
                continue

            # 3. Pure partner integration statements
            if re.search(r"\b(?:integrates\s+with|compatible\s+with|supported\s+on|certified\s+for|partnered\s+with|runs\s+on)\s+", cleaned_sentence, re.IGNORECASE):
                continue

            # Check Pattern 1 & Compound Predicate: Active Mfg + Reseller Split
            cls._match_active_and_compound_predicates(cleaned_sentence, source_url, master_stem, text, candidates, url_dist)

            # Check Pattern 2: "Our [products|offerings|solutions] include [List]"
            cls._match_inclusion_lists(cleaned_sentence, source_url, text, candidates, url_dist)

            # Check Pattern 3: Passive Attributive "X is manufactured by Us/Company"
            cls._match_passive_attributive(cleaned_sentence, source_url, master_stem, text, candidates, url_dist)

    @classmethod
    def _match_active_and_compound_predicates(
        cls,
        sentence: str,
        source_url: str,
        master_stem: str,
        full_page_text: str,
        candidates: List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]],
        url_dist: Dict[str, Set[str]],
    ) -> None:
        """Finite-state matcher for active manufacturing statements and compound predicates."""
        subj_match = re.match(
            r"^(?:(?:at\s+our\s+[a-zA-Z\s\-]+?,\s*)?(?P<subj>we\s+proudly|we|our\s+team|our\s+company|[A-Za-z0-9\s\-.,]{2,60}))\s+(?P<verb>[a-z]+)\s+(?P<rest>.+)$",
            sentence,
            re.IGNORECASE,
        )
        if not subj_match:
            return

        raw_subj = subj_match.group("subj").strip()
        first_verb = subj_match.group("verb").lower()
        rest = subj_match.group("rest").strip()

        is_first_person = raw_subj.lower() in ("we", "we proudly", "our team", "our company")
        if not is_first_person:
            subj_stem = normalize_legal_name(raw_subj)
            if not master_stem or subj_stem != master_stem:
                return

        if first_verb not in MFG_VERBS_ACTIVE:
            return

        # Check for Compound Disjoint Predicate: "... and [reseller_verb] [rest2]"
        compound_split = re.split(r"\s+and\s+(?=" + "|".join(RESELLER_VERBS) + r"\b)", rest, maxsplit=1, flags=re.IGNORECASE)

        if len(compound_split) == 2:
            mfg_part = compound_split[0].strip()
            reseller_part = compound_split[1].strip()

            # Process manufacturing part (Proprietary)
            for item, off_type in cls._extract_and_classify(mfg_part, full_page_text):
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=sentence[:1500],
                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                    heuristic_score=0.85,
                    is_directly_observed=True,
                )
                candidates.append((item, off_type, OfferingOwnership.PROPRIETARY, None, None, ev))
                url_dist.setdefault(item.casefold(), set()).add(source_url)

            # Process reseller part (Reseller Catalog)
            reseller_match = re.match(r"^(?P<rverb>[a-z]+)\s+(?P<robj>.+)$", reseller_part, re.IGNORECASE)
            if reseller_match:
                robj = reseller_match.group("robj").strip()
                for item, off_type in cls._extract_and_classify(robj, full_page_text):
                    ev = EvidenceTuple(
                        source_url=source_url,
                        supporting_text=sentence[:1500],
                        extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                        heuristic_score=0.50,
                        is_directly_observed=True,
                    )
                    candidates.append((item, off_type, OfferingOwnership.RESELLER_CATALOG, None, None, ev))
                    url_dist.setdefault(item.casefold(), set()).add(source_url)
            return

        if re.search(r"\b(?:while|whereas|although|however|but)\b", rest, re.IGNORECASE):
            return

        for item, off_type in cls._extract_and_classify(rest, full_page_text):
            ev = EvidenceTuple(
                source_url=source_url,
                supporting_text=sentence[:1500],
                extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                heuristic_score=0.85,
                is_directly_observed=True,
            )
            candidates.append((item, off_type, OfferingOwnership.PROPRIETARY, None, None, ev))
            url_dist.setdefault(item.casefold(), set()).add(source_url)

    @classmethod
    def _match_inclusion_lists(
        cls,
        sentence: str,
        source_url: str,
        full_page_text: str,
        candidates: List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]],
        url_dist: Dict[str, Set[str]],
    ) -> None:
        """Matches: 'Our [products|offerings|solutions|services] include [List]' and 'We [offer|provide|supply|specialize in] [List]'."""
        inc_match = re.match(
            r"^(?:(?:our|the\s+company['’]s)\s+(?:range\s+of\s+)?(?:products|offerings|solutions|services|portfolio)\s+includes?|we\s+(?:also\s+)?(?:offer|provide|supply|specialize\s+in))\s+(?P<items>[^\.\;\!\?]+)(?:\.|\;|\!|\?|$)",
            sentence,
            re.IGNORECASE,
        )
        if not inc_match:
            return

        items_part = inc_match.group("items").strip()
        for item, off_type in cls._extract_and_classify(items_part, full_page_text):
            ev = EvidenceTuple(
                source_url=source_url,
                supporting_text=sentence[:1500],
                extraction_method=ExtractionMethod.DOM_MARKER,
                heuristic_score=0.75,
                is_directly_observed=True,
            )
            candidates.append((item, off_type, OfferingOwnership.PROPRIETARY, None, None, ev))
            url_dist.setdefault(item.casefold(), set()).add(source_url)

    @classmethod
    def _match_passive_attributive(
        cls,
        sentence: str,
        source_url: str,
        master_stem: str,
        full_page_text: str,
        candidates: List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]],
        url_dist: Dict[str, Set[str]],
    ) -> None:
        """
        Matches: "[Offering] is [manufactured|engineered|developed] by [Us|Company]".
        Revisited passive ownership safeguards: generic or short stems cannot confer proprietary ownership.
        """
        passive_match = re.match(
            r"^(?:the\s+)?(?P<item>[A-Za-z0-9\"'][A-Za-z0-9\s\-.,\"']+?)\s+(?:is|are)\s+(?P<verb>"
            + "|".join(MFG_VERBS_ACTIVE)
            + r")\s+by\s+(?P<agent>us|our\s+team|our\s+company|[A-Za-z0-9\s\-,]{2,60})(?:\.|\;|\!|\?|$)",
            sentence,
            re.IGNORECASE,
        )
        if not passive_match:
            return

        raw_item = passive_match.group("item").strip()
        raw_agent = passive_match.group("agent").strip().rstrip(".!?;,")
        # Strip trailing location phrases from passive agent: "our team in Detroit" -> "our team"
        raw_agent = re.sub(r"\s+(?:in|at)\s+[A-Za-z0-9\s\-]+$", "", raw_agent, flags=re.IGNORECASE).strip()

        is_first_person = raw_agent.lower() in ("us", "our team", "our company", "our engineers")
        ownership = OfferingOwnership.AMBIGUOUS_OWNERSHIP
        score = 0.40

        if is_first_person:
            ownership = OfferingOwnership.PROPRIETARY
            score = 0.85
        else:
            agent_stem = normalize_legal_name(raw_agent)
            # Safeguard against weak, short, or generic name matching
            if cls._is_generic_or_weak_stem(agent_stem):
                # Generic or short stem fails closed to AMBIGUOUS_OWNERSHIP
                ownership = OfferingOwnership.AMBIGUOUS_OWNERSHIP
                score = 0.40
            elif agent_stem != master_stem:
                # Named third party
                ownership = OfferingOwnership.THIRD_PARTY
                score = 0.45
            else:
                # Non-generic, verified match to master exhibitor stem
                ownership = OfferingOwnership.PROPRIETARY
                score = 0.85

        for item, off_type in cls._extract_and_classify(raw_item, full_page_text):
            ev = EvidenceTuple(
                source_url=source_url,
                supporting_text=sentence[:1500],
                extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                heuristic_score=score,
                is_directly_observed=True,
            )
            candidates.append((item, off_type, ownership, None, None, ev))
            url_dist.setdefault(item.casefold(), set()).add(source_url)

    # ========================================================================
    # CONTEXT-AWARE CLASSIFICATION & TOKEN EXTRACTION (M-02, L-01)
    # ========================================================================

    @classmethod
    def _extract_and_classify(cls, text_block: str, full_page_text: str) -> List[Tuple[str, OfferingType]]:
        """Parses offering tokens, handles bundle splitting, and applies classification precedence."""
        raw_tokens = cls._extract_offering_tokens(text_block)
        results: List[Tuple[str, OfferingType]] = []

        for token in raw_tokens:
            # Check for mixed product and service bundles: "X with Y implementation services"
            bundle_match = re.match(
                r"^(?P<prod>.+?)\s+(?:with|plus|and)\s+(?P<srv>[A-Za-z0-9\s\-]+?\s+(?:implementation|consulting|maintenance|advisory)\s+services?)$",
                token,
                re.IGNORECASE,
            )
            if bundle_match:
                prod_part = cls._clean_candidate_name(bundle_match.group("prod"))
                srv_part = cls._clean_candidate_name(bundle_match.group("srv"))
                if prod_part:
                    results.append((prod_part, OfferingType.PRODUCT))
                if srv_part:
                    results.append((srv_part, OfferingType.SERVICE))
                continue

            off_type = cls._infer_offering_type_context(token, full_page_text)
            results.append((token, off_type))

        return results

    @classmethod
    def _extract_offering_tokens(cls, text_block: str) -> List[str]:
        """
        Parses single items and coordinated lists (2 to 8 items).
        Hardened (L-01): Protects internal commas inside quotes and handles
        unquoted 2-item coordination with specifications ('Acme Pro, 100W Edition and Acme Pro, 200W Edition').
        """
        cleaned = text_block.strip().rstrip(".!?;,")
        if not cleaned:
            return []

        # Strip trailing facility phrases
        cleaned = re.sub(
            r"\s+at\s+our\s+[a-zA-Z\s\-]+(?:\s+(?:facility|plant|factory|lab|headquarters|foundry|shop))\b.*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()

        # Strip trailing geographic phrases
        geo_match = re.search(r"\s+(?:in|from)\s+(?:our\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*$", cleaned)
        if geo_match:
            cleaned = cleaned[: geo_match.start()].strip()

        # Strip purpose context phrases
        purpose_match = re.search(r"\s+for\s+(?:enterprises|business|automation|commercial\s+use|industrial\s+use|global\s+clients)$", cleaned, re.IGNORECASE)
        if purpose_match:
            cleaned = cleaned[: purpose_match.start()].strip()

        # Check for unquoted 2-item coordination with specs: "Acme Pro, 100W Edition and Acme Pro, 200W Edition"
        unquoted_spec_match = re.match(
            r"^(?P<i1>[A-Za-z0-9\s\-]+,\s+[A-Za-z0-9\s\-]+?)\s+and\s+(?P<i2>[A-Za-z0-9\s\-]+,\s+[A-Za-z0-9\s\-]+?)$",
            cleaned,
            re.IGNORECASE,
        )
        if unquoted_spec_match:
            c1 = cls._clean_candidate_name(unquoted_spec_match.group("i1"))
            c2 = cls._clean_candidate_name(unquoted_spec_match.group("i2"))
            items = [c for c in (c1, c2) if c]
            if len(items) == 2:
                return items

        # Protect commas inside quotation marks: "Item, with comma"
        def _protect_quotes(m: re.Match) -> str:
            content = m.group(1) if m.group(1) is not None else m.group(2)
            return f'"{content.replace(",", chr(1))}"'

        protected = re.sub(r'"([^"]*)"|\'([^\']*)\'', _protect_quotes, cleaned)

        # Split coordinated lists on comma and 'and'
        raw_items: List[str] = []
        if "," in protected or re.search(r"\s+and\s+", protected):
            normalized_list_text = re.sub(r",?\s+and\s+", ", ", protected)
            split_tokens = [t.strip() for t in normalized_list_text.split(",") if t.strip()]

            if len(split_tokens) > 8:
                return []

            for token in split_tokens:
                unprotected_token = token.replace(chr(1), ",").strip("\"'")
                cand = cls._clean_candidate_name(unprotected_token)
                if cand:
                    raw_items.append(cand)
            return raw_items

        # Check for multi-word technical names with internal preposition: "Sensor with Modbus Interface"
        if re.match(r"^[A-Z0-9][A-Za-z0-9\s\-]+?\s+(?:with|for)\s+[A-Z0-9][A-Za-z0-9\s\-]+$", cleaned):
            cand = cls._clean_candidate_name(cleaned)
            return [cand] if cand else []

        cand = cls._clean_candidate_name(cleaned)
        return [cand] if cand else []

    @classmethod
    def _clean_candidate_name(cls, raw: str) -> Optional[str]:
        """Validates and bounds an offering name string."""
        if not raw:
            return None

        cleaned = re.sub(r"^(?:the|our|a|an)\s+", "", raw.strip(), flags=re.IGNORECASE).strip()
        cleaned = cleaned.rstrip(".!?;,").strip("\"'")

        if len(cleaned) < 2 or len(cleaned) > 60:
            return None

        if not cleaned[0].isalnum():
            return None

        first_word = cleaned.split()[0].lower()
        if first_word in ACTION_VERBS_STOPWORDS and len(cleaned.split()) == 1:
            return None

        if cleaned.lower() in GENERIC_STOPWORDS or cleaned.lower() in NAV_AND_UI_STOPWORDS:
            return None

        if "@" in cleaned or cleaned.lower().startswith(("http://", "https://", "www.", "tel:", "mailto:")):
            return None

        return cleaned

    @classmethod
    def _extract_from_headings_and_lists(
        cls,
        artifact: PageArtifact,
        source_url: str,
        candidates: List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]],
        url_dist: Dict[str, Set[str]],
    ) -> None:
        """
        Extracts commercial offerings from HTML headings (h1-h3) and bulleted/numbered lists
        on product/service pages or inside explicit product/service/solution sections.
        """
        page_type = (getattr(artifact, "page_type", "") or "").lower()
        low_url = source_url.lower()
        is_offering_page = page_type in ("product", "products", "service", "services", "solutions") or any(
            seg in low_url for seg in ("/product", "/service", "/solution", "/catalog", "/equipment")
        )

        headings = getattr(artifact, "headings", []) or []
        full_text = getattr(artifact, "clean_body_text", "") or ""
        in_offering_section = is_offering_page
        extracted_count = 0

        for h in headings:
            if extracted_count >= 20:
                break
            raw_h = re.sub(r"\s+", " ", str(h or "")).strip()
            low_h = raw_h.lower()
            if low_h in OFFERING_SECTION_HEADERS:
                in_offering_section = True
                continue
            if not in_offering_section:
                continue
            if len(raw_h.split()) > 7:
                continue
            cand = cls._clean_candidate_name(raw_h)
            if not cand:
                continue
            off_type = cls._infer_offering_type_context(cand, full_text)
            if page_type in ("service", "services") and off_type == OfferingType.PRODUCT:
                off_type = OfferingType.SERVICE
            ev = EvidenceTuple(
                source_url=source_url,
                supporting_text=f"Heading: {cand}",
                extraction_method=ExtractionMethod.DOM_MARKER,
                heuristic_score=0.72 if is_offering_page else 0.62,
                is_directly_observed=True,
            )
            candidates.append((cand, off_type, OfferingOwnership.AMBIGUOUS_OWNERSHIP, None, None, ev))
            url_dist.setdefault(cand.casefold(), set()).add(source_url)
            extracted_count += 1

        # Extract bounded bulleted/numbered list items on offering pages or after offering section headers
        if full_text and (is_offering_page or any(hdr in full_text.lower() for hdr in OFFERING_SECTION_HEADERS)):
            section_active = is_offering_page
            list_count = 0
            for line in full_text.splitlines():
                if list_count >= 20:
                    break
                stripped = line.strip()
                low_line = stripped.lower().rstrip(":")
                if low_line in OFFERING_SECTION_HEADERS:
                    section_active = True
                    continue
                if not section_active:
                    continue
                m = re.match(r"^(?:[-•*]|\d+[.)])\s+(.+)$", stripped)
                if not m:
                    continue
                item_text = m.group(1).strip()
                if len(item_text.split()) > 7:
                    continue
                cand = cls._clean_candidate_name(item_text)
                if not cand:
                    continue
                off_type = cls._infer_offering_type_context(cand, full_text)
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"List item: {cand}",
                    extraction_method=ExtractionMethod.DOM_MARKER,
                    heuristic_score=0.70 if is_offering_page else 0.60,
                    is_directly_observed=True,
                )
                candidates.append((cand, off_type, OfferingOwnership.AMBIGUOUS_OWNERSHIP, None, None, ev))
                url_dist.setdefault(cand.casefold(), set()).add(source_url)
                list_count += 1

    @classmethod
    def _infer_offering_type_context(cls, name: str, full_page_text: str) -> OfferingType:
        """
        Classifies an offering using approved precedence (M-02 / A-01):
        1. Consulting/professional assistance -> SERVICE (takes precedence unless name itself is explicit SaaS)
        2. SaaS with pricing/subscription cues (offering-specific name or localized context) -> PRODUCT
        3. Vertical-specific business use cases -> SOLUTION
        4. Ambiguous platform descriptions without offering-specific SaaS proof -> UNCLASSIFIED
        5. Default hardware / equipment / product -> PRODUCT
        """
        low_name = name.lower()

        # Explicit name keywords
        has_saas_name = any(re.search(r"\b" + re.escape(kw) + r"\b", low_name) for kw in SAAS_PRICING_CUES)
        has_service_kw = any(re.search(r"\b" + re.escape(kw) + r"\b", low_name) for kw in SERVICE_KEYWORDS)
        is_software_or_platform = any(k in low_name for k in ("platform", "cloud", "software", "portal", "app", "suite", "tool"))

        # Localized SaaS / Pricing evidence: must appear in a localized window near this specific offering mention
        has_saas_local = False
        if is_software_or_platform and full_page_text:
            for m in re.finditer(re.escape(name), full_page_text, re.IGNORECASE):
                start = max(0, m.start() - 200)
                end = min(len(full_page_text), m.end() + 200)
                local_window = full_page_text[start:end].lower()
                if any(re.search(r"\b" + re.escape(kw) + r"\b", local_window) for kw in ("pricing", "per month", "subscription", "billed annually", "free trial", "/mo", "per user")):
                    has_saas_local = True
                    break

        # 1. Consulting and Professional Services (takes precedence unless name itself is explicit SaaS)
        if has_service_kw and not has_saas_name:
            return OfferingType.SERVICE

        # 2. SaaS with pricing/subscription cues (offering-specific name or localized context) -> PRODUCT
        if has_saas_name or has_saas_local:
            return OfferingType.PRODUCT

        # 3. Vertical-Specific Business Use Cases -> SOLUTION
        if re.search(r"\b(?:solution|solutions|suite|telemetry|system)\s+for\s+[a-z]+", low_name) or any(re.search(r"\b" + re.escape(kw) + r"\b", low_name) for kw in SOLUTION_KEYWORDS):
            return OfferingType.SOLUTION

        # 4. Ambiguous platform descriptions without offering-specific SaaS proof -> UNCLASSIFIED
        if any(k in low_name for k in ("platform", "architecture", "framework", "ecosystem")):
            return OfferingType.UNCLASSIFIED

        # 5. Default hardware / equipment / product
        return OfferingType.PRODUCT

    # ========================================================================
    # CONSOLIDATION & SCORING
    # ========================================================================

    @classmethod
    def _consolidate_offerings(
        cls,
        raw_candidates: List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]],
        url_dist: Dict[str, Set[str]],
    ) -> List[BaseExtractedOffering]:
        """Consolidates raw candidates by canonical offering name."""
        grouped: Dict[str, List[Tuple[str, OfferingType, OfferingOwnership, Optional[str], Optional[str], EvidenceTuple]]] = {}
        for name, off_type, ownership, desc, sku, ev in raw_candidates:
            key = name.casefold()
            grouped.setdefault(key, []).append((name, off_type, ownership, desc, sku, ev))

        consolidated: List[BaseExtractedOffering] = []

        for key, candidate_list in grouped.items():
            canonical_name = candidate_list[0][0]
            for item in candidate_list:
                if any(c.isupper() for c in item[0]):
                    canonical_name = item[0]
                    break

            seen_evidence_keys: Set[Tuple[str, str, ExtractionMethod]] = set()
            unique_evidence: List[EvidenceTuple] = []
            source_pages: Set[str] = set()
            heuristic_scores: List[float] = []
            url_direct_methods: Dict[str, Set[ExtractionMethod]] = {}
            unique_supporting_texts: Set[str] = set()

            descriptions: List[str] = []
            skus: List[str] = []
            ownerships: List[OfferingOwnership] = []
            offering_types: List[OfferingType] = []

            for _, o_type, o_own, d_desc, d_sku, ev in candidate_list:
                source_pages.add(ev.source_url)
                norm_text = re.sub(r"\s+", " ", ev.supporting_text.strip().casefold())
                unique_supporting_texts.add(norm_text)
                ev_key = (ev.source_url, norm_text, ev.extraction_method)

                if ev_key not in seen_evidence_keys:
                    seen_evidence_keys.add(ev_key)
                    unique_evidence.append(ev)
                    heuristic_scores.append(ev.heuristic_score)
                    if ev.is_directly_observed:
                        url_direct_methods.setdefault(ev.source_url, set()).add(ev.extraction_method)

                if d_desc and d_desc not in descriptions:
                    descriptions.append(d_desc)
                if d_sku and d_sku not in skus:
                    skus.append(d_sku)
                ownerships.append(o_own)
                offering_types.append(o_type)

            dominant_type = cls._resolve_dominant_type(offering_types)
            final_ownership, has_conflict = cls._resolve_ownership(ownerships)

            is_boilerplate = (len(source_pages) >= 3 and len(unique_supporting_texts) == 1)

            corroboration_boost = Decimal("0.00")
            if not is_boilerplate:
                if len(source_pages) >= 2:
                    corroboration_boost += Decimal("0.05")
                if any(len(methods) >= 2 for methods in url_direct_methods.values()):
                    corroboration_boost += Decimal("0.02")

            conflict_penalty = Decimal("0.15") if has_conflict else Decimal("0.00")
            max_s = Decimal(str(max(heuristic_scores))) if heuristic_scores else Decimal("0.40")

            raw_conf = max_s + corroboration_boost - conflict_penalty
            clamped_conf = min(Decimal("1.00"), max(Decimal("0.00"), raw_conf))
            final_confidence = float(clamped_conf.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

            merged_description = descriptions[0] if descriptions else None
            merged_sku = skus[0] if skus else None

            if dominant_type == OfferingType.PRODUCT:
                consolidated.append(
                    ExtractedProduct(
                        name=canonical_name,
                        offering_type=OfferingType.PRODUCT,
                        ownership=final_ownership,
                        description=merged_description,
                        sku=merged_sku,
                        confidence=final_confidence,
                        evidence=unique_evidence,
                        source_pages=sorted(list(source_pages)),
                    )
                )
            elif dominant_type == OfferingType.SERVICE:
                consolidated.append(
                    ExtractedService(
                        name=canonical_name,
                        offering_type=OfferingType.SERVICE,
                        ownership=final_ownership,
                        description=merged_description,
                        confidence=final_confidence,
                        evidence=unique_evidence,
                        source_pages=sorted(list(source_pages)),
                    )
                )
            elif dominant_type == OfferingType.SOLUTION:
                consolidated.append(
                    ExtractedSolution(
                        name=canonical_name,
                        offering_type=OfferingType.SOLUTION,
                        ownership=final_ownership,
                        description=merged_description,
                        confidence=final_confidence,
                        evidence=unique_evidence,
                        source_pages=sorted(list(source_pages)),
                    )
                )
            else:  # UNCLASSIFIED
                consolidated.append(
                    ExtractedUnclassifiedOffering(
                        name=canonical_name,
                        offering_type=OfferingType.UNCLASSIFIED,
                        ownership=final_ownership,
                        description=merged_description,
                        confidence=final_confidence,
                        evidence=unique_evidence,
                        source_pages=sorted(list(source_pages)),
                    )
                )

        return consolidated

    @classmethod
    def _resolve_dominant_type(cls, types: List[OfferingType]) -> OfferingType:
        """Resolves dominant offering type with precedence: PRODUCT (SaaS) > SOLUTION > SERVICE > UNCLASSIFIED."""
        if OfferingType.PRODUCT in types:
            return OfferingType.PRODUCT
        if OfferingType.SOLUTION in types:
            return OfferingType.SOLUTION
        if OfferingType.SERVICE in types:
            return OfferingType.SERVICE
        return OfferingType.UNCLASSIFIED

    @classmethod
    def _resolve_ownership(cls, ownerships: List[OfferingOwnership]) -> Tuple[OfferingOwnership, bool]:
        """Resolves ownership context and identifies conflicts."""
        has_prop = OfferingOwnership.PROPRIETARY in ownerships
        has_reseller = OfferingOwnership.RESELLER_CATALOG in ownerships
        has_third_party = OfferingOwnership.THIRD_PARTY in ownerships

        if has_prop and (has_reseller or has_third_party):
            return (OfferingOwnership.RESELLER_CATALOG if has_reseller else OfferingOwnership.THIRD_PARTY, True)

        if has_prop:
            return (OfferingOwnership.PROPRIETARY, False)
        if has_reseller:
            return (OfferingOwnership.RESELLER_CATALOG, False)
        if has_third_party:
            return (OfferingOwnership.THIRD_PARTY, False)
        return (OfferingOwnership.AMBIGUOUS_OWNERSHIP, False)

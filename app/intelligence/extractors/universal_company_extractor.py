"""
app/intelligence/extractors/universal_company_extractor.py
Universal, deterministic, multi-page company evidence extractor for Agent 2.
Collects source-backed factual evidence across company history, explicit business models,
manufacturing capabilities, certifications, facilities, and markets without LLMs.
"""

from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from app.intelligence.extractors.content_quality import (
    assess_text_quality,
    find_repeated_chrome_lines,
    strip_boilerplate_text,
)
from app.intelligence.models import PageArtifact

_FOUNDING_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:founded|established|incorporated|started|incepted)\s+(?:in(?:\s+the\s+year)?|on)?\s*(18\d{2}|19\d{2}|20[0-2]\d)\b", re.IGNORECASE),
    re.compile(r"\bsince\s+(18\d{2}|19\d{2}|20[0-2]\d)\b", re.IGNORECASE),
)

_BUSINESS_MODEL_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("manufacturer", re.compile(r"\b(?:manufacturer|manufacturers|manufacturing\s+(?:company|unit|firm)|we\s+manufacture)\b", re.IGNORECASE)),
    ("exporter", re.compile(r"\b(?:exporter|exporters|we\s+export|exporting\s+to)\b", re.IGNORECASE)),
    ("importer", re.compile(r"\b(?:importer|importers|we\s+import)\b", re.IGNORECASE)),
    ("distributor", re.compile(r"\b(?:distributor|distributors|authorized\s+dealer|channel\s+partner)\b", re.IGNORECASE)),
    ("wholesaler", re.compile(r"\b(?:wholesaler|wholesalers|wholesale\s+supplier|bulk\s+supplier)\b", re.IGNORECASE)),
    ("retailer", re.compile(r"\b(?:retailer|retailers|online\s+store|e-?commerce\s+store|shop\s+online)\b", re.IGNORECASE)),
    ("service_provider", re.compile(r"\b(?:service\s+provider|consulting\s+firm|managed\s+services|we\s+provide\s+services)\b", re.IGNORECASE)),
)

_CERTIFICATION_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("ISO 9001", re.compile(r"\bISO\s*[-:]?\s*9001(?::\d{4})?\b", re.IGNORECASE)),
    ("ISO 14001", re.compile(r"\bISO\s*[-:]?\s*14001(?::\d{4})?\b", re.IGNORECASE)),
    ("ISO 22000", re.compile(r"\bISO\s*[-:]?\s*22000(?::\d{4})?\b", re.IGNORECASE)),
    ("ISO 13485", re.compile(r"\bISO\s*[-:]?\s*13485(?::\d{4})?\b", re.IGNORECASE)),
    ("SA-8000", re.compile(r"\bSA\s*[-:]?\s*8000\b", re.IGNORECASE)),
    ("GOTS", re.compile(r"\bGOTS\b(?:\s+certified)?")),
    ("OEKO-TEX", re.compile(r"\bOEKO\s*[- ]?\s*TEX(?:\s+STANDARD\s*100)?\b", re.IGNORECASE)),
    ("GMP", re.compile(r"\b(?:WHO[-\s]?)?GMP\s+certified\b", re.IGNORECASE)),
    ("HACCP", re.compile(r"\bHACCP\b", re.IGNORECASE)),
    ("FDA", re.compile(r"\bFDA\s+(?:approved|registered|compliant)\b", re.IGNORECASE)),
    ("CE", re.compile(r"\bCE\s+(?:certified|marked|compliant)\b", re.IGNORECASE)),
    ("FSSAI", re.compile(r"\bFSSAI\b", re.IGNORECASE)),
    ("BIS", re.compile(r"\bBIS\s+(?:certified|approved|license)\b", re.IGNORECASE)),
    ("RoHS", re.compile(r"\bRoHS\s+compliant\b", re.IGNORECASE)),
)

_MANUFACTURING_RE = re.compile(
    r"\b(?:in-?house\s+(?:manufacturing|production|testing|design)|production\s+capacity|cnc\s+machining|artisans?|assembly\s+line|quality\s+control|dyeing\s*&\s*printing|fabrication)\b",
    re.IGNORECASE,
)

_FACILITY_RE = re.compile(
    r"\b(?:our\s+factor(?:y|ies)|manufacturing\s+(?:unit|plant|facility|facilities)|production\s+(?:unit|facility)|warehouse|r&d\s+(?:center|lab|facility)|workshop)\b",
    re.IGNORECASE,
)

_MARKET_RE = re.compile(
    r"\b(?:export(?:s|ing)?\s+(?:to|across|worldwide|globally)|global\s+(?:presence|markets|clients)|pan\s+india|domestic\s+and\s+international\s+markets|worldwide\s+shipping)\b",
    re.IGNORECASE,
)


def _make_evidence_record(
    *,
    fact_category: str,
    value: str,
    source_url: str,
    source_page_title: Optional[str],
    excerpt: str,
    extraction_method: str,
    confidence: float,
    verification_status: str = "VERIFIED",
) -> Dict[str, Any]:
    return {
        "fact_category": fact_category,
        "value": value,
        "source_url": source_url,
        "source_page_title": source_page_title or "",
        "evidence_excerpt": re.sub(r"\s+", " ", excerpt).strip()[:400],
        "extraction_method": extraction_method,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "confidence": round(float(confidence), 2),
        "verification_status": verification_status,
    }


def _split_sentences(text: str) -> List[str]:
    return [
        re.sub(r"\s+", " ", s).strip()
        for s in re.split(r"[\r\n]+|(?<=[.!?])\s+(?=[A-Z0-9])", text or "")
        if len(s.strip()) >= 12
    ]


class UniversalCompanyExtractor:
    """
    Deterministic multi-page extractor that collects factual, source-backed
    evidence records across all crawled PageArtifacts.
    """

    @classmethod
    def extract_evidence_bundle(
        cls,
        artifacts: List[PageArtifact],
        *,
        company_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        now_texts = [getattr(a, "clean_body_text", "") or "" for a in (artifacts or [])]
        repeated_chrome = find_repeated_chrome_lines(now_texts, min_pages=3)

        history_ev: List[Dict[str, Any]] = []
        business_model_ev: List[Dict[str, Any]] = []
        manufacturing_ev: List[Dict[str, Any]] = []
        certification_ev: List[Dict[str, Any]] = []
        facility_ev: List[Dict[str, Any]] = []
        market_ev: List[Dict[str, Any]] = []
        overview_candidates: List[Dict[str, Any]] = []

        seen_keys: Set[Tuple[str, str, str]] = set()
        founding_years_by_source: Dict[str, Set[str]] = {}

        def _add(target: List[Dict[str, Any]], cat: str, val: str, art: PageArtifact, excerpt: str, method: str, conf: float, status: str = "VERIFIED") -> None:
            url = art.final_url or art.requested_url
            k = (cat, val.lower(), url)
            if k in seen_keys:
                return
            seen_keys.add(k)
            target.append(
                _make_evidence_record(
                    fact_category=cat,
                    value=val,
                    source_url=url,
                    source_page_title=getattr(art, "title", None),
                    excerpt=excerpt,
                    extraction_method=method,
                    confidence=conf,
                    verification_status=status,
                )
            )

        for art in artifacts or []:
            raw_body = getattr(art, "clean_body_text", "") or ""
            cleaned_body = strip_boilerplate_text(raw_body, repeated_lines=repeated_chrome)
            sentences = _split_sentences(cleaned_body)
            url = art.final_url or art.requested_url

            # Overview candidate per page (multi-page preservation)
            good_sentences = []
            for sent in sentences:
                qa = assess_text_quality(sent, company_name=company_name)
                if qa.is_acceptable and (qa.has_business_facts or qa.quality_score >= 0.55):
                    good_sentences.append(sent)
                if len(" ".join(good_sentences)) >= 450:
                    break
            if good_sentences:
                cand_text = " ".join(good_sentences)[:500]
                qa_full = assess_text_quality(cand_text, company_name=company_name)
                if qa_full.is_acceptable:
                    _add(
                        overview_candidates,
                        "company_overview",
                        cand_text,
                        art,
                        cand_text,
                        "REGEX_BODY_TEXT",
                        qa_full.quality_score,
                    )

            for sent in sentences:
                # 1. History / establishment year
                for pat in _FOUNDING_PATTERNS:
                    m = pat.search(sent)
                    if m:
                        yr = m.group(1)
                        founding_years_by_source.setdefault(yr, set()).add(url)
                        _add(history_ev, "company_history", f"Established {yr}", art, sent, "REGEX_BODY_TEXT", 0.90)

                # 2. Explicit business model
                for model_name, pat in _BUSINESS_MODEL_PATTERNS:
                    if pat.search(sent):
                        _add(business_model_ev, "business_model", model_name, art, sent, "REGEX_BODY_TEXT", 0.88)

                # 3. Certifications
                for cert_name, pat in _CERTIFICATION_PATTERNS:
                    if pat.search(sent):
                        _add(certification_ev, "certifications", cert_name, art, sent, "REGEX_BODY_TEXT", 0.90)

                # 4. Manufacturing capabilities
                if _MANUFACTURING_RE.search(sent):
                    _add(manufacturing_ev, "manufacturing_capabilities", sent[:220], art, sent, "REGEX_BODY_TEXT", 0.82)

                # 5. Facilities
                if _FACILITY_RE.search(sent):
                    _add(facility_ev, "facilities", sent[:220], art, sent, "REGEX_BODY_TEXT", 0.82)

                # 6. Target markets
                if _MARKET_RE.search(sent):
                    _add(market_ev, "target_markets", sent[:220], art, sent, "REGEX_BODY_TEXT", 0.80)

        conflicts: List[Dict[str, Any]] = []
        if len(founding_years_by_source) > 1:
            conflicts.append({
                "fact_category": "company_history",
                "reason": "CONFLICTING_ESTABLISHMENT_YEAR",
                "values": [
                    {"value": yr, "sources": sorted(srcs)}
                    for yr, srcs in sorted(founding_years_by_source.items())
                ],
            })

        return {
            "repeated_chrome_lines_filtered": len(repeated_chrome),
            "overview_evidence": overview_candidates,
            "history_evidence": history_ev,
            "business_model_evidence": business_model_ev,
            "manufacturing_evidence": manufacturing_ev,
            "certification_evidence": certification_ev,
            "facility_evidence": facility_ev,
            "market_evidence": market_ev,
            "conflicts": conflicts,
        }

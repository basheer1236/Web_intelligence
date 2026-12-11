"""
app/intelligence/extractors/content_quality.py
Universal deterministic content-quality assessment and boilerplate filtering
for multi-page website extraction. No LLMs or company-specific rules.
"""

from collections import Counter
from dataclasses import dataclass
import re
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

# Common e-commerce, navigation, cookie, and legal boilerplate phrases
BOILERPLATE_PHRASES: Tuple[str, ...] = (
    "shipping & returns",
    "shipping and returns",
    "store policy",
    "payment methods",
    "privacy policy",
    "terms of use",
    "terms and conditions",
    "terms of service",
    "refund policy",
    "return policy",
    "cookie policy",
    "use tab to navigate through the menu items",
    "skip to main content",
    "skip to content",
    "top of page",
    "bottom of page",
    "sign up to our newsletter",
    "subscribe to our newsletter",
    "thanks for submitting",
    "we use cookies",
    "accept all cookies",
    "cookie settings",
    "all rights reserved",
    "javascript is required",
    "enable javascript",
    "add to cart",
    "view cart",
    "my account",
    "customer service",
    "quick links",
    "follow us on",
    "i'm a product description",
    "i'm a great place to add more details",
)

# Navigational / placeholder meta-description patterns
_PLACEHOLDER_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:about|home|contact|products?|services?|welcome)\s+(?:of|to|for)\s+.+$", re.IGNORECASE),
    re.compile(r"^(?:home|about(?:\s+us)?|contact(?:\s+us)?|products?|services?|blog|shop)\s*[|\-–—:]\s*.+$", re.IGNORECASE),
    re.compile(r"^(?:welcome\s+to(?:\s+our)?\s+(?:website|site|home\s*page|store|company))\b", re.IGNORECASE),
    re.compile(r"^(?:official\s+website\s+of)\s+.+$", re.IGNORECASE),
    re.compile(r"^(?:coming\s+soon|under\s+construction|page\s+not\s+found|404\s+not\s+found)\b", re.IGNORECASE),
    re.compile(r"^(?:just\s+another\s+wordpress\s+site|wix\s+website)\b", re.IGNORECASE),
)

_BUSINESS_FACT_SIGNALS: Tuple[str, ...] = (
    "founded", "established", "since", "incorporated", "manufacturer", "manufacturing",
    "exporter", "export", "importer", "distributor", "wholesaler", "supplier", "dealer",
    "retailer", "provider", "specializ", "specialis", "produc", "fabricat", "design",
    "develop", "deliver", "serv", "industr", "factory", "factories", "plant", "facility",
    "facilities", "certified", "certification", "iso", "quality", "artisans", "clients",
    "customers", "solutions", "products", "services", "headquartered", "located", "based",
)


@dataclass(frozen=True)
class ContentQualityAssessment:
    is_acceptable: bool
    quality_score: float
    meaningfulness_score: float
    boilerplate_ratio: float
    information_density: float
    has_business_facts: bool
    rejection_reason: Optional[str] = None


def is_placeholder_or_nav_description(text: Optional[str], company_name: Optional[str] = None) -> bool:
    """
    Detects navigational, stub, or template placeholder descriptions such as
    'About of AKRITI GLOBAL', 'Home | Company', 'Welcome to our website', etc.
    Does not rely solely on a fixed character threshold.
    """
    if not text or not isinstance(text, str):
        return True
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return True

    low = cleaned.lower()
    if any(pat.match(cleaned) for pat in _PLACEHOLDER_PATTERNS):
        return True

    if any(phrase in low for phrase in ("lorem ipsum", "i'm a product description", "sample text", "default description")):
        return True

    # Reject pure "About <Company>" / "Contact <Company>" stubs without predicates
    words = [w for w in re.split(r"\s+", low) if w]
    if len(words) <= 6 and not any(sig in low for sig in _BUSINESS_FACT_SIGNALS):
        if company_name:
            comp_tokens = {t for t in re.split(r"\W+", company_name.lower()) if len(t) >= 2}
            non_comp = [re.sub(r"\W+", "", w) for w in words if re.sub(r"\W+", "", w) not in comp_tokens]
            nav_stop = {"about", "us", "of", "home", "contact", "welcome", "to", "the", "official", "website", "page", "profile", ""}
            if all(t in nav_stop for t in non_comp):
                return True
        if len(words) <= 3:
            return True

    return False


def strip_boilerplate_text(text: str, repeated_lines: Optional[Set[str]] = None) -> str:
    """
    Removes known e-commerce/navigation/cookie boilerplate phrases and cross-page
    repeated chrome lines while preserving legitimate company information.
    """
    if not text:
        return ""
    lines = re.split(r"[\r\n]+|(?<=[.!?])\s+(?=[A-Z0-9])", text)
    kept: List[str] = []
    rep_set = repeated_lines or set()

    for line in lines:
        norm = re.sub(r"\s+", " ", line).strip()
        if not norm:
            continue
        low = norm.lower()
        if low in rep_set:
            continue
        # Strip inline boilerplate segments cleanly
        cleaned = norm
        for phrase in BOILERPLATE_PHRASES:
            if phrase in cleaned.lower():
                cleaned = re.sub(re.escape(phrase), " ", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" |•·-–—")
        if len(cleaned) >= 12:
            kept.append(cleaned)

    return "\n".join(kept)


def find_repeated_chrome_lines(texts: Sequence[str], min_pages: int = 3) -> Set[str]:
    """
    Identifies short lines/chunks that repeat verbatim across >= min_pages crawled pages
    (typical header navigation, footer links, or cookie banners), while preserving
    company-specific paragraphs that appear on 1-2 pages.
    """
    if len(texts) < min_pages:
        return set()
    page_line_counts: Counter[str] = Counter()
    for txt in texts:
        seen_in_page: Set[str] = set()
        for line in re.split(r"[\r\n]+|(?<=[.!?])\s+(?=[A-Z0-9])", txt or ""):
            norm = re.sub(r"\s+", " ", line).strip().lower()
            if 8 <= len(norm) <= 180 and norm not in seen_in_page:
                seen_in_page.add(norm)
                page_line_counts[norm] += 1
    threshold = max(min_pages, (len(texts) + 1) // 2)
    return {line for line, cnt in page_line_counts.items() if cnt >= threshold}


def assess_text_quality(text: Optional[str], company_name: Optional[str] = None) -> ContentQualityAssessment:
    """
    Assesses meaningfulness, information density, repetition, boilerplate ratio,
    and presence of actual business facts.
    """
    if not text or not isinstance(text, str):
        return ContentQualityAssessment(False, 0.0, 0.0, 1.0, 0.0, False, "EMPTY_TEXT")

    norm = re.sub(r"\s+", " ", text).strip()
    if is_placeholder_or_nav_description(norm, company_name=company_name):
        return ContentQualityAssessment(False, 0.1, 0.1, 0.9, 0.1, False, "PLACEHOLDER_OR_NAVIGATIONAL")

    words = [w for w in norm.split() if any(ch.isalpha() for ch in w)]
    if len(words) < 6:
        return ContentQualityAssessment(False, 0.15, 0.15, 0.5, 0.2, False, "TOO_FEW_WORDS")

    low = norm.lower()
    bp_hits = sum(1 for p in BOILERPLATE_PHRASES if p in low)
    boilerplate_ratio = min(1.0, bp_hits / max(1.0, len(words) / 8.0))

    unique_words = {re.sub(r"\W+", "", w.lower()) for w in words} - {""}
    lexical_diversity = len(unique_words) / max(1, len(words))
    alpha_ratio = sum(1 for ch in norm if ch.isalpha()) / max(1, len(norm))
    has_facts = any(sig in low for sig in _BUSINESS_FACT_SIGNALS)

    info_density = round(min(1.0, (lexical_diversity * 0.65) + (alpha_ratio * 0.35)), 3)
    meaningfulness = round(
        min(1.0, info_density * (1.0 - 0.5 * boilerplate_ratio) + (0.2 if has_facts else 0.0)),
        3,
    )
    quality_score = round(max(0.0, min(1.0, meaningfulness)), 3)

    if boilerplate_ratio >= 0.65 and not has_facts:
        return ContentQualityAssessment(False, quality_score, meaningfulness, boilerplate_ratio, info_density, has_facts, "HIGH_BOILERPLATE")
    if lexical_diversity < 0.35 and len(words) > 20:
        return ContentQualityAssessment(False, quality_score, meaningfulness, boilerplate_ratio, info_density, has_facts, "HIGH_REPETITION")
    if quality_score < 0.38 and not has_facts:
        return ContentQualityAssessment(False, quality_score, meaningfulness, boilerplate_ratio, info_density, has_facts, "LOW_INFORMATION_DENSITY")

    return ContentQualityAssessment(True, quality_score, meaningfulness, round(boilerplate_ratio, 3), info_density, has_facts, None)

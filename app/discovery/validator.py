"""
app/discovery/validator.py
Deterministic candidate classification, validation, and 0-100 confidence scoring
for Phase 7 Website Discovery Engine.
"""

import re
from typing import List, Optional, Set, Tuple
from urllib.parse import urlsplit

from app.core.contracts import ExhibitorReadModel
from app.crawler.models import CrawlJobSummary
from app.discovery.models import (
    CandidateClassification,
    DiscoveryConfidenceBand,
    DiscoveryScoringConfig,
    EvaluatedCandidate,
    EvidenceSignal,
    SearchCandidate,
)

SOCIAL_MEDIA_DOMAINS: frozenset[str] = frozenset({
    "linkedin.com", "facebook.com", "fb.com", "instagram.com",
    "twitter.com", "x.com", "youtube.com", "pinterest.com", "tiktok.com",
})

DIRECTORY_DOMAINS: frozenset[str] = frozenset({
    "indiamart.com", "tradeindia.com", "justdial.com", "exportersindia.com",
    "sulekha.com", "yellowpages.com", "yelp.com", "dnb.com", "zoominfo.com",
    "crunchbase.com", "bloomberg.com", "zaubacorp.com", "tofler.in",
    "kompass.com", "europages.com", "thomasnet.com", "glassdoor.com",
    "ambitionbox.com", "tracxn.com", "owler.com", "clutch.co",
})

MARKETPLACE_DOMAINS: frozenset[str] = frozenset({
    "amazon.com", "amazon.in", "alibaba.com", "aliexpress.com",
    "ebay.com", "flipkart.com", "etsy.com", "walmart.com",
})

NEWS_DOMAINS: frozenset[str] = frozenset({
    "wikipedia.org", "reuters.com", "prnewswire.com", "businesswire.com",
    "economictimes.indiatimes.com", "livemint.com", "forbes.com", "techcrunch.com",
})

LEGAL_SUFFIXES: frozenset[str] = frozenset({
    "pvt", "ltd", "limited", "private", "inc", "corp", "corporation",
    "llc", "llp", "co", "company", "gmbh", "sa", "plc", "industries",
})

PARKED_MARKERS: Tuple[str, ...] = (
    "domain is for sale", "buy this domain", "this domain is parked",
    "sedoparking", "hugedomains", "afternic", "godaddy.com/domain",
    "coming soon", "under construction",
)


def _domain_matches_set(domain: str, domain_set: frozenset[str]) -> bool:
    d = domain.lower().removeprefix("www.")
    return any(d == item or d.endswith(f".{item}") for item in domain_set)


def classify_domain_kind(domain: str) -> Optional[CandidateClassification]:
    """Classifies non-official third-party domains before crawling."""
    if not domain:
        return CandidateClassification.UNRELATED
    if _domain_matches_set(domain, SOCIAL_MEDIA_DOMAINS):
        return CandidateClassification.SOCIAL_MEDIA
    if _domain_matches_set(domain, DIRECTORY_DOMAINS):
        return CandidateClassification.DIRECTORY
    if _domain_matches_set(domain, MARKETPLACE_DOMAINS):
        return CandidateClassification.MARKETPLACE
    if _domain_matches_set(domain, NEWS_DOMAINS):
        return CandidateClassification.NEWS_ARTICLE
    return None


def normalize_company_tokens(name: str) -> List[str]:
    tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9]{2,}", name or "")]
    filtered = [t for t in tokens if t not in LEGAL_SUFFIXES]
    return filtered or tokens


def is_website_missing_or_invalid(website: Optional[str]) -> bool:
    """Returns True when an exhibitor's website is missing, empty, or clearly malformed/placeholder."""
    if not website or not str(website).strip():
        return True
    w = str(website).strip().lower()
    if w in {"na", "n/a", "none", "null", "-", "--", "nil", "http://", "https://"}:
        return True
    if " " in w or "." not in w:
        return True
    candidate = w if w.startswith(("http://", "https://")) else f"https://{w}"
    parsed = urlsplit(candidate)
    host = (parsed.hostname or "").lower()
    if not host or "." not in host or host in {"localhost", "example.com", "test.com"}:
        return True
    return False


def score_candidate(
    exhibitor: ExhibitorReadModel,
    candidate: SearchCandidate,
    crawl_summary: Optional[CrawlJobSummary],
    config: Optional[DiscoveryScoringConfig] = None,
) -> EvaluatedCandidate:
    """
    Deterministically validates and scores a candidate website on [0, 100].
    Excludes directories, social profiles, marketplaces, news articles, and parked domains.
    """
    cfg = config or DiscoveryScoringConfig()
    domain = (candidate.domain or urlsplit(candidate.url).hostname or "").lower().removeprefix("www.")

    third_party_kind = classify_domain_kind(domain)
    if third_party_kind is not None:
        return EvaluatedCandidate(
            url=candidate.url,
            domain=domain,
            classification=third_party_kind,
            confidence_score=0,
            confidence_band=DiscoveryConfidenceBand.NONE,
            reason=f"Excluded third-party {third_party_kind.value.lower().replace('_', ' ')} domain: {domain}",
            mandatory_checks_passed=False,
        )

    if not crawl_summary or not crawl_summary.pages:
        return EvaluatedCandidate(
            url=candidate.url,
            domain=domain,
            classification=CandidateClassification.PARKED_OR_UNAVAILABLE,
            confidence_score=0,
            confidence_band=DiscoveryConfidenceBand.NONE,
            reason="Candidate website is unreachable or returned zero crawlable HTML pages.",
            mandatory_checks_passed=False,
            source_type=candidate.source_type,
            source_reference=candidate.source_reference,
            email_classification=candidate.email_classification,
            identity_evidence=list(candidate.identity_evidence),
            url_validation_result="UNREACHABLE",
            rejection_reason="Unreachable or zero crawlable pages",
        )

    artifacts = crawl_summary.artifacts or []
    combined_titles = " ".join(a.title or "" for a in artifacts).lower()
    combined_text = " ".join(
        f"{a.title or ''} {' '.join(a.headings)} {a.clean_body_text[:1500]}"
        for a in artifacts
    ).lower()

    if any(marker in combined_text for marker in PARKED_MARKERS) and len(combined_text.strip()) < 600:
        return EvaluatedCandidate(
            url=candidate.url,
            canonical_origin=crawl_summary.canonical_origin or None,
            domain=domain,
            classification=CandidateClassification.PARKED_OR_UNAVAILABLE,
            confidence_score=0,
            confidence_band=DiscoveryConfidenceBand.NONE,
            reason="Candidate page appears to be a parked or placeholder domain.",
            mandatory_checks_passed=False,
        )

    signals: List[EvidenceSignal] = []
    company_tokens = normalize_company_tokens(exhibitor.company_name)

    # 1. Company name similarity (title + body + snippet)
    if company_tokens:
        matched_tokens = [t for t in company_tokens if t in combined_titles or t in combined_text]
        name_ratio = len(matched_tokens) / len(company_tokens)
    else:
        matched_tokens = []
        name_ratio = 0.0
    name_pts = round(cfg.weight_company_name * name_ratio, 2)
    signals.append(EvidenceSignal(
        name="company_name_similarity",
        weight=cfg.weight_company_name,
        score=name_pts,
        matched=name_ratio >= 0.5,
        detail=f"Matched {len(matched_tokens)}/{len(company_tokens)} company tokens in page title/body",
    ))

    # 2. Domain relevance
    domain_root = domain.split(".")[0] if domain else ""
    domain_hits = [t for t in company_tokens if t in domain_root]
    domain_ratio = min(1.0, len(domain_hits) / max(1, min(2, len(company_tokens)))) if company_tokens else 0.0
    domain_pts = round(cfg.weight_domain_relevance * domain_ratio, 2)
    signals.append(EvidenceSignal(
        name="domain_relevance",
        weight=cfg.weight_domain_relevance,
        score=domain_pts,
        matched=bool(domain_hits),
        detail=f"Domain '{domain}' matched tokens: {domain_hits}" if domain_hits else f"No company tokens in '{domain}'",
    ))

    # 3. Location consistency
    loc_terms = [p.strip().lower() for p in (exhibitor.city, exhibitor.state, exhibitor.country) if p and p.strip()]
    loc_hits = [loc for loc in loc_terms if loc in combined_text]
    loc_ratio = (len(loc_hits) / len(loc_terms)) if loc_terms else 0.0
    loc_pts = round(cfg.weight_location * loc_ratio, 2)
    signals.append(EvidenceSignal(
        name="location_consistency",
        weight=cfg.weight_location,
        score=loc_pts,
        matched=bool(loc_hits),
        detail=f"Matched location terms: {loc_hits}" if loc_terms else "No Agent 1 location metadata",
    ))

    # 4. Industry / business description similarity
    desc_words = [
        w.lower()
        for w in re.findall(r"[A-Za-z]{4,}", exhibitor.description or "")
        if w.lower() not in {"with", "that", "this", "from", "have", "company", "limited", "private"}
    ]
    unique_desc = list(dict.fromkeys(desc_words))[:8]
    desc_hits = [w for w in unique_desc if w in combined_text]
    desc_ratio = min(1.0, len(desc_hits) / max(1, min(3, len(unique_desc)))) if unique_desc else 0.0
    desc_pts = round(cfg.weight_industry_description * desc_ratio, 2)
    signals.append(EvidenceSignal(
        name="industry_description_match",
        weight=cfg.weight_industry_description,
        score=desc_pts,
        matched=bool(desc_hits),
        detail=f"Matched description keywords: {desc_hits}" if unique_desc else "No Agent 1 description metadata",
    ))

    # 5. Contact information presence (emails/phones/contact links)
    has_domain_email = f"@{domain}" in combined_text or any(
        f"@{domain}" in (href or "").lower()
        for a in artifacts
        for href, _ in a.anchor_links
    )
    has_contact_link = any(
        "mailto:" in (href or "").lower() or "tel:" in (href or "").lower() or "/contact" in (a.final_url or "").lower()
        for a in artifacts
        for href, _ in (a.anchor_links or [("", "")])
    )
    contact_pts = cfg.weight_contact_presence if has_domain_email else (round(cfg.weight_contact_presence * 0.6, 2) if has_contact_link else 0.0)
    signals.append(EvidenceSignal(
        name="contact_presence",
        weight=cfg.weight_contact_presence,
        score=contact_pts,
        matched=contact_pts > 0,
        detail="Domain-matched email found" if has_domain_email else ("Contact link/page found" if has_contact_link else "No contact info found"),
    ))

    # 6. Official company identity signals (About page, JSON-LD Organization, copyright)
    has_org_ld = any(
        "@type" in str(b) and "organization" in str(b).lower()
        for a in artifacts
        for b in a.json_ld_blocks
    )
    has_about = any("about" in (a.final_url or "").lower() or a.page_type == "about" for a in artifacts)
    has_copyright = "copyright" in combined_text or "©" in combined_text
    identity_score_parts = sum([0.4 if has_org_ld else 0.0, 0.35 if has_about else 0.0, 0.25 if has_copyright else 0.0])
    identity_pts = round(cfg.weight_official_identity * min(1.0, identity_score_parts), 2)
    signals.append(EvidenceSignal(
        name="official_identity_signals",
        weight=cfg.weight_official_identity,
        score=identity_pts,
        matched=identity_pts > 0,
        detail=f"org_ld={has_org_ld}, about={has_about}, copyright={has_copyright}",
    ))

    total_score = int(round(min(100.0, sum(s.score for s in signals))))
    mandatory_passed = (name_ratio >= 0.5) and (contact_pts > 0 or identity_pts > 0)

    if total_score >= cfg.high_threshold and mandatory_passed:
        band = DiscoveryConfidenceBand.HIGH
        classification = CandidateClassification.OFFICIAL_WEBSITE
        reason = f"High-confidence official website ({total_score}/100); mandatory name and identity/contact checks passed."
    elif total_score >= cfg.medium_threshold:
        band = DiscoveryConfidenceBand.MEDIUM
        classification = CandidateClassification.OFFICIAL_WEBSITE
        reason = f"Medium-confidence match ({total_score}/100); manual review required."
    elif total_score >= cfg.low_threshold:
        band = DiscoveryConfidenceBand.LOW
        classification = CandidateClassification.UNRELATED if name_ratio == 0 else CandidateClassification.OFFICIAL_WEBSITE
        reason = f"Low-confidence match ({total_score}/100); manual review or rejection recommended."
    else:
        band = DiscoveryConfidenceBand.NONE
        classification = CandidateClassification.UNRELATED
        reason = "No matching company identity signals found."

    return EvaluatedCandidate(
        url=crawl_summary.final_landing_url or candidate.url,
        canonical_origin=crawl_summary.canonical_origin or None,
        domain=domain,
        classification=classification,
        confidence_score=total_score,
        confidence_band=band,
        evidence_signals=signals,
        reason=reason,
        mandatory_checks_passed=mandatory_passed,
        page_title=artifacts[0].title if artifacts else None,
        source_type=candidate.source_type,
        source_reference=candidate.source_reference,
        email_classification=candidate.email_classification,
        identity_evidence=list(candidate.identity_evidence),
        url_validation_result="VALID",
    )

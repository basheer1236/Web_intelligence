"""
app/discovery/internal_sources.py
Extracts candidate website URLs strictly from Agent 1's collected exhibitor data:
1. Repairable website / normalized_website fields
2. Corporate email domains (with CORPORATE / FREE_WEBMAIL / UNKNOWN classification)
3. URLs embedded in exhibitor descriptions
4. Matching sibling exhibitor records in Agent 1 (with multi-signal identity matching)
5. Outbound official website links found on the exhibitor's own Agent 1 detail_url
"""

import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from app.core.contracts import ExhibitorReadModel
from app.crawler.config import CrawlLimits
from app.crawler.crawler import BoundedWebsiteCrawler
from app.db.repository_reader import ExhibitorReaderRepository
from app.discovery.models import (
    CandidateSourceType,
    EmailDomainClassification,
    RejectedCandidate,
    SearchCandidate,
)
from app.discovery.validator import classify_domain_kind, is_website_missing_or_invalid

logger = logging.getLogger(__name__)

FREE_WEBMAIL_DOMAINS: frozenset[str] = frozenset({
    "gmail.com", "googlemail.com",
    "yahoo.com", "yahoo.in", "yahoo.co.in", "yahoo.co.uk", "ymail.com", "rocketmail.com",
    "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "live.in", "msn.com",
    "rediffmail.com", "rediff.com",
    "icloud.com", "me.com", "mac.com",
    "protonmail.com", "proton.me",
    "aol.com", "gmx.com", "mail.com", "yandex.com",
    "zoho.com", "zohomail.com", "zohomail.in",
    "fastmail.com", "tutanota.com",
})

# Generic legacy ISP / telecom / portal email hosts that are NOT corporate company domains
UNKNOWN_GENERIC_EMAIL_DOMAINS: frozenset[str] = frozenset({
    "vsnl.com", "vsnl.net.in", "sancharnet.in", "mtnl.net.in",
    "bsnl.in", "airtelmail.in", "eth.net", "dataone.in",
    "touchtelindia.net", "sify.com", "indiatimes.com",
})

CONSENT_AND_PRIVACY_DOMAINS: frozenset[str] = frozenset({
    "onetrust.com", "cookielaw.org", "cookiebot.com", "trustarc.com",
    "consensu.org", "termly.io", "iubenda.com", "quantcast.com",
})

POLICY_AND_FOOTER_URL_TOKENS: Tuple[str, ...] = (
    "privacy", "cookie", "consent", "terms", "conditions", "legal",
    "gdpr", "accessibility", "unsubscribe", "login", "signin",
    "register", "signup", "cart", "checkout", "exhibitor-list",
    "floorplan", "sponsor", "organizer",
)

POLICY_AND_FOOTER_ANCHOR_TOKENS: Tuple[str, ...] = (
    "privacy", "cookie", "consent", "terms of use", "terms & conditions",
    "terms and conditions", "legal notice", "accessibility", "manage preferences",
    "do not sell", "exhibitor login", "visitor login", "footer",
)

URL_IN_TEXT_REGEX = re.compile(
    r"(?:https?://|www\.)[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s<>\"')]*)*",
    re.IGNORECASE,
)


def classify_email_domain(email: Optional[str]) -> Tuple[EmailDomainClassification, Optional[str]]:
    """
    Classifies an email address into CORPORATE, FREE_WEBMAIL, or UNKNOWN,
    returning (classification, normalized_domain).
    """
    if not email or "@" not in str(email):
        return EmailDomainClassification.UNKNOWN, None
    clean = str(email).strip().lower()
    parts = clean.rsplit("@", 1)
    if len(parts) != 2:
        return EmailDomainClassification.UNKNOWN, None
    domain = parts[1].strip().removeprefix("www.")
    if not domain or "." not in domain or " " in domain:
        return EmailDomainClassification.UNKNOWN, None
    if domain in FREE_WEBMAIL_DOMAINS:
        return EmailDomainClassification.FREE_WEBMAIL, domain
    if domain in UNKNOWN_GENERIC_EMAIL_DOMAINS or classify_domain_kind(domain) is not None:
        return EmailDomainClassification.UNKNOWN, domain
    # Single-label / numeric / IP-like hosts stay UNKNOWN
    if re.fullmatch(r"[0-9.]+", domain):
        return EmailDomainClassification.UNKNOWN, domain
    return EmailDomainClassification.CORPORATE, domain


def _normalize_candidate_url(raw: str) -> Optional[str]:
    text = (raw or "").strip().rstrip(".,;)")
    if not text or " " in text:
        return None
    if not text.startswith(("http://", "https://")):
        text = f"https://{text}"
    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower()
    if not host or "." not in host or host in {"localhost", "example.com", "test.com"}:
        return None
    return text


def filter_detail_page_link(
    href: str,
    anchor_text: str,
    detail_domain: str,
    source_domain: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """
    Filters outbound links extracted from an exhibitor directory detail page
    BEFORE they reach the website crawler.
    Returns (is_allowed, rejection_reason).
    """
    norm = _normalize_candidate_url(href)
    if not norm:
        return False, "Malformed or non-HTTP URL"

    parsed = urlsplit(norm)
    domain = (parsed.hostname or "").lower().removeprefix("www.")
    path_and_query = f"{parsed.path or ''} {parsed.query or ''}".lower()
    anchor_lower = (anchor_text or "").strip().lower()

    if domain == detail_domain or (source_domain and domain == source_domain):
        return False, f"Same host as directory/organizer detail page ({domain})"

    # Subdomain of organizer / consent / privacy portals
    if domain.startswith(("privacy.", "legal.", "cookies.", "consent.")) or any(
        c in domain for c in ("privacyportal", "onetrust")
    ) or any(domain == d or domain.endswith(f".{d}") for d in CONSENT_AND_PRIVACY_DOMAINS):
        return False, f"Excluded privacy/consent-management domain ({domain})"

    third_party = classify_domain_kind(domain)
    if third_party is not None:
        return False, f"Excluded {third_party.value.lower()} domain ({domain})"

    if any(tok in path_and_query for tok in POLICY_AND_FOOTER_URL_TOKENS):
        return False, f"Excluded policy/organizer navigation path ({parsed.path or '/'})"

    if any(tok in anchor_lower for tok in POLICY_AND_FOOTER_ANCHOR_TOKENS):
        return False, f"Excluded policy/footer anchor text ('{anchor_lower[:40]}')"

    return True, None


class InternalAgent1CandidateExtractor:
    """Discovers candidate website URLs using ONLY Agent 1 exhibitor data (no external search)."""

    def __init__(
        self,
        reader: Optional[ExhibitorReaderRepository] = None,
        detail_crawler: Optional[BoundedWebsiteCrawler] = None,
    ):
        self.reader = reader or ExhibitorReaderRepository()
        self.detail_crawler = detail_crawler or BoundedWebsiteCrawler(
            limits=CrawlLimits(max_pages=1, max_depth=0, max_crawl_duration_seconds=8.0, polite_delay_seconds=0.2)
        )

    def _evaluate_sibling_identity(
        self,
        exhibitor: ExhibitorReadModel,
        sib: Any,
    ) -> Tuple[Optional[str], List[str], Optional[str]]:
        """
        Compares a sibling Agent 1 exhibitor record against the target exhibitor
        using country, city/state, address, and email domain.
        Returns (candidate_url, identity_evidence, rejection_reason).
        """
        if isinstance(sib, str):
            return sib, ["sibling_name_match", "name_only_weak_match"], None

        cand_url = str(sib.get("candidate_url") or "").strip()
        if not cand_url:
            return None, [], "Empty sibling website URL"

        evidence: List[str] = ["sibling_name_match"]
        ex_country = (exhibitor.country or "").strip().lower()
        sib_country = (sib.get("country") or "").strip().lower()
        if ex_country and sib_country:
            if ex_country != sib_country:
                return None, [], f"Sibling country mismatch ({exhibitor.country} vs {sib.get('country')})"
            evidence.append("sibling_country_match")

        ex_city = (exhibitor.city or "").strip().lower()
        sib_city = (sib.get("city") or "").strip().lower()
        if ex_city and sib_city:
            if ex_city == sib_city:
                evidence.append("sibling_city_match")
            elif ex_country and sib_country and ex_country == sib_country:
                evidence.append("sibling_city_differs")

        ex_addr = (exhibitor.address or "").strip().lower()
        sib_addr = (sib.get("address") or "").strip().lower()
        if ex_addr and sib_addr and (ex_addr in sib_addr or sib_addr in ex_addr):
            evidence.append("sibling_address_match")

        _, ex_email_dom = classify_email_domain(exhibitor.email)
        _, sib_email_dom = classify_email_domain(sib.get("email"))
        if ex_email_dom and sib_email_dom and ex_email_dom == sib_email_dom:
            evidence.append("sibling_email_domain_match")

        if len(evidence) == 1:
            evidence.append("name_only_weak_match")

        return cand_url, evidence, None

    def extract_candidates_with_diagnostics(
        self,
        exhibitor: ExhibitorReadModel,
    ) -> Tuple[List[SearchCandidate], List[RejectedCandidate], Optional[EmailDomainClassification]]:
        candidates: List[SearchCandidate] = []
        rejected: List[RejectedCandidate] = []
        seen_domains: Set[str] = set()

        def _add(
            raw_url: str,
            source_type: CandidateSourceType,
            source_ref: str,
            email_cls: Optional[EmailDomainClassification] = None,
            identity_evidence: Optional[List[str]] = None,
            is_sibling: bool = False,
        ) -> None:
            norm = _normalize_candidate_url(raw_url)
            if not norm:
                rejected.append(RejectedCandidate(url=raw_url, source_type=source_type, rejection_reason="Malformed URL"))
                return
            domain = (urlsplit(norm).hostname or "").lower().removeprefix("www.")
            if not domain:
                return
            third_party = classify_domain_kind(domain)
            if third_party is not None:
                rejected.append(
                    RejectedCandidate(
                        url=norm,
                        domain=domain,
                        source_type=source_type,
                        rejection_reason=f"Excluded {third_party.value.lower()} domain ({domain})",
                    )
                )
                return
            if domain in seen_domains:
                return
            seen_domains.add(domain)
            candidates.append(
                SearchCandidate(
                    url=norm,
                    title=source_ref,
                    snippet=f"Discovered internally from Agent 1 ({source_type.value})",
                    domain=domain,
                    rank=len(candidates) + 1,
                    source_type=source_type,
                    source_reference=source_ref,
                    email_classification=email_cls,
                    identity_evidence=list(identity_evidence or []),
                    is_sibling_match=is_sibling,
                )
            )

        # 1. Normalized / repairable website field from Agent 1
        for raw in (exhibitor.normalized_website, exhibitor.website):
            if raw and not is_website_missing_or_invalid(raw):
                _add(raw, CandidateSourceType.REPAIRED_WEBSITE, "exhibitors.normalized_website")
            elif raw and "." in str(raw) and " " not in str(raw).strip():
                _add(str(raw).strip(), CandidateSourceType.REPAIRED_WEBSITE, "exhibitors.website")

        # 2. Email classification & corporate email domain inference (personal emails NEVER block other sources)
        all_emails: List[str] = []
        if exhibitor.email:
            all_emails.append(exhibitor.email)
        all_emails.extend(exhibitor.emails or [])

        primary_email_cls: Optional[EmailDomainClassification] = None
        for em in all_emails:
            cls_result, dom = classify_email_domain(em)
            if primary_email_cls is None:
                primary_email_cls = cls_result
            if cls_result == EmailDomainClassification.CORPORATE and dom:
                _add(
                    f"https://{dom}",
                    CandidateSourceType.CORPORATE_EMAIL,
                    f"exhibitors.email:{em.strip()}",
                    email_cls=EmailDomainClassification.CORPORATE,
                    identity_evidence=["corporate_email_domain"],
                )
            elif cls_result == EmailDomainClassification.FREE_WEBMAIL and dom:
                rejected.append(
                    RejectedCandidate(
                        url=f"https://{dom}",
                        domain=dom,
                        source_type=CandidateSourceType.CORPORATE_EMAIL,
                        rejection_reason=f"Free webmail domain excluded from website inference ({dom}); email preserved",
                    )
                )
            elif cls_result == EmailDomainClassification.UNKNOWN and dom:
                rejected.append(
                    RejectedCandidate(
                        url=f"https://{dom}",
                        domain=dom,
                        source_type=CandidateSourceType.CORPORATE_EMAIL,
                        rejection_reason=f"Unknown/generic email domain not assumed corporate ({dom})",
                    )
                )

        # 3. URLs embedded inside Agent 1 description
        if exhibitor.description:
            for match in URL_IN_TEXT_REGEX.findall(exhibitor.description):
                _add(match, CandidateSourceType.DESCRIPTION_URL, "exhibitors.description", identity_evidence=["description_url"])

        # 4. Sibling Agent 1 exhibitor records with multi-signal identity validation
        if exhibitor.normalized_company_name:
            for sib in self.reader.find_sibling_websites(
                exhibitor.normalized_company_name,
                exclude_exhibitor_id=exhibitor.id,
            ):
                sib_url, sib_ev, rej_reason = self._evaluate_sibling_identity(exhibitor, sib)
                if rej_reason:
                    raw_u = sib.get("candidate_url", "") if isinstance(sib, dict) else str(sib)
                    rejected.append(
                        RejectedCandidate(
                            url=raw_u,
                            domain=(urlsplit(_normalize_candidate_url(raw_u) or "").hostname or "").lower().removeprefix("www."),
                            source_type=CandidateSourceType.SIBLING_WEBSITE,
                            rejection_reason=rej_reason,
                        )
                    )
                elif sib_url:
                    sib_id = sib.get("exhibitor_id", "unknown") if isinstance(sib, dict) else "legacy"
                    _add(
                        sib_url,
                        CandidateSourceType.SIBLING_WEBSITE,
                        f"sibling_exhibitor:{sib_id}",
                        identity_evidence=sib_ev,
                        is_sibling=True,
                    )

        # 5. Outbound website links on Agent 1's detail_url page (filtered BEFORE crawling)
        if exhibitor.detail_url and exhibitor.detail_url.startswith(("http://", "https://")):
            detail_domain = (urlsplit(exhibitor.detail_url).hostname or "").lower().removeprefix("www.")
            source_domain = (
                (urlsplit(exhibitor.source_url).hostname or "").lower().removeprefix("www.")
                if exhibitor.source_url
                else None
            )
            try:
                summary = self.detail_crawler.crawl_company(exhibitor.detail_url, exhibitor_id=exhibitor.id)
                for art in summary.artifacts or []:
                    for href, anchor_text in art.anchor_links or []:
                        if not href or not href.startswith(("http://", "https://")):
                            continue
                        allowed, rej_reason = filter_detail_page_link(href, anchor_text, detail_domain, source_domain)
                        if not allowed:
                            link_dom = (urlsplit(href).hostname or "").lower().removeprefix("www.")
                            rejected.append(
                                RejectedCandidate(
                                    url=href,
                                    domain=link_dom,
                                    source_type=CandidateSourceType.DETAIL_PAGE,
                                    rejection_reason=rej_reason or "Filtered detail page link",
                                )
                            )
                            continue
                        _add(
                            href,
                            CandidateSourceType.DETAIL_PAGE,
                            f"detail_url:{exhibitor.detail_url}",
                            identity_evidence=[f"detail_anchor:{(anchor_text or 'link')[:40]}"],
                        )
                    for match in URL_IN_TEXT_REGEX.findall(art.clean_body_text or ""):
                        allowed, rej_reason = filter_detail_page_link(match, "", detail_domain, source_domain)
                        if allowed:
                            _add(match, CandidateSourceType.DETAIL_PAGE, f"detail_url_text:{exhibitor.detail_url}")
            except Exception as exc:
                logger.debug("Detail URL inspection skipped for %s: %s", exhibitor.detail_url, exc)

        return candidates, rejected, primary_email_cls

    def extract_candidates(self, exhibitor: ExhibitorReadModel) -> List[SearchCandidate]:
        """Backward-compatible wrapper returning extracted candidates."""
        candidates, _, _ = self.extract_candidates_with_diagnostics(exhibitor)
        return candidates

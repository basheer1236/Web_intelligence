"""
app/intelligence/extractors/contact_extractor.py
Deterministic business contact and social intelligence extractor for Phase 4 Milestone 4.3.
Extracts publicly declared business email addresses, telephone numbers, and social media
profile links from in-memory PageArtifact objects with strict evidence provenance.
Does not issue network requests or extract private/personal credentials.
"""

from datetime import datetime, timezone
import logging
import re
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

from app.intelligence.extractors.contact_normalizer import (
    canonicalize_email,
    canonicalize_phone_key,
    canonicalize_social_url,
    choose_preferred_phone_display,
    infer_country_context,
)
from app.intelligence.extractors.leadership_extractor import (
    consolidate_people,
    evaluate_team_verification,
    extract_people_from_html_artifact,
    extract_people_from_json_ld,
)
from app.intelligence.models import (
    EvidenceTuple,
    ExtractedContactPerson,
    ExtractedContactResult,
    ExtractedEmail,
    ExtractedPhone,
    ExtractedSocialLink,
    ExtractionMethod,
    PageArtifact,
    SocialPlatform,
)

logger = logging.getLogger(__name__)

# ============================================================================
# REGEX & NORMALIZATION PATTERNS
# ============================================================================

# RFC 5322 compliant business email pattern
EMAIL_REGEX = re.compile(
    r"\b[A-Za-z0-9](?:[A-Za-z0-9._%+-]*[A-Za-z0-9])?@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,}\b"
)

# Common deterministic email obfuscation patterns (e.g. info [at] example [dot] com)
OBFUSCATED_EMAIL_REGEX = re.compile(
    r"\b([A-Za-z0-9._%+-]+)\s*(?:\[at\]|\(at\)|\s+at\s+)\s*([A-Za-z0-9-]+)\s*(?:\[dot\]|\(dot\)|\s+dot\s+)\s*([A-Za-z]{2,}(?:\.[A-Za-z]{2,})?)\b",
    re.IGNORECASE,
)

# Asset/Image extensions to reject as false-positive emails (e.g. logo@2x.png)
REJECTED_EMAIL_EXTENSIONS = frozenset({
    "png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js", "woff", "woff2",
    "ttf", "eot", "mp4", "mp3", "pdf", "zip", "tar", "gz", "xml", "json"
})

# Placeholder / dummy email domains and usernames to ignore
DUMMY_EMAIL_LOCAL_PARTS = frozenset({
    "name", "user", "username", "yourname", "youremail", "email", "test",
    "sample", "example", "fake", "placeholder", "someone"
})
DUMMY_EMAIL_DOMAINS = frozenset({
    "example.com", "example.org", "example.net", "domain.com", "email.com",
    "test.com", "sample.com", "yoursite.com", "mysite.com", "site.com",
    "xyz.com", "company.com", "yourdomain.com", "domainname.com",
    "companyname.com", "sitename.com", "mycompany.com", "business.com",
    "website.com"
})

# North American Numbering Plan (NANP) phone regex
NANP_PHONE_REGEX = re.compile(
    r"(?<![+\d])(?:\+?1[-. ]?)?\(?([2-9][0-9]{2})\)?[-. ]?([2-9][0-9]{2})[-. ]?([0-9]{4})\b"
)

# International telephone regex with leading '+'
INTL_PHONE_REGEX = re.compile(
    r"\+([1-9][0-9]{0,2})[-.\s]?\(?([0-9]{1,4})\)?[-.\s]?([0-9]{2,4})[-.\s]?([0-9]{2,4})(?:[-.\s]?([0-9]{2,4}))?\b"
)

# Indian domestic mobile pattern (e.g. 98765 43210, 98765-43210)
INDIAN_MOBILE_REGEX = re.compile(
    r"\b([6-9]\d{4})[- ](\d{5})\b"
)

# Indian domestic landline pattern (e.g. 011-23456789, 022 22001234)
INDIAN_LANDLINE_REGEX = re.compile(
    r"\b(0\d{1,3})[- ](\d{6,8})\b"
)

# UK domestic landline/mobile pattern (e.g. 020 7946 0958, 020-7946-0958)
UK_DOMESTIC_REGEX = re.compile(
    r"\b(0[1-378]\d{1,3})[- ](\d{3,4})[- ](\d{3,4})\b"
)

# Telephone extension pattern (e.g. ext. 101, x204, extension 500, #123, ;ext=101)
EXTENSION_REGEX = re.compile(
    r"(?i)(?:[\s,]+(?:ext|x|extension|extn)\.?\s*|#\s*|[;,](?:ext=)?)([0-9]{1,6})\b"
)

# Toll-free area codes (US/Canada)
TOLL_FREE_AREA_CODES = frozenset({"800", "888", "877", "866", "855", "844", "833"})

# Contact page path indicators
CONTACT_PATH_INDICATORS = frozenset({
    "contact", "contact-us", "contactus", "get-in-touch", "reach-us",
    "connect", "support", "about/contact"
})

# Social sharing / intent paths to exclude
SOCIAL_EXCLUDED_PATHS = frozenset({
    "share", "sharer", "sharearticle", "dialog", "intent", "sharing",
    "login", "signin", "signup", "register", "help", "privacy", "terms",
    "home", "explore", "search", "hashtag", "watch", "embed", "playlist"
})


EMAIL_CATEGORY_PREFIXES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("sales", ("sales", "enquiry", "enquiries", "inquiry", "inquiries", "quotes", "quote", "bd", "business", "export", "orders")),
    ("support", ("support", "help", "helpdesk", "service", "care", "customercare", "techsupport")),
    ("marketing", ("marketing", "press", "media", "pr", "events", "brand")),
    ("partnerships", ("partner", "partners", "partnerships", "alliance", "alliances", "channel", "distributor", "distributors")),
    ("careers", ("career", "careers", "hr", "jobs", "recruit", "recruitment", "talent")),
    ("general", ("info", "contact", "hello", "office", "admin", "mail", "general")),
)


def classify_email_category(email: str, context_text: str = "") -> str:
    """Deterministically classifies a business email into general/sales/support/marketing/partnerships/careers."""
    local = (email.split("@", 1)[0] if "@" in email else email).lower()
    tokens = [t for t in re.split(r"[._+-]+", local) if t]
    for category, keywords in EMAIL_CATEGORY_PREFIXES:
        if any(local == kw or kw in tokens or local.startswith(f"{kw}.") or local.startswith(f"{kw}_") or local.startswith(f"{kw}-") for kw in keywords):
            return category
    ctx = (context_text or "").lower()
    for category, keywords in EMAIL_CATEGORY_PREFIXES:
        if category != "general" and any(re.search(rf"\b{re.escape(kw)}\b", ctx) for kw in keywords):
            return category
    return "general"


class ContactExtractor:
    """
    Deterministic business contact and social intelligence extractor.
    Extracts emails, phone numbers, and social links from PageArtifacts.
    """

    @classmethod
    def extract_from_artifact(cls, artifact: PageArtifact) -> ExtractedContactResult:
        """Extracts contact intelligence from a single PageArtifact."""
        return cls.extract_from_artifacts([artifact])

    @classmethod
    def extract_from_artifacts(
        cls, artifacts: List[PageArtifact]
    ) -> ExtractedContactResult:
        """
        Extracts, normalizes, and deduplicates contact intelligence across multiple PageArtifacts.
        Preserves provenance evidence and dedicated contact page associations.
        """
        result = ExtractedContactResult()
        contact_pages_set: Set[str] = set()
        raw_people: List[ExtractedContactPerson] = []

        # Grouping maps for deduplication
        email_map: Dict[str, Dict] = {}
        raw_phone_findings: List[Tuple[str, str, Optional[str], Optional[str], EvidenceTuple, str]] = []
        social_map: Dict[Tuple[SocialPlatform, str], Dict] = {}

        for art in artifacts:
            source_url = art.final_url or art.requested_url
            is_contact_page = cls._is_contact_page(art)
            if is_contact_page:
                contact_pages_set.add(source_url)

            # 0. Extract structured Person / ContactPoint records from JSON-LD and HTML leadership/team blocks
            raw_people.extend(extract_people_from_json_ld(art, source_url))
            raw_people.extend(extract_people_from_html_artifact(art, source_url))

            # 1. Extract Emails
            for norm_email, raw_email, ev in cls._extract_emails(art, is_contact_page):
                if norm_email not in email_map:
                    email_map[norm_email] = {
                        "value": norm_email,
                        "raw_value": raw_email,
                        "evidence": [],
                        "is_contact_page": is_contact_page,
                        "page_context": art.page_type,
                        "email_category": classify_email_category(norm_email, f"{ev.supporting_text} {art.title or ''}"),
                        "source_pages": set(),
                        "seen_evidence_keys": set(),
                    }
                entry = email_map[norm_email]
                if is_contact_page:
                    entry["is_contact_page"] = True
                entry["source_pages"].add(source_url)
                ev_key = (ev.source_url, ev.supporting_text, ev.extraction_method)
                if ev_key not in entry["seen_evidence_keys"]:
                    entry["seen_evidence_keys"].add(ev_key)
                    entry["evidence"].append(ev)

            # 2. Extract Phones (collected across all pages before country-context canonicalization)
            for norm_phone, raw_phone, p_type, ext, ev in cls._extract_phones(art, is_contact_page):
                raw_phone_findings.append((norm_phone, raw_phone, p_type, ext, ev, source_url))

            # 3. Extract Social Media Profiles
            for platform, clean_url, raw_url, handle, ev in cls._extract_social(art):
                social_key = (platform, clean_url)
                if social_key not in social_map:
                    social_map[social_key] = {
                        "platform": platform,
                        "url": clean_url,
                        "raw_url": raw_url,
                        "handle": handle,
                        "evidence": [],
                        "seen_evidence_keys": set(),
                    }
                s_entry = social_map[social_key]
                ev_key = (ev.source_url, ev.supporting_text, ev.extraction_method)
                if ev_key not in s_entry["seen_evidence_keys"]:
                    s_entry["seen_evidence_keys"].add(ev_key)
                    s_entry["evidence"].append(ev)

        # Deduplicate phones across all artifacts using country-context-aware canonical keys
        seed_url = (artifacts[0].final_url or artifacts[0].requested_url) if artifacts else None
        inferred_cc = infer_country_context(
            phones=[f[0] for f in raw_phone_findings],
            url=seed_url,
        )
        phone_map: Dict[str, Dict] = {}
        for norm_phone, raw_phone, p_type, ext, ev, source_url in raw_phone_findings:
            phone_for_key = f"{norm_phone} ext {ext}" if ext and "ext" not in norm_phone.lower() else norm_phone
            canon_key = canonicalize_phone_key(phone_for_key, country_context=inferred_cc)
            if not canon_key:
                continue
            if canon_key not in phone_map:
                phone_map[canon_key] = {
                    "value": norm_phone,
                    "raw_value": raw_phone,
                    "phone_type": p_type,
                    "extension": ext,
                    "evidence": [],
                    "source_pages": set(),
                    "seen_evidence_keys": set(),
                }
            p_entry = phone_map[canon_key]
            p_entry["value"] = choose_preferred_phone_display(p_entry["value"], norm_phone)
            if not p_entry.get("phone_type") and p_type:
                p_entry["phone_type"] = p_type
            if ext and not p_entry.get("extension"):
                p_entry["extension"] = ext
            p_entry["source_pages"].add(source_url)
            ev_key = (ev.source_url, ev.supporting_text, ev.extraction_method)
            if ev_key not in p_entry["seen_evidence_keys"]:
                p_entry["seen_evidence_keys"].add(ev_key)
                p_entry["evidence"].append(ev)

        # Build final validated ExtractedEmail models
        for norm_email, data in sorted(email_map.items()):
            evidence_list = data["evidence"]
            confidence = cls._calculate_confidence(evidence_list, is_contact=data["is_contact_page"])
            result.emails.append(
                ExtractedEmail(
                    value=data["value"],
                    raw_value=data["raw_value"],
                    evidence=evidence_list,
                    confidence=confidence,
                    is_contact_page=data["is_contact_page"],
                    email_category=data.get("email_category", "general"),
                    page_context=data.get("page_context"),
                    source_pages=sorted(data["source_pages"]),
                )
            )

        # Build final validated ExtractedPhone models
        for digits_key, data in sorted(phone_map.items()):
            evidence_list = data["evidence"]
            confidence = cls._calculate_confidence(evidence_list)
            result.phones.append(
                ExtractedPhone(
                    value=data["value"],
                    raw_value=data["raw_value"],
                    evidence=evidence_list,
                    confidence=confidence,
                    phone_type=data["phone_type"],
                    extension=data.get("extension"),
                    source_pages=sorted(data["source_pages"]),
                )
            )

        # Build final validated ExtractedSocialLink models
        for (platform, clean_url), data in sorted(social_map.items(), key=lambda x: (x[0][0].value, x[0][1])):
            evidence_list = data["evidence"]
            confidence = cls._calculate_confidence(evidence_list)
            result.social_links.append(
                ExtractedSocialLink(
                    platform=data["platform"],
                    url=data["url"],
                    raw_url=data["raw_url"],
                    handle=data["handle"],
                    evidence=evidence_list,
                    confidence=confidence,
                )
            )

        result.people = consolidate_people(raw_people)
        tv_status, tv_reason, tv_notes = evaluate_team_verification(artifacts, result.people)
        result.team_verification_status = tv_status
        result.team_verification_reason = tv_reason
        result.team_verification_notes = tv_notes
        result.contact_pages = sorted(contact_pages_set)
        result.total_emails_detected = len(result.emails)
        result.total_phones_detected = len(result.phones)
        result.total_social_links_detected = len(result.social_links)
        return result

    # ========================================================================
    # EMAIL EXTRACTION INTERNALS
    # ========================================================================

    @classmethod
    def _extract_emails(
        cls, artifact: PageArtifact, is_contact_page: bool
    ) -> List[Tuple[str, str, EvidenceTuple]]:
        """Extracts and validates emails from anchor links, JSON-LD, and text."""
        findings: List[Tuple[str, str, EvidenceTuple]] = []
        source_url = artifact.final_url or artifact.requested_url

        # A. mailto: anchor links
        for href, anchor_text in artifact.anchor_links:
            href_clean = href.strip()
            if href_clean.lower().startswith("mailto:"):
                raw_target_str = href_clean[7:].split("?")[0].strip()
                for raw_target in re.split(r"[,;]", raw_target_str):
                    raw_target = raw_target.strip()
                    if not raw_target:
                        continue
                    norm = cls._clean_and_validate_email(raw_target)
                    if norm:
                        ev = EvidenceTuple(
                            source_url=source_url,
                            supporting_text=f'<a href="{href_clean}">{anchor_text or raw_target}</a>',
                            extraction_method=ExtractionMethod.REGEX_ANCHOR,
                            heuristic_score=0.95,
                            is_directly_observed=True,
                            extracted_at=datetime.now(timezone.utc),
                        )
                        findings.append((norm, raw_target, ev))

        # B. JSON-LD blocks
        for block in artifact.json_ld_blocks:
            for email_val in cls._find_json_ld_values(block, "email"):
                if isinstance(email_val, str):
                    raw_target = email_val.replace("mailto:", "").strip()
                    norm = cls._clean_and_validate_email(raw_target)
                    if norm:
                        ev = EvidenceTuple(
                            source_url=source_url,
                            supporting_text=f"JSON-LD email: {raw_target}",
                            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                            heuristic_score=0.95,
                            is_directly_observed=True,
                            extracted_at=datetime.now(timezone.utc),
                        )
                        findings.append((norm, raw_target, ev))

        # C. Visible text in body
        text_corpus = f"{artifact.lead_snippet} {artifact.clean_body_text}"
        for match in EMAIL_REGEX.finditer(text_corpus):
            raw_match = match.group(0).strip()
            norm = cls._clean_and_validate_email(raw_match)
            if norm:
                # Capture short context window
                start = max(0, match.start() - 30)
                end = min(len(text_corpus), match.end() + 30)
                snippet = text_corpus[start:end].strip()
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"Body text: ...{snippet}...",
                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                    heuristic_score=0.85,
                    is_directly_observed=True,
                    extracted_at=datetime.now(timezone.utc),
                )
                findings.append((norm, raw_match, ev))

        # D. De-obfuscated emails (e.g. contact [at] domain [dot] com)
        for match in OBFUSCATED_EMAIL_REGEX.finditer(text_corpus):
            user, domain, tld = match.group(1), match.group(2), match.group(3)
            reconstructed = f"{user}@{domain}.{tld}".lower().strip()
            norm = cls._clean_and_validate_email(reconstructed)
            if norm:
                raw_matched_text = match.group(0).strip()
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"De-obfuscated text '{raw_matched_text}' -> {norm}",
                    extraction_method=ExtractionMethod.DETERMINISTIC_HEURISTIC,
                    heuristic_score=0.80,
                    is_directly_observed=False,
                    extracted_at=datetime.now(timezone.utc),
                )
                findings.append((norm, raw_matched_text, ev))

        return findings

    @classmethod
    def _clean_and_validate_email(cls, raw: str) -> Optional[str]:
        """Validates and normalizes an email address, rejecting invalid or dummy entries."""
        return canonicalize_email(raw)

    # ========================================================================
    # PHONE EXTRACTION INTERNALS
    # ========================================================================

    @classmethod
    def _extract_phones(
        cls, artifact: PageArtifact, is_contact_page: bool
    ) -> List[Tuple[str, str, Optional[str], Optional[str], EvidenceTuple]]:
        """Extracts and validates telephone numbers from tel: links, JSON-LD, and text."""
        findings: List[Tuple[str, str, Optional[str], Optional[str], EvidenceTuple]] = []
        source_url = artifact.final_url or artifact.requested_url

        # A. tel: anchor links
        for href, anchor_text in artifact.anchor_links:
            href_clean = href.strip()
            if href_clean.lower().startswith("tel:"):
                raw_target = unquote(href_clean[4:].split("?")[0]).strip()
                norm, p_type, ext = cls._clean_and_validate_phone(raw_target)
                if norm:
                    ev = EvidenceTuple(
                        source_url=source_url,
                        supporting_text=f'<a href="{href_clean}">{anchor_text or raw_target}</a>',
                        extraction_method=ExtractionMethod.REGEX_ANCHOR,
                        heuristic_score=0.95,
                        is_directly_observed=True,
                        extracted_at=datetime.now(timezone.utc),
                    )
                    findings.append((norm, anchor_text or raw_target, p_type, ext, ev))

        # B. JSON-LD blocks
        for block in artifact.json_ld_blocks:
            for phone_val in cls._find_json_ld_values(block, "telephone"):
                if isinstance(phone_val, (str, int)):
                    raw_str = str(phone_val).strip()
                    norm, p_type, ext = cls._clean_and_validate_phone(raw_str)
                    if norm:
                        ev = EvidenceTuple(
                            source_url=source_url,
                            supporting_text=f"JSON-LD telephone: {raw_str}",
                            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                            heuristic_score=0.95,
                            is_directly_observed=True,
                            extracted_at=datetime.now(timezone.utc),
                        )
                        findings.append((norm, raw_str, p_type, ext, ev))

        # C. Visible text in body
        text_corpus = f"{artifact.lead_snippet} {artifact.clean_body_text}"

        def check_ext_lookahead(end_pos: int) -> Tuple[Optional[str], int]:
            lookahead = text_corpus[end_pos:end_pos + 25]
            m = EXTENSION_REGEX.match(lookahead)
            if m:
                return m.group(1), m.end()
            return None, 0

        matched_spans: List[Tuple[int, int]] = []

        def _overlaps_matched(start: int, end: int) -> bool:
            return any(s < end and start < e for s, e in matched_spans)

        # 1. International matches first so +CC prefixes are never re-sliced by domestic regexes
        for match in INTL_PHONE_REGEX.finditer(text_corpus):
            raw_match = match.group(0).strip()
            ext_found, ext_len = check_ext_lookahead(match.end())
            if ext_found:
                raw_match += text_corpus[match.end():match.end() + ext_len]
            norm, p_type, ext = cls._clean_and_validate_phone(raw_match, pattern_hint="intl")
            if norm:
                matched_spans.append((match.start(), match.end() + ext_len))
                start = max(0, match.start() - 30)
                end = min(len(text_corpus), match.end() + ext_len + 30)
                snippet = text_corpus[start:end].strip()
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"Body text: ...{snippet}...",
                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                    heuristic_score=0.85,
                    is_directly_observed=True,
                    extracted_at=datetime.now(timezone.utc),
                )
                findings.append((norm, raw_match, p_type, ext, ev))

        page_country_ctx = infer_country_context(
            phones=[f[0] for f in findings],
            url=source_url,
        )

        # 2. Indian mobile matches (e.g. 98765 43210)
        for match in INDIAN_MOBILE_REGEX.finditer(text_corpus):
            if _overlaps_matched(match.start(), match.end()):
                continue
            raw_match = match.group(0).strip()
            ext_found, ext_len = check_ext_lookahead(match.end())
            if ext_found:
                raw_match += text_corpus[match.end():match.end() + ext_len]
            norm, p_type, ext = cls._clean_and_validate_phone(
                raw_match, pattern_hint="indian_mobile", country_context=page_country_ctx
            )
            if norm:
                matched_spans.append((match.start(), match.end() + ext_len))
                start = max(0, match.start() - 30)
                end = min(len(text_corpus), match.end() + ext_len + 30)
                snippet = text_corpus[start:end].strip()
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"Body text: ...{snippet}...",
                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                    heuristic_score=0.85,
                    is_directly_observed=True,
                    extracted_at=datetime.now(timezone.utc),
                )
                findings.append((norm, raw_match, p_type, ext, ev))

        # 3. Indian landline matches (e.g. 011-23456789)
        for match in INDIAN_LANDLINE_REGEX.finditer(text_corpus):
            if _overlaps_matched(match.start(), match.end()):
                continue
            raw_match = match.group(0).strip()
            ext_found, ext_len = check_ext_lookahead(match.end())
            if ext_found:
                raw_match += text_corpus[match.end():match.end() + ext_len]
            norm, p_type, ext = cls._clean_and_validate_phone(
                raw_match, pattern_hint="indian_landline", country_context=page_country_ctx
            )
            if norm:
                matched_spans.append((match.start(), match.end() + ext_len))
                start = max(0, match.start() - 30)
                end = min(len(text_corpus), match.end() + ext_len + 30)
                snippet = text_corpus[start:end].strip()
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"Body text: ...{snippet}...",
                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                    heuristic_score=0.85,
                    is_directly_observed=True,
                    extracted_at=datetime.now(timezone.utc),
                )
                findings.append((norm, raw_match, p_type, ext, ev))

        # 4. UK domestic matches (e.g. 020 7946 0958)
        for match in UK_DOMESTIC_REGEX.finditer(text_corpus):
            if _overlaps_matched(match.start(), match.end()):
                continue
            raw_match = match.group(0).strip()
            ext_found, ext_len = check_ext_lookahead(match.end())
            if ext_found:
                raw_match += text_corpus[match.end():match.end() + ext_len]
            norm, p_type, ext = cls._clean_and_validate_phone(
                raw_match, pattern_hint="uk", country_context=page_country_ctx
            )
            if norm:
                matched_spans.append((match.start(), match.end() + ext_len))
                start = max(0, match.start() - 30)
                end = min(len(text_corpus), match.end() + ext_len + 30)
                snippet = text_corpus[start:end].strip()
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"Body text: ...{snippet}...",
                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                    heuristic_score=0.85,
                    is_directly_observed=True,
                    extracted_at=datetime.now(timezone.utc),
                )
                findings.append((norm, raw_match, p_type, ext, ev))

        # 5. NANP matches (non-overlapping spans only)
        for match in NANP_PHONE_REGEX.finditer(text_corpus):
            if _overlaps_matched(match.start(), match.end()):
                continue
            raw_match = match.group(0).strip()
            ext_found, ext_len = check_ext_lookahead(match.end())
            if ext_found:
                raw_match += text_corpus[match.end():match.end() + ext_len]
            norm, p_type, ext = cls._clean_and_validate_phone(
                raw_match, pattern_hint="nanp", country_context=page_country_ctx
            )
            if norm:
                matched_spans.append((match.start(), match.end() + ext_len))
                start = max(0, match.start() - 30)
                end = min(len(text_corpus), match.end() + ext_len + 30)
                snippet = text_corpus[start:end].strip()
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f"Body text: ...{snippet}...",
                    extraction_method=ExtractionMethod.REGEX_BODY_TEXT,
                    heuristic_score=0.85,
                    is_directly_observed=True,
                    extracted_at=datetime.now(timezone.utc),
                )
                findings.append((norm, raw_match, p_type, ext, ev))

        return findings

    @classmethod
    def _clean_and_validate_phone(
        cls, raw: str, pattern_hint: Optional[str] = None, country_context: Optional[str] = None
    ) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """
        Normalizes telephone formatting while preserving valid numbers and extensions.
        Rejects short strings, years, SKU codes, and repetitive numbers.
        Returns: (normalized_phone, phone_type, extension)
        """
        if not raw or not isinstance(raw, (str, int)):
            return None, None, None

        cleaned = str(raw).strip()

        # Extract extension if present
        extension = None
        ext_match = EXTENSION_REGEX.search(cleaned)
        if ext_match:
            extension = ext_match.group(1)
            cleaned = cleaned[:ext_match.start()].strip()

        has_plus = cleaned.startswith("+")
        digits = re.sub(r"\D", "", cleaned)

        # Digit count checks: standard E.164 is 7-15 digits
        if len(digits) < 7 or len(digits) > 15:
            return None, None, None

        # Reject all repetitive digits (e.g. 0000000, 1111111)
        if len(set(digits)) <= 2:
            return None, None, None

        # Reject common template placeholder telephone numbers
        if digits in {
            "18005555555", "8005555555", "5555555", "1234567890", "0123456789",
            "1234567", "7654321", "0000000000", "1111111111",
        } or digits.endswith("5555555"):
            return None, None, None

        # Determine phone type
        p_type = None

        # Indian international mobile / office (+91 ...)
        if has_plus and digits.startswith("91") and len(digits) >= 12:
            national_digits = digits[2:12]
            trailing = digits[12:]
            if trailing and not extension:
                extension = trailing
            if national_digits[0] in "6789":
                p_type = "mobile"
                norm = f"+91-{national_digits[:5]}-{national_digits[5:]}"
                return norm, p_type, extension
            else:
                p_type = "office"
                norm = f"+91-{national_digits[:4]}-{national_digits[4:]}"
                return norm, p_type, extension

        # Indian domestic mobile when Indian context is established (avoid defaulting bare 10-digit mobile to NANP)
        if not has_plus and len(digits) == 10 and digits[0] in "6789" and country_context == "IN":
            p_type = "mobile"
            norm = f"{digits[:5]}-{digits[5:]}"
            return norm, p_type, extension

        # North American formatting
        if len(digits) == 10 and not digits.startswith("0") and (pattern_hint == "nanp" or not pattern_hint):
            if country_context == "IN" and not has_plus:
                return digits, None, extension
            area_code = digits[:3]
            if area_code in TOLL_FREE_AREA_CODES:
                p_type = "toll_free"
            else:
                p_type = "office"
            norm = f"+1-{area_code}-{digits[3:6]}-{digits[6:]}" if has_plus else f"{area_code}-{digits[3:6]}-{digits[6:]}"
            return norm, p_type, extension
        elif len(digits) == 11 and digits.startswith("1") and (has_plus or pattern_hint == "nanp"):
            area_code = digits[1:4]
            if area_code in TOLL_FREE_AREA_CODES:
                p_type = "toll_free"
            else:
                p_type = "office"
            norm = f"+1-{area_code}-{digits[4:7]}-{digits[7:]}"
            return norm, p_type, extension

        # Indian domestic mobile (starts with 6-9, 10 digits)
        if pattern_hint == "indian_mobile" or (not has_plus and len(digits) == 10 and digits[0] in "6789" and pattern_hint != "nanp"):
            p_type = "mobile"
            norm = f"{digits[:5]}-{digits[5:]}"
            return norm, p_type, extension

        # UK domestic (starts with 0, 10 or 11 digits)
        if not has_plus and digits.startswith("0") and len(digits) in (10, 11) and (pattern_hint == "uk" or digits.startswith(("020", "01", "07", "08"))):
            if digits.startswith(("0800", "0808")):
                p_type = "toll_free"
                norm = f"{digits[:4]}-{digits[4:]}"
                return norm, p_type, extension
            elif digits.startswith("020"):
                p_type = "office"
                norm = f"020-{digits[3:7]}-{digits[7:]}"
                return norm, p_type, extension
            elif digits.startswith("07"):
                p_type = "mobile"
                norm = f"{digits[:5]}-{digits[5:]}"
                return norm, p_type, extension
            elif pattern_hint == "indian_landline":
                pass
            else:
                p_type = "office"
                if len(digits) == 11:
                    norm = f"{digits[:4]}-{digits[4:7]}-{digits[7:]}"
                else:
                    norm = f"{digits[:4]}-{digits[4:]}"
                return norm, p_type, extension

        # Indian domestic landline (starts with 0, 10 or 11 digits)
        if not has_plus and digits.startswith("0") and len(digits) in (10, 11) and pattern_hint == "indian_landline":
            p_type = "office"
            if digits.startswith(("011", "022", "033", "044", "080")):
                norm = f"{digits[:3]}-{digits[3:]}"
            else:
                norm = f"{digits[:4]}-{digits[4:]}"
            return norm, p_type, extension

        # Generic international formatting
        if has_plus:
            norm = f"+{digits}"
        else:
            norm = digits

        return norm, p_type, extension

    # ========================================================================
    # SOCIAL MEDIA EXTRACTION INTERNALS
    # ========================================================================

    @classmethod
    def _extract_social(
        cls, artifact: PageArtifact
    ) -> List[Tuple[SocialPlatform, str, str, Optional[str], EvidenceTuple]]:
        """Extracts and validates recognized corporate social media profile URLs."""
        findings: List[Tuple[SocialPlatform, str, str, Optional[str], EvidenceTuple]] = []
        source_url = artifact.final_url or artifact.requested_url

        # A. Anchor links
        for href, anchor_text in artifact.anchor_links:
            href_clean = href.strip()
            parsed = cls._parse_social_url(href_clean)
            if parsed:
                platform, clean_url, handle = parsed
                ev = EvidenceTuple(
                    source_url=source_url,
                    supporting_text=f'<a href="{href_clean}">{anchor_text or clean_url}</a>',
                    extraction_method=ExtractionMethod.REGEX_ANCHOR,
                    heuristic_score=0.95,
                    is_directly_observed=True,
                    extracted_at=datetime.now(timezone.utc),
                )
                findings.append((platform, clean_url, href_clean, handle, ev))

        # B. JSON-LD sameAs array
        for block in artifact.json_ld_blocks:
            for same_as_val in cls._find_json_ld_values(block, "sameAs"):
                if isinstance(same_as_val, str):
                    clean_val = same_as_val.strip()
                    parsed = cls._parse_social_url(clean_val)
                    if parsed:
                        platform, clean_url, handle = parsed
                        ev = EvidenceTuple(
                            source_url=source_url,
                            supporting_text=f"JSON-LD sameAs: {clean_val}",
                            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                            heuristic_score=0.95,
                            is_directly_observed=True,
                            extracted_at=datetime.now(timezone.utc),
                        )
                        findings.append((platform, clean_url, clean_val, handle, ev))

        return findings

    @classmethod
    def _parse_social_url(cls, raw_url: str) -> Optional[Tuple[SocialPlatform, str, Optional[str]]]:
        """
        Parses and validates a recognized social platform profile link.
        Rejects share links, login pages, and domain spoofing.
        """
        return canonicalize_social_url(raw_url)

    # ========================================================================
    # HELPER UTILITIES
    # ========================================================================

    @classmethod
    def _is_contact_page(cls, artifact: PageArtifact) -> bool:
        """Determines whether a page is a dedicated contact page."""
        # 1. Phase 3 classifier output
        if artifact.page_type in ("contact", "contact_us"):
            return True

        # 2. URL path heuristic
        url = artifact.final_url or artifact.requested_url
        path = urlsplit(url).path.lower().strip("/")
        return any(ind in path for ind in CONTACT_PATH_INDICATORS)

    @classmethod
    def _find_json_ld_values(cls, node: any, target_key: str) -> List[any]:
        """Recursively traverses JSON-LD dictionary/list nodes for target key values."""
        results = []
        if isinstance(node, dict):
            for k, v in node.items():
                if k.lower() == target_key.lower():
                    if isinstance(v, list):
                        results.extend(v)
                    else:
                        results.append(v)
                elif isinstance(v, (dict, list)):
                    results.extend(cls._find_json_ld_values(v, target_key))
        elif isinstance(node, list):
            for item in node:
                results.extend(cls._find_json_ld_values(item, target_key))
        return results

    @classmethod
    def _calculate_confidence(
        cls, evidence_list: List[EvidenceTuple], is_contact: bool = False
    ) -> float:
        """
        Calculates deterministic confidence score on [0.0, 1.0].
        Multi-method corroboration boost (+0.05) strictly requires >= 2 distinct direct methods.
        """
        if not evidence_list:
            return 0.0

        max_conf = max(ev.heuristic_score for ev in evidence_list)
        direct_methods = {
            ev.extraction_method
            for ev in evidence_list
            if ev.is_directly_observed and ev.extraction_method != ExtractionMethod.DETERMINISTIC_HEURISTIC
        }

        # Multi-method corroboration boost
        boost = 0.05 if len(direct_methods) >= 2 else 0.0
        # Dedicated contact page observation boost
        contact_boost = 0.02 if is_contact else 0.0

        return min(1.0, round(max_conf + boost + contact_boost, 2))

    @classmethod
    def _extract_people_from_json_ld(cls, artifact: PageArtifact, source_url: str) -> List[ExtractedContactPerson]:
        """Extracts verified Person / ContactPoint names & job titles from JSON-LD without fabrication."""
        people: List[ExtractedContactPerson] = []

        def _walk(node: object) -> None:
            if isinstance(node, list):
                for item in node:
                    _walk(item)
                return
            if not isinstance(node, dict):
                return

            raw_type = node.get("@type", "")
            types = [str(t).lower() for t in (raw_type if isinstance(raw_type, list) else [raw_type])]
            if any(t in ("person", "contactpoint") for t in types):
                raw_name = str(node.get("name") or "").strip()
                if 2 <= len(raw_name) <= 150:
                    job_title = str(node.get("jobTitle") or node.get("contactType") or "").strip() or None
                    raw_email = str(node.get("email") or "").strip()
                    clean_email = canonicalize_email(raw_email) if raw_email else None
                    ev = EvidenceTuple(
                        source_url=source_url,
                        supporting_text=f"JSON-LD {raw_type}: {raw_name}" + (f" ({job_title})" if job_title else ""),
                        extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
                        heuristic_score=0.90,
                        is_directly_observed=True,
                        extracted_at=datetime.now(timezone.utc),
                    )
                    people.append(
                        ExtractedContactPerson(
                            name=raw_name,
                            job_title=job_title,
                            email=clean_email,
                            source_url=source_url,
                            evidence=[ev],
                        )
                    )

            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)

        for block in artifact.json_ld_blocks:
            _walk(block)
        return people

"""
app/intelligence/extractors/leadership_extractor.py
Deterministic People & Leadership Intelligence Extractor (Phase 14).

Extracts founders, owners, board members, C-suite executives, directors, and
senior management from both JSON-LD (Person, ContactPoint, Organization.founder/
employee/member) and HTML leadership/team/about structures without LLMs.
"""

from datetime import datetime, timezone
import hashlib
import re
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

from app.intelligence.extractors.contact_normalizer import canonicalize_email, canonicalize_social_key
from app.intelligence.models import (
    EvidenceTuple,
    ExtractedContactPerson,
    ExtractionMethod,
    PageArtifact,
)

# Ordered deterministic role vocabulary:
# (regex_pattern, normalized_designation, role_category, seniority_level, seniority_priority)
LEADERSHIP_ROLE_RULES: Tuple[Tuple[str, str, str, str, int], ...] = (
    (r"\bco[-\s]?founder\b", "Co-Founder", "Founder", "Founder / Owner", 1),
    (r"\bfounder\b", "Founder", "Founder", "Founder / Owner", 1),
    (r"\bproprietor\b", "Proprietor", "Owner", "Founder / Owner", 1),
    (r"\bowner\b", "Owner", "Owner", "Founder / Owner", 1),
    (r"\bpromoter\b", "Promoter", "Owner", "Founder / Owner", 1),
    (r"\bmanaging\s+partner\b", "Managing Partner", "Owner", "Founder / Owner", 1),
    (r"\bchairman\b|\bchairperson\b|\bchairwoman\b|\bchair\s+of\s+the\s+board\b", "Chairperson", "Board", "Chairperson / Board", 2),
    (r"\bindependent\s+director\b", "Independent Director", "Board", "Chairperson / Board", 2),
    (r"\bnon[-\s]?executive\s+director\b", "Non-Executive Director", "Board", "Chairperson / Board", 2),
    (r"\bboard\s+member\b|\bmember\s+of\s+the\s+board\b|\bboard\s+of\s+directors\b", "Board Member", "Board", "Chairperson / Board", 2),
    (r"\bchief\s+executive\s+officer\b|\bceo\b", "Chief Executive Officer (CEO)", "Executive", "CEO / Managing Director / President", 3),
    (r"\bmanaging\s+director\b", "Managing Director", "Executive", "CEO / Managing Director / President", 3),
    (r"\bpresident\b", "President", "Executive", "CEO / Managing Director / President", 3),
    (r"\bchief\s+operating\s+officer\b|\bcoo\b", "Chief Operating Officer (COO)", "Executive", "C-Suite", 4),
    (r"\bchief\s+financial\s+officer\b|\bcfo\b", "Chief Financial Officer (CFO)", "Executive", "C-Suite", 4),
    (r"\bchief\s+technology\s+officer\b|\bcto\b", "Chief Technology Officer (CTO)", "Executive", "C-Suite", 4),
    (r"\bchief\s+information\s+officer\b|\bcio\b", "Chief Information Officer (CIO)", "Executive", "C-Suite", 4),
    (r"\bchief\s+marketing\s+officer\b|\bcmo\b", "Chief Marketing Officer (CMO)", "Executive", "C-Suite", 4),
    (r"\bchief\s+revenue\s+officer\b|\bcro\b", "Chief Revenue Officer (CRO)", "Executive", "C-Suite", 4),
    (r"\bwhole[-\s]?time\s+director\b", "Whole-Time Director", "Director", "Executive Director / Vice President", 5),
    (r"\bexecutive\s+director\b", "Executive Director", "Director", "Executive Director / Vice President", 5),
    (r"\bsenior\s+vice\s+president\b|\bsvp\b", "Senior Vice President", "Management", "Executive Director / Vice President", 5),
    (r"\bvice\s+president\b|\bvp\b", "Vice President", "Management", "Executive Director / Vice President", 5),
    (r"\bregional\s+director\b", "Regional Director", "Director", "Director / General Manager", 6),
    (r"\bgeneral\s+manager\b|\bgm\b", "General Manager", "Management", "Director / General Manager", 6),
    (r"\bdirector\b", "Director", "Director", "Director / General Manager", 6),
    (r"\bbusiness\s+head\b", "Business Head", "Management", "Department Head", 7),
    (r"\bdepartment\s+head\b|\bhead\s+of\s+[a-z\s&/-]{2,40}", "Department Head", "Management", "Department Head", 7),
    (r"\bpartner\b", "Partner", "Owner", "Founder / Owner", 1),
)

DEPARTMENT_KEYWORDS: Tuple[Tuple[str, str], ...] = (
    ("operations", "Operations"),
    ("operating", "Operations"),
    ("sales", "Sales"),
    ("marketing", "Marketing"),
    ("finance", "Finance"),
    ("financial", "Finance"),
    ("technology", "Technology"),
    ("engineering", "Engineering"),
    ("information", "IT"),
    ("human resources", "Human Resources"),
    ("hr", "Human Resources"),
    ("legal", "Legal"),
    ("business development", "Business Development"),
    ("supply chain", "Supply Chain"),
    ("research", "R&D"),
)

NON_PERSON_TOKENS = frozenset({
    "ltd", "limited", "pvt", "private", "inc", "corp", "corporation", "llc", "llp",
    "company", "technologies", "technology", "solutions", "services", "products",
    "industries", "enterprises", "group", "holdings", "international", "global",
    "hospital", "medical", "healthcare", "surgical", "engineering", "systems",
    "about", "contact", "home", "read", "more", "view", "learn", "menu", "team",
    "leadership", "management", "board", "directors", "our", "the", "and",
    "privacy", "policy", "terms", "copyright", "all", "rights", "reserved",
    "email", "phone", "address", "india", "mumbai", "delhi", "chennai", "pune",
    "admin", "administrator", "anonym", "anonymous", "guest", "user", "webmaster",
    "editor", "moderator", "support", "info", "sales", "root", "unknown", "test",
    "colors", "printers", "hardware", "polymers", "boilers",
    "sign", "up", "login", "logout", "register", "newsletter", "subscribe", "submit",
    "silver", "mountain", "jewels", "jewellery", "jewelry", "exports", "handicrafts",
})

DOMAIN_NAME_RE = re.compile(
    r"\b[a-z0-9\-]+\.(?:com|in|org|net|io|co|uk|de|br|mx|kg|bio|ai|biz|info)\b",
    re.IGNORECASE,
)
CMS_HANDLE_RE = re.compile(r"(?:^admin$|^administrator$|^anonym(?:ous)?$|-admin$|_admin$)", re.IGNORECASE)

FORMER_MARKERS = re.compile(r"\b(?:former|ex-[a-z]+|past|retired|emeritus|previous|formerly)\b", re.IGNORECASE)
CURRENT_MARKERS = re.compile(r"\b(?:current|incumbent|present|serving)\b", re.IGNORECASE)
LEADERSHIP_PAGE_TYPES = frozenset({"team", "leadership", "board", "management", "about", "company", "homepage", "home", "contact"})
ACTIVE_LEADERSHIP_PAGE_TYPES = frozenset({"team", "leadership", "board", "management"})

INLINE_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
INLINE_PHONE_RE = re.compile(r"(?:\+\d{1,3}[\s\-.]?)?(?:\(?\d{2,5}\)?[\s\-.]?){2,4}\d{3,5}")
LINKEDIN_PERSON_RE = re.compile(r"https?://(?:[a-z]+\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?", re.IGNORECASE)


def normalize_person_name(name: str) -> str:
    if not name:
        return ""
    norm = unicodedata.normalize("NFKC", name)
    norm = re.sub(r"^(?:Mr\.?|Mrs\.?|Ms\.?|Dr\.?|Prof\.?|Shri|Smt\.?)\s+", "", norm.strip(), flags=re.IGNORECASE)
    norm = re.sub(r"[^\w\s\-']", " ", norm)
    return re.sub(r"\s+", " ", norm).strip().lower()


def compute_person_id(name: str) -> str:
    norm = normalize_person_name(name)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def is_plausible_person_name(raw_name: str, allow_single_token_with_role: bool = False) -> bool:
    if not raw_name:
        return False
    cleaned = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", raw_name)).strip()
    if not (2 <= len(cleaned) <= 75):
        return False
    if any(ch.isdigit() for ch in cleaned) or "@" in cleaned or "http" in cleaned.lower():
        return False
    if DOMAIN_NAME_RE.search(cleaned) or CMS_HANDLE_RE.search(cleaned):
        return False
    # Strip honorific for token check
    no_honor = re.sub(r"^(?:Mr\.?|Mrs\.?|Ms\.?|Dr\.?|Prof\.?|Shri|Smt\.?)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    words = no_honor.split()
    min_words = 1 if allow_single_token_with_role else 2
    if not (min_words <= len(words) <= 5):
        return False
    for w in words:
        alpha = "".join(ch for ch in w if ch.isalpha())
        if len(alpha) < 1 or (len(words) == 1 and len(alpha) < 2):
            return False
        if not alpha[0].isupper():
            return False
        if alpha.lower() in NON_PERSON_TOKENS:
            return False
    return True


def classify_leadership_role(raw_title: Optional[str]) -> Tuple[Optional[str], str, Optional[str], str, int]:
    """
    Returns (normalized_designation, role_category, department, seniority_level, seniority_priority).
    """
    if not raw_title or not raw_title.strip():
        return None, "Other", None, "Other Identified People", 9

    low = raw_title.strip().lower()
    dept: Optional[str] = None
    for kw, dept_name in DEPARTMENT_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", low):
            dept = dept_name
            break

    for pat, norm_desig, role_cat, sen_lvl, prio in LEADERSHIP_ROLE_RULES:
        if re.search(pat, low):
            if norm_desig == "Department Head" and dept:
                norm_desig = f"Head of {dept}"
            return norm_desig, role_cat, dept, sen_lvl, prio

    return raw_title.strip(), "Other", dept, "Other Identified People", 9


def detect_current_status(raw_title: Optional[str], context_text: str, page_type: str) -> str:
    combined = f"{raw_title or ''} {context_text or ''}"
    if FORMER_MARKERS.search(combined):
        return "FORMER"
    if CURRENT_MARKERS.search(combined):
        return "CURRENT"
    if page_type.lower() in ACTIVE_LEADERSHIP_PAGE_TYPES and raw_title:
        return "CURRENT"
    return "UNKNOWN"


def _extract_card_contacts(
    person_name: str,
    window_text: str,
    anchor_links: List[Tuple[str, str]],
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Extracts email, phone, and LinkedIn /in/ URL only when locally associated with this person."""
    email: Optional[str] = None
    phone: Optional[str] = None
    linkedin_url: Optional[str] = None

    for m in INLINE_EMAIL_RE.finditer(window_text):
        cand = canonicalize_email(m.group(0))
        if cand:
            email = cand
            break

    for m in INLINE_PHONE_RE.finditer(window_text):
        raw_p = m.group(0).strip()
        digits = re.sub(r"\D", "", raw_p)
        if 8 <= len(digits) <= 15:
            phone = raw_p
            break

    m_li = LINKEDIN_PERSON_RE.search(window_text)
    if m_li:
        linkedin_url = canonicalize_social_key(m_li.group(0)) or m_li.group(0).rstrip("/")

    # Check anchor_links only when anchor text specifically mentions person name or email local part
    if not linkedin_url or not email:
        name_low = normalize_person_name(person_name)
        name_parts = [p for p in name_low.split() if len(p) >= 3]
        for href, anchor_txt in anchor_links or []:
            href_s = (href or "").strip()
            a_low = (anchor_txt or "").lower()
            if not linkedin_url and LINKEDIN_PERSON_RE.match(href_s):
                if any(part in a_low or part in href_s.lower() for part in name_parts):
                    linkedin_url = canonicalize_social_key(href_s) or href_s.rstrip("/")
            if not email and href_s.lower().startswith("mailto:"):
                cand = canonicalize_email(href_s[7:].split("?")[0])
                if cand and any(part in a_low or part in cand.split("@")[0] for part in name_parts):
                    email = cand

    return email, phone, linkedin_url


EXCLUDED_AUTHOR_PARENT_TYPES = frozenset({
    "review", "product", "offer", "aggregateoffer", "article", "blogposting",
    "newsarticle", "techarticle", "creativework", "comment", "usercomments",
    "testimonial", "webpage", "collectionpage", "itempage", "searchresultspage",
    "faqpage", "breadcrumblist",
})
EXCLUDED_AUTHOR_KEYS = frozenset({
    "author", "creator", "reviewedby", "contributor", "publisher", "editor",
})
LEADERSHIP_JSONLD_PAGE_TYPES = frozenset({
    "leadership", "team", "board", "management", "about", "company", "contact",
})


def extract_people_from_json_ld(artifact: PageArtifact, source_url: str) -> List[ExtractedContactPerson]:
    """
    Context-aware JSON-LD extractor for company leadership and personnel.
    Explicitly excludes Review/Product/Article/BlogPosting/NewsArticle authors while
    preserving valid Organization.founder/employee/executive/member and leadership-page Person nodes.
    """
    people: List[ExtractedContactPerson] = []
    page_type = (getattr(artifact, "page_type", "") or "").lower()

    def _build_person(
        node: Dict[str, Any],
        role_hint: Optional[str] = None,
        relationship_label: str = "Organization",
        from_org_rel: bool = False,
    ) -> None:
        raw_name = str(node.get("name") or "").strip()
        if not (2 <= len(raw_name) <= 150):
            return
        job_title = str(node.get("jobTitle") or node.get("contactType") or role_hint or "").strip() or None
        allow_single = bool(from_org_rel or job_title)
        if not is_plausible_person_name(raw_name, allow_single_token_with_role=allow_single):
            return
        raw_email = str(node.get("email") or "").strip()
        clean_email = canonicalize_email(raw_email) if raw_email else None
        raw_phone = str(node.get("telephone") or "").strip() or None
        linkedin_url: Optional[str] = None
        same_as = node.get("sameAs")
        same_list = same_as if isinstance(same_as, list) else ([same_as] if isinstance(same_as, str) else [])
        for s_url in same_list:
            if isinstance(s_url, str) and LINKEDIN_PERSON_RE.search(s_url):
                linkedin_url = canonicalize_social_key(s_url) or s_url.strip().rstrip("/")
                break

        norm_desig, role_cat, dept, sen_lvl, prio = classify_leadership_role(job_title)
        cur_status = detect_current_status(job_title, "", page_type)
        ev = EvidenceTuple(
            source_url=source_url,
            supporting_text=f"JSON-LD ({relationship_label}): {raw_name}" + (f" ({job_title})" if job_title else ""),
            extraction_method=ExtractionMethod.STRUCTURED_JSON_LD,
            heuristic_score=0.90,
            is_directly_observed=True,
            extracted_at=datetime.now(timezone.utc),
        )
        people.append(
            ExtractedContactPerson(
                person_id=compute_person_id(raw_name),
                name=raw_name,
                job_title=job_title,
                normalized_designation=norm_desig,
                role_category=role_cat,
                department=dept,
                seniority_level=sen_lvl,
                seniority_priority=prio,
                email=clean_email,
                phone=raw_phone,
                linkedin_url=linkedin_url,
                source_url=source_url,
                source_urls=[source_url],
                extraction_source="JSON_LD",
                current_status=cur_status,
                confidence=0.90,
                evidence=[ev],
            )
        )
        return True

    def _node_types(node: Dict[str, Any]) -> List[str]:
        raw_type = node.get("@type", "")
        return [str(t).lower() for t in (raw_type if isinstance(raw_type, list) else [raw_type]) if t]

    def _is_org_type(types: List[str]) -> bool:
        return any("organization" in t or "corporation" in t or "localbusiness" in t for t in types)

    def _walk(node: object, parent_types: Tuple[str, ...] = (), parent_key: str = "") -> None:
        if isinstance(node, list):
            for item in node:
                _walk(item, parent_types=parent_types, parent_key=parent_key)
            return
        if not isinstance(node, dict):
            return

        types = _node_types(node)
        pk_low = parent_key.lower()
        is_excluded_context = (
            pk_low in EXCLUDED_AUTHOR_KEYS
            or any(pt in EXCLUDED_AUTHOR_PARENT_TYPES for pt in parent_types)
        )

        # Standalone Person / ContactPoint: only accept outside excluded author/review/article contexts
        # AND when either on a leadership/about page, or carrying a recognized leadership jobTitle, or worksFor
        if any(t in ("person", "contactpoint") for t in types) and not is_excluded_context:
            jt = str(node.get("jobTitle") or "").strip()
            _, _, _, _, jt_prio = classify_leadership_role(jt)
            has_org_link = bool(node.get("worksFor") or node.get("affiliation"))
            if page_type in LEADERSHIP_JSONLD_PAGE_TYPES or jt_prio < 9 or has_org_link:
                _build_person(
                    node,
                    relationship_label="Standalone Person" if "person" in types else "ContactPoint",
                    from_org_rel=False,
                )

        # Explicit Organization -> Person relationships (always allowed even inside a wider @graph)
        if _is_org_type(types):
            org_rel_specs = (
                ("founder", "Founder", "Organization.founder"),
                ("founders", "Founder", "Organization.founders"),
                ("employee", None, "Organization.employee"),
                ("employees", None, "Organization.employees"),
                ("director", "Director", "Organization.director"),
                ("directors", "Director", "Organization.directors"),
                ("executive", None, "Organization.executive"),
                ("executives", None, "Organization.executives"),
                ("member", None, "Organization.member"),
                ("members", None, "Organization.members"),
            )
            for rel_key, hint, rel_label in org_rel_specs:
                rel = node.get(rel_key)
                rel_items = rel if isinstance(rel, list) else ([rel] if rel else [])
                for r in rel_items:
                    if isinstance(r, dict):
                        # For Organization.member(s), require jobTitle or leadership page context
                        if rel_key in ("member", "members"):
                            if not (r.get("jobTitle") or page_type in LEADERSHIP_JSONLD_PAGE_TYPES):
                                continue
                        _build_person(r, role_hint=hint, relationship_label=rel_label, from_org_rel=True)
                    elif isinstance(r, str) and rel_key not in ("member", "members"):
                        if is_plausible_person_name(r, allow_single_token_with_role=True):
                            _build_person({"name": r.strip()}, role_hint=hint, relationship_label=rel_label, from_org_rel=True)

        next_parent_types = tuple(types) if types else parent_types
        handled_org_keys = {
            "founder", "founders", "employee", "employees",
            "director", "directors", "executive", "executives",
            "member", "members",
        }
        for k, v in node.items():
            if _is_org_type(types) and k.lower() in handled_org_keys:
                continue
            if isinstance(v, (dict, list)):
                _walk(v, parent_types=next_parent_types, parent_key=k)

    for block in artifact.json_ld_blocks:
        _walk(block)
    return people


def extract_people_from_html_artifact(artifact: PageArtifact, source_url: str) -> List[ExtractedContactPerson]:
    """
    Deterministically extracts leadership & team personnel from HTML headings and clean_body_text
    using explicit role-title matching and local card-context contact association.
    """
    page_type = (getattr(artifact, "page_type", "") or "").lower()
    low_url = source_url.lower()
    is_relevant = page_type in LEADERSHIP_PAGE_TYPES or any(
        k in low_url for k in ("team", "leader", "board", "founder", "manage", "director", "about", "company")
    )
    if not is_relevant:
        return []

    people: List[ExtractedContactPerson] = []
    text = getattr(artifact, "clean_body_text", "") or ""
    headings = getattr(artifact, "headings", []) or []
    anchor_links = getattr(artifact, "anchor_links", []) or []

    def _try_add(raw_name: str, raw_title: str, snippet: str, pos: int = -1) -> bool:
        norm_desig, role_cat, dept, sen_lvl, prio = classify_leadership_role(raw_title)
        if prio == 9 and role_cat == "Other":
            return False  # Require a recognized leadership/management role for HTML extraction
        has_hon = bool(re.match(r"^(?:Mr|Mrs|Ms|Dr|Prof|Shri|Smt)\.?\s+", raw_name.strip(), re.IGNORECASE))
        if not is_plausible_person_name(raw_name, allow_single_token_with_role=has_hon):
            return False
        window = ""
        if text and pos >= 0:
            raw_win = text[pos : min(len(text), pos + len(snippet) + 160)]
            # Stop at double newline so adjacent person cards never bleed contacts
            sep_idx = raw_win.find("\n\n", len(snippet))
            window = raw_win[:sep_idx] if sep_idx != -1 else raw_win
        else:
            window = snippet
        email, phone, linkedin_url = _extract_card_contacts(raw_name, window, anchor_links)
        cur_status = detect_current_status(raw_title, window, page_type)
        conf = 0.85 if page_type in ACTIVE_LEADERSHIP_PAGE_TYPES else 0.78
        ev = EvidenceTuple(
            source_url=source_url,
            supporting_text=snippet[:300],
            extraction_method=ExtractionMethod.DOM_MARKER,
            heuristic_score=conf,
            is_directly_observed=True,
            extracted_at=datetime.now(timezone.utc),
        )
        people.append(
            ExtractedContactPerson(
                person_id=compute_person_id(raw_name),
                name=re.sub(r"\s+", " ", raw_name).strip(),
                job_title=re.sub(r"\s+", " ", raw_title).strip()[:150],
                normalized_designation=norm_desig,
                role_category=role_cat,
                department=dept,
                seniority_level=sen_lvl,
                seniority_priority=prio,
                email=email,
                phone=phone,
                linkedin_url=linkedin_url,
                source_url=source_url,
                source_urls=[source_url],
                extraction_source="HTML",
                current_status=cur_status,
                confidence=conf,
                evidence=[ev],
            )
        )
        return True

    # Skip blog/news/testimonial contexts in HTML narrative extraction
    UNRELATED_AUTHOR_LINE_RE = re.compile(
        r"\b(?:posted\s+by|written\s+by|author\s*:|testimonial|customer\s+review|verified\s+buyer)\b",
        re.IGNORECASE,
    )

    # 1. Delimited inline pairs in headings or text lines: "Jane Doe - CEO", "John Smith | Founder"
    sep_pat = re.compile(r"^([^\d\n]{4,60}?)\s*(?:—|–|-|\||,)\s*([A-Za-z0-9\s,&/()-]{3,80})$")
    # 2. Role-first delimited pairs: "Founder: John Smith", "Chief Technology Officer: Jane Doe"
    role_first_pat = re.compile(r"^([A-Za-z][A-Za-z\s,&/()-]{2,60}?)\s*(?::|—|–|-)\s*([^\d\n]{4,60})$")
    # 3. Narrative biography patterns on leadership/about/company/homepage pages
    bio_is_pat = re.compile(
        r"\b((?:(?:Mr|Mrs|Ms|Dr|Prof)\.?\s+)?[A-Z][^\W\d_]{1,25}(?:\s+[A-Z][^\W\d_]{1,25}){1,3})"
        r"(?:\s+is\s+(?:the|our)\s+|,\s*(?:the|our)?\s*)"
        r"((?:Co-?Founder|Founder|Managing\s+Director|Chief\s+[A-Za-z]+\s+Officer|CEO|CTO|CFO|COO|President|Chairman|Chairperson|Director|Vice\s+President|Head\s+of\s+[A-Za-z\s&]+))",
    )
    founded_by_pat = re.compile(
        r"\b((?i:co-?founded|founded))\s+(?i:by)\s+((?:(?:Mr|Mrs|Ms|Dr|Prof)\.?\s+)?[A-Z][^\W\d_]{1,25}(?:\s+[A-Z][^\W\d_]{1,25}){1,3})\b",
    )
    _ROLE_ALT = (
        r"(?:Co-?Founder|Founder|Joint\s+Managing\s+Director|Managing\s+Director|Executive\s+Director|"
        r"Whole-?Time\s+Director|Chief\s+[A-Za-z]+\s+Officer|CEO|CTO|CFO|COO|CMO|CIO|"
        r"Vice\s+President|General\s+Manager|President|Chairman|Chairperson|Director|Proprietor|Partner)"
    )
    _BOUNDARY_STOP = r"(?!About\b|Contact\b|At\b|In\b|On\b|Of\b|For\b|From\b|With\b|Sign\b|Our\b|The\b|We\b|You\b|More\b|Read\b|View\b|Learn\b|All\b|Home\b)"
    _OPT_HON_NAME = (
        rf"(?:(?:Mr|Mrs|Ms|Dr|Prof)\.?\s+[A-Z][^\W\d_]{{1,25}}(?:\s+{_BOUNDARY_STOP}[A-Z][^\W\d_]{{1,25}}){{0,3}}"
        rf"|[A-Z][^\W\d_]{{1,25}}(?:\s+{_BOUNDARY_STOP}[A-Z][^\W\d_]{{1,25}}){{1,3}})"
    )
    # 4. Inline honorific Name + Role without punctuation delimiter (e.g., "Mr. Tanveer Managing Director")
    inline_honorific_role_pat = re.compile(
        r"\b((?:Mr|Mrs|Ms|Dr|Prof)\.?\s+[A-Z][^\W\d_]{1,25}(?:\s+(?!Managing\s+Director\b|Joint\s+Managing\s+Director\b|Executive\s+Director\b|Whole-?Time\s+Director\b|Chief\s+[A-Za-z]+\s+Officer\b|Co-?Founder\b|Founder\b)[A-Z][^\W\d_]{1,25}){0,3}?)\s+"
        rf"((?i:{_ROLE_ALT}))\b",
    )
    # 5. Name followed by parenthesized role: "DINESH SINGH (CEO)", "John Smith (Managing Director)"
    name_paren_role_pat = re.compile(rf"\b({_OPT_HON_NAME})\s*\(\s*((?i:{_ROLE_ALT}))\s*\)")
    # 6. Parenthesized role followed by name: "(Founder) Mr Ram Babu Gupta", "(Director) Ms Jane Smith"
    paren_role_name_pat = re.compile(rf"\(\s*((?i:{_ROLE_ALT}))\s*\)\s*({_OPT_HON_NAME})\b")
    # 7. Multiple founders: "Founder and Co-Founder Mr Kinshuk Agarwal & Mr Anshul Gola"
    multi_founder_pair_pat = re.compile(
        rf"\b(?i:Founder\s+(?:and|&)\s+Co-?Founder)\s+({_OPT_HON_NAME})\s*(?:&|and)\s*({_OPT_HON_NAME})\b"
    )
    # 8. Role followed by honorific name at clause start: "Founder Mr John Smith and Co-Founder Mr David Smith"
    role_then_honorific_name_pat = re.compile(
        rf"(?:^|(?<=[,;\n])|(?<=\band\s)|(?<=\bby\s))((?i:{_ROLE_ALT}))\s+((?:Mr|Mrs|Ms|Dr|Prof)\.?\s+[A-Z][^\W\d_]{{1,25}}(?:\s+[A-Z][^\W\d_]{{1,25}}){{0,3}})\b"
    )

    for h in headings:
        h_str = str(h or "").strip()
        if UNRELATED_AUTHOR_LINE_RE.search(h_str):
            continue
        m = sep_pat.match(h_str)
        if m:
            _try_add(m.group(1), m.group(2), m.group(0))
            continue
        m_rf = role_first_pat.match(h_str)
        if m_rf:
            _try_add(m_rf.group(2), m_rf.group(1), m_rf.group(0))

    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
    offset = 0
    for idx, line in enumerate(lines):
        pos = text.find(line, offset)
        if pos >= 0:
            offset = pos
        if UNRELATED_AUTHOR_LINE_RE.search(line):
            continue
        m = sep_pat.match(line)
        if m:
            _try_add(m.group(1), m.group(2), line, pos=pos)
            continue
        m_rf = role_first_pat.match(line)
        if m_rf and is_plausible_person_name(m_rf.group(2)):
            _try_add(m_rf.group(2), m_rf.group(1), line, pos=pos)
            continue
        # Adjacent lines: Line i = Person Name, Line i+1 = Leadership Designation
        # Only when Line i itself does not already contain parentheses or an inline role pattern
        line_has_inline_role = bool(
            "(" in line
            or ")" in line
            or inline_honorific_role_pat.search(line)
            or multi_founder_pair_pat.search(line)
            or role_then_honorific_name_pat.search(line)
        )
        if not line_has_inline_role and idx + 1 < len(lines) and is_plausible_person_name(line):
            next_line = lines[idx + 1]
            if len(next_line) <= 90 and not UNRELATED_AUTHOR_LINE_RE.search(next_line) and not inline_honorific_role_pat.search(next_line):
                _try_add(line, next_line, f"{line} — {next_line}", pos=pos)
                continue
        # Adjacent lines reversed: Line i = "(Founder)" or "Founder", Line i+1 = "Mr Ram Babu Gupta"
        if idx + 1 < len(lines) and re.fullmatch(rf"\(?\s*(?i:{_ROLE_ALT})\s*\)?", line):
            next_line = lines[idx + 1]
            if re.match(r"^(?:Mr|Mrs|Ms|Dr|Prof|Shri|Smt)\.?\s+", next_line, re.IGNORECASE) and is_plausible_person_name(next_line, allow_single_token_with_role=True):
                _try_add(next_line, line.strip("() "), f"{line} {next_line}", pos=pos)
                continue
        # Narrative biography sentences on non-blog/non-news pages
        if page_type not in ("blog", "news", "resources"):
            matched_bio = False
            for bm in bio_is_pat.finditer(line):
                _try_add(bm.group(1), bm.group(2), bm.group(0), pos=pos)
                matched_bio = True
            if not matched_bio:
                for fm in founded_by_pat.finditer(line):
                    role_label = "Co-Founder" if "co" in fm.group(1).lower() else "Founder"
                    _try_add(fm.group(2), role_label, fm.group(0), pos=pos)
                    matched_bio = True
            if not matched_bio:
                for mfp in multi_founder_pair_pat.finditer(line):
                    _try_add(mfp.group(1), "Founder", mfp.group(0), pos=pos)
                    _try_add(mfp.group(2), "Co-Founder", mfp.group(0), pos=pos)
                    matched_bio = True
            if not matched_bio:
                for prn in paren_role_name_pat.finditer(line):
                    if re.match(r"^(?:Mr|Mrs|Ms|Dr|Prof|Shri|Smt)\b", prn.group(2).strip(), re.IGNORECASE):
                        if _try_add(prn.group(2), prn.group(1), prn.group(0), pos=pos):
                            matched_bio = True
            if not matched_bio:
                for npr in name_paren_role_pat.finditer(line):
                    if _try_add(npr.group(1), npr.group(2), npr.group(0), pos=pos):
                        matched_bio = True
            if not matched_bio:
                for prn in paren_role_name_pat.finditer(line):
                    if _try_add(prn.group(2), prn.group(1), prn.group(0), pos=pos):
                        matched_bio = True
            if not matched_bio:
                for ihm in inline_honorific_role_pat.finditer(line):
                    _try_add(ihm.group(1), ihm.group(2), ihm.group(0), pos=pos)
                    matched_bio = True
            if not matched_bio:
                for rtn in role_then_honorific_name_pat.finditer(line):
                    _try_add(rtn.group(2), rtn.group(1), rtn.group(0), pos=pos)

    return people


def consolidate_people(people: List[ExtractedContactPerson]) -> List[ExtractedContactPerson]:
    """
    Consolidates people across pages without merging distinct people who happen to share a name
    when they have conflicting emails or LinkedIn URLs.
    """
    consolidated: List[ExtractedContactPerson] = []

    for person in people:
        norm_name = normalize_person_name(person.name)
        if not norm_name:
            continue

        matched_target: Optional[ExtractedContactPerson] = None
        for existing in consolidated:
            if normalize_person_name(existing.name) != norm_name:
                continue
            # If both have distinct emails or distinct LinkedIn URLs, keep them separate
            if existing.email and person.email and existing.email.lower() != person.email.lower():
                continue
            if existing.linkedin_url and person.linkedin_url and existing.linkedin_url.lower() != person.linkedin_url.lower():
                continue
            matched_target = existing
            break

        if matched_target is None:
            copy_p = person.model_copy(deep=True)
            if copy_p.source_url and copy_p.source_url not in copy_p.source_urls:
                copy_p.source_urls.append(copy_p.source_url)
            consolidated.append(copy_p)
        else:
            if person.source_url and person.source_url not in matched_target.source_urls:
                matched_target.source_urls.append(person.source_url)
            if person.job_title and person.job_title != matched_target.job_title:
                if person.job_title not in matched_target.additional_titles:
                    matched_target.additional_titles.append(person.job_title)
            if person.seniority_priority < matched_target.seniority_priority:
                matched_target.seniority_priority = person.seniority_priority
                matched_target.seniority_level = person.seniority_level
                matched_target.role_category = person.role_category
                matched_target.normalized_designation = person.normalized_designation
                if person.job_title:
                    matched_target.job_title = person.job_title
            if not matched_target.department and person.department:
                matched_target.department = person.department
            if not matched_target.email and person.email:
                matched_target.email = person.email
            if not matched_target.phone and person.phone:
                matched_target.phone = person.phone
            if not matched_target.linkedin_url and person.linkedin_url:
                matched_target.linkedin_url = person.linkedin_url
            if matched_target.current_status == "UNKNOWN" and person.current_status != "UNKNOWN":
                matched_target.current_status = person.current_status
            matched_target.confidence = max(matched_target.confidence, person.confidence)
            matched_target.evidence.extend(person.evidence)

    consolidated.sort(key=lambda p: (p.seniority_priority, -p.confidence, p.name.lower()))
    return consolidated


AMBIGUOUS_LEADERSHIP_ROLE_RE = re.compile(
    r"\b(?:co-?founder|founder|managing\s+director|chief\s+executive\s+officer|ceo|cto|cfo|coo|chairman|chairperson|board\s+of\s+directors)\b",
    re.IGNORECASE,
)


def evaluate_team_verification(
    artifacts: List[PageArtifact],
    people: List[ExtractedContactPerson],
) -> Tuple[str, str, str]:
    """
    Determines evidence-based team extraction verification status without fabrication:
    - VERIFIED: >=1 person with verifiable name, role, source_url, and evidence, and no unresolved gaps
    - PARTIAL: >=1 verified person, alongside inaccessible leadership pages or unresolved candidates
    - MANUAL_CHECK_REQUIRED: 0 verified people, with accurate reason code
    """
    relevant_types = {"homepage", "home", "about", "company", "team", "leadership", "board", "management"}

    def _is_relevant(art: PageArtifact) -> bool:
        ptype = (getattr(art, "page_type", "") or "").lower()
        url_low = (getattr(art, "final_url", None) or getattr(art, "requested_url", "") or "").lower()
        return ptype in relevant_types or any(
            k in url_low for k in ("team", "leader", "board", "founder", "manage", "about", "company")
        )

    verified_people = [
        p for p in (people or [])
        if (p.name or "").strip()
        and ((p.job_title or "").strip() or p.role_category != "Other")
        and (p.source_url or "").strip()
        and bool(p.evidence)
    ]
    unverified_people = [p for p in (people or []) if p not in verified_people]

    unavailable_relevant: List[str] = []
    ambiguous_role_signal = False
    sufficient_readable_pages = 0

    for art in artifacts or []:
        status_code = int(getattr(art, "http_status", 0) or 0)
        text = (getattr(art, "clean_body_text", "") or "").strip()
        diag = getattr(art, "parser_diagnostics", {}) or {}
        is_rel = _is_relevant(art)
        if status_code == 0 or status_code >= 400 or (diag.get("js_rendering_suspected") and len(text) < 150):
            if is_rel:
                unavailable_relevant.append(getattr(art, "final_url", None) or getattr(art, "requested_url", ""))
            continue
        if len(text) >= 150:
            sufficient_readable_pages += 1
        if is_rel and AMBIGUOUS_LEADERSHIP_ROLE_RE.search(text):
            ambiguous_role_signal = True

    if verified_people:
        if unavailable_relevant:
            return (
                "PARTIAL",
                "RELEVANT_PAGE_UNAVAILABLE",
                f"Verified {len(verified_people)} leader(s), but {len(unavailable_relevant)} relevant page(s) were unavailable or unrendered; manual verification recommended.",
            )
        if unverified_people:
            return (
                "PARTIAL",
                "AMBIGUOUS_PERSON_ROLE",
                f"Verified {len(verified_people)} leader(s), with {len(unverified_people)} additional entry(s) lacking a verified company role.",
            )
        return (
            "VERIFIED",
            "VERIFIED_LEADERSHIP_PRESENT",
            f"Verified {len(verified_people)} leadership/team member(s) backed by website evidence.",
        )

    if not artifacts or unavailable_relevant:
        return (
            "MANUAL_CHECK_REQUIRED",
            "RELEVANT_PAGE_UNAVAILABLE",
            "Relevant homepage/about/team/leadership pages were unavailable, blocked, or could not be rendered.",
        )
    if unverified_people:
        return (
            "MANUAL_CHECK_REQUIRED",
            "NO_VERIFIABLE_LEADERSHIP",
            "Identified person name(s) lacked verifiable company leadership roles on accessible pages.",
        )
    if ambiguous_role_signal:
        return (
            "MANUAL_CHECK_REQUIRED",
            "AMBIGUOUS_PERSON_ROLE",
            "Leadership role terms appeared on accessible pages, but person-to-role association could not be reliably verified.",
        )
    if sufficient_readable_pages == 0:
        return (
            "MANUAL_CHECK_REQUIRED",
            "INSUFFICIENT_EVIDENCE",
            "Accessible website pages contained insufficient readable content to verify leadership or team.",
        )
    return (
        "MANUAL_CHECK_REQUIRED",
        "NO_PUBLIC_TEAM_INFORMATION",
        "Accessible website pages contained no verifiable public leadership or team information.",
    )

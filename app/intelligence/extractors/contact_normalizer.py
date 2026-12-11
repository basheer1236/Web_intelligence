"""
app/intelligence/extractors/contact_normalizer.py
Centralized deterministic canonicalization and deduplication helpers for business
emails, phone numbers, websites, and social media URLs.
"""

import re
from typing import Iterable, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from app.intelligence.models import SocialPlatform

# Shared email rejection constants
REJECTED_EMAIL_EXTENSIONS = frozenset({
    "png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js", "woff", "woff2",
    "ttf", "eot", "mp4", "mp3", "pdf", "zip", "tar", "gz", "xml", "json",
})

DUMMY_EMAIL_LOCAL_PARTS = frozenset({
    "name", "user", "username", "yourname", "youremail", "email", "test",
    "sample", "example", "fake", "placeholder", "someone",
})

DUMMY_EMAIL_DOMAINS = frozenset({
    "example.com", "example.org", "example.net", "domain.com", "email.com",
    "test.com", "sample.com", "yoursite.com", "mysite.com", "site.com",
    "xyz.com", "company.com", "yourdomain.com", "domainname.com",
    "companyname.com", "sitename.com", "mycompany.com", "business.com",
    "website.com",
})

EXTENSION_REGEX = re.compile(
    r"(?i)(?:[\s,]+(?:ext|x|extension|extn)\.?\s*|#\s*|[;,](?:ext=)?)([0-9]{1,6})\b"
)

SOCIAL_EXCLUDED_PATHS = frozenset({
    "share", "sharer", "sharearticle", "dialog", "intent", "sharing",
    "login", "signin", "signup", "register", "help", "privacy", "terms",
    "home", "explore", "search", "hashtag", "watch", "embed", "playlist",
})

TRACKING_QUERY_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "utm_id", "fbclid", "gclid", "mc_cid", "mc_eid", "trk", "trkinfo",
    "ref", "ref_src", "ref_url", "igshid",
})

_EMAIL_LOCAL_RE = re.compile(r"^[a-z0-9][a-z0-9._%+-]{0,63}$")
_EMAIL_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")


def _multi_unquote(value: str, passes: int = 3) -> str:
    curr = value
    for _ in range(passes):
        decoded = unquote(curr)
        if decoded == curr:
            break
        curr = decoded
    return curr


def canonicalize_email(email: Optional[str]) -> Optional[str]:
    """
    Decode percent-encoding, trim whitespace/punctuation, lowercase, and validate
    a business email address without applying provider-specific mutations.
    """
    if not email or not isinstance(email, str):
        return None

    decoded = _multi_unquote(email)
    cleaned = decoded.replace("\xa0", " ").replace("\u200b", "").strip()
    if cleaned.lower().startswith("mailto:"):
        cleaned = cleaned[7:].split("?")[0].strip()

    cleaned = cleaned.strip("<>()[]'\".,;: \t\r\n").lower()
    if not cleaned or "@" not in cleaned or any(ch.isspace() for ch in cleaned):
        return None

    parts = cleaned.split("@")
    if len(parts) != 2:
        return None

    local_part, domain_part = parts[0], parts[1]
    if not local_part or len(local_part) > 64 or len(cleaned) > 254:
        return None
    if ".." in local_part or local_part.endswith("."):
        return None
    if not _EMAIL_LOCAL_RE.match(local_part):
        return None
    if "." not in domain_part or not _EMAIL_DOMAIN_RE.match(domain_part):
        return None

    ext = domain_part.split(".")[-1]
    if len(ext) < 2 or ext in REJECTED_EMAIL_EXTENSIONS:
        return None

    if local_part in DUMMY_EMAIL_LOCAL_PARTS or domain_part in DUMMY_EMAIL_DOMAINS:
        return None

    return cleaned


def normalize_country_code(country: Optional[str]) -> Optional[str]:
    """Normalize common country names/codes to ISO-2 for phone context alignment."""
    if not country or not isinstance(country, str):
        return None
    c = country.strip().lower()
    if c in {"in", "ind", "india", "+91", "91"}:
        return "IN"
    if c in {"us", "usa", "united states", "united states of america", "ca", "can", "canada", "+1", "1"}:
        return "US"
    if c in {"uk", "gb", "gbr", "united kingdom", "great britain", "england", "+44", "44"}:
        return "UK"
    return None


def infer_country_context(
    phones: Iterable[str] = (),
    url: Optional[str] = None,
    country: Optional[str] = None,
) -> Optional[str]:
    """
    Infer unambiguous country context from explicit country metadata, observed
    international phone prefixes in the same company record, or ccTLD.
    """
    explicit = normalize_country_code(country)
    if explicit:
        return explicit

    observed_ccs: set[str] = set()
    for p in phones:
        if not p or not isinstance(p, str):
            continue
        s = _multi_unquote(p).strip()
        if s.startswith("+"):
            digits = re.sub(r"\D", "", s)
            if digits.startswith("91") and len(digits) >= 12:
                observed_ccs.add("IN")
            elif digits.startswith("44") and len(digits) >= 11:
                observed_ccs.add("UK")
            elif digits.startswith("1") and len(digits) == 11:
                observed_ccs.add("US")
    if len(observed_ccs) == 1:
        return next(iter(observed_ccs))

    if url and isinstance(url, str):
        try:
            host = urlsplit(url).netloc.lower().split(":")[0]
            if host.endswith(".in"):
                return "IN"
            if host.endswith(".uk"):
                return "UK"
        except Exception:
            pass

    return None


def canonicalize_phone_key(
    phone: Optional[str],
    country_context: Optional[str] = None,
) -> str:
    """
    Build a deterministic canonical comparison key for a phone number.
    - Strips formatting punctuation and decodes percent-encoding.
    - Aligns domestic numbers to E.164 digits ONLY when country_context matches
      and the number does not carry a conflicting explicit '+' country code.
    - Preserves extensions in the comparison key (`<digits>#ext=<ext>`) so
      distinct extensions on the same base number are never collapsed.
    """
    if phone is None or not isinstance(phone, (str, int)):
        return ""

    cleaned = _multi_unquote(str(phone)).replace("\xa0", " ").strip()
    if cleaned.lower().startswith("tel:"):
        cleaned = cleaned[4:].split("?")[0].strip()

    extension: Optional[str] = None
    ext_match = EXTENSION_REGEX.search(cleaned)
    if ext_match:
        extension = ext_match.group(1)
        cleaned = cleaned[:ext_match.start()].strip()

    has_plus = cleaned.startswith("+")
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 7 or len(digits) > 15:
        return ""

    ctx = normalize_country_code(country_context)
    canon_digits = digits

    if has_plus:
        canon_digits = digits
    elif ctx == "IN":
        if len(digits) == 10 and digits[0] in "6789":
            canon_digits = f"91{digits}"
        elif len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
            canon_digits = f"91{digits[1:]}"
        elif len(digits) in (10, 11) and digits.startswith("0") and not digits.startswith("00"):
            canon_digits = f"91{digits[1:]}"
    elif ctx == "US":
        if len(digits) == 10 and digits[0] in "23456789":
            canon_digits = f"1{digits}"
    elif ctx == "UK":
        if len(digits) in (10, 11) and digits.startswith("0") and not digits.startswith("00"):
            canon_digits = f"44{digits[1:]}"

    if extension:
        return f"{canon_digits}#ext={extension}"
    return canon_digits


def choose_preferred_phone_display(existing: str, candidate: str) -> str:
    """Prefer well-formatted international ('+CC-...') display over domestic formatting."""
    ex = (existing or "").strip()
    cand = (candidate or "").strip()
    if not ex:
        return cand
    if not cand:
        return ex
    ex_plus = ex.startswith("+")
    cand_plus = cand.startswith("+")
    if cand_plus and not ex_plus:
        return cand
    if ex_plus and not cand_plus:
        return ex
    if "-" in cand and "-" not in ex:
        return cand
    return ex


def canonicalize_website(url: Optional[str]) -> Optional[str]:
    """
    Canonicalize a website URL: normalize scheme/hostname casing, strip default
    ports, remove safe tracking query parameters, and strip trailing slashes on
    root/non-root paths while preserving meaningful paths and non-tracking params.
    """
    if not url or not isinstance(url, str):
        return None
    raw = _multi_unquote(url).strip()
    if not raw:
        return None
    if not raw.lower().startswith(("http://", "https://")):
        raw = f"https://{raw}"
    try:
        parts = urlsplit(raw)
    except Exception:
        return None

    scheme = (parts.scheme or "https").lower()
    host = (parts.netloc or "").lower()
    if host.endswith(":80") and scheme == "http":
        host = host[:-3]
    elif host.endswith(":443") and scheme == "https":
        host = host[:-4]
    if not host:
        return None

    path = parts.path.rstrip("/")
    kept_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in TRACKING_QUERY_PARAMS
    ]
    query_str = urlencode(sorted(kept_query), doseq=True) if kept_query else ""
    return urlunsplit((scheme, host, path, query_str, ""))


def website_comparison_key(url: Optional[str]) -> Optional[str]:
    """
    Return a scheme-normalized comparison key for websites (treats http/https and
    leading www. equivalently for deduplication while preserving distinct paths/queries).
    """
    canon = canonicalize_website(url)
    if not canon:
        return None
    parts = urlsplit(canon)
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return urlunsplit(("https", host, parts.path, parts.query, ""))


def canonicalize_social_url(
    raw_url: Optional[str],
) -> Optional[Tuple[SocialPlatform, str, Optional[str]]]:
    """
    Parse, validate, and canonicalize recognized corporate social profile URLs,
    stripping tracking query parameters, trailing slashes, and normalizing hostnames.
    """
    if not raw_url or not isinstance(raw_url, str):
        return None

    cleaned = raw_url.strip()
    if not cleaned:
        return None

    try:
        parts = urlsplit(cleaned)
    except Exception:
        return None

    host = parts.netloc.lower().split(":")[0]
    path = parts.path.rstrip("/")
    path_segments = [s for s in path.split("/") if s]

    # 1. LinkedIn
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if len(path_segments) >= 2 and path_segments[0].lower() in ("company", "school"):
            handle = path_segments[1].lower()
            clean_url = f"https://www.linkedin.com/{path_segments[0].lower()}/{handle}"
            return SocialPlatform.LINKEDIN, clean_url, handle
        return None

    # 2. Facebook
    if host in ("facebook.com", "fb.com", "fb.me") or host.endswith(".facebook.com"):
        if len(path_segments) >= 1:
            first_seg = path_segments[0].lower()
            if first_seg not in SOCIAL_EXCLUDED_PATHS and not first_seg.startswith("sharer"):
                handle = first_seg
                clean_url = f"https://www.facebook.com/{handle}"
                return SocialPlatform.FACEBOOK, clean_url, handle
        return None

    # 3. Instagram
    if host == "instagram.com" or host.endswith(".instagram.com"):
        if len(path_segments) >= 1:
            first_seg = path_segments[0].lower()
            if first_seg not in ("p", "reel", "explore", "accounts", "developer", "tv"):
                handle = first_seg.lstrip("@")
                clean_url = f"https://www.instagram.com/{handle}"
                return SocialPlatform.INSTAGRAM, clean_url, handle
        return None

    # 4. YouTube
    if host in ("youtube.com", "youtu.be") or host.endswith(".youtube.com"):
        if len(path_segments) >= 1:
            first_seg = path_segments[0]
            first_seg_lower = first_seg.lower()
            if first_seg_lower not in SOCIAL_EXCLUDED_PATHS:
                if first_seg.startswith("@"):
                    handle = first_seg.lstrip("@")
                    clean_url = f"https://www.youtube.com/@{handle}"
                    return SocialPlatform.YOUTUBE, clean_url, handle
                elif first_seg_lower in ("c", "channel", "user") and len(path_segments) >= 2:
                    handle = path_segments[1]
                    clean_url = f"https://www.youtube.com/{first_seg_lower}/{handle}"
                    return SocialPlatform.YOUTUBE, clean_url, handle
        return None

    # 5. X / Twitter
    if host in ("twitter.com", "x.com") or host.endswith(".twitter.com") or host.endswith(".x.com"):
        if len(path_segments) >= 1:
            first_seg = path_segments[0].lower()
            if first_seg not in SOCIAL_EXCLUDED_PATHS and first_seg not in ("i", "intent", "share"):
                handle = first_seg.lstrip("@")
                clean_url = f"https://x.com/{handle}"
                return SocialPlatform.TWITTER_X, clean_url, handle
        return None

    return None


def canonicalize_social_key(url: Optional[str]) -> Optional[str]:
    """Return canonical social URL string for comparison, falling back to canonical website."""
    parsed = canonicalize_social_url(url)
    if parsed:
        return parsed[1]
    return website_comparison_key(url)

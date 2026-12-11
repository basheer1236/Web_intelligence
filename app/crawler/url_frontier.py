"""
app/crawler/url_frontier.py
Bounded URL frontier with origin validation, cycle prevention, tracking parameter removal,
and crawl-trap mitigation.
"""

from collections import deque
import re
from typing import Deque, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from app.core.security.url_guardrails import (
    are_origins_interchangeable,
    extract_canonical_origin,
    normalize_url,
)

# Common analytics, ad-tracking, and session query parameters to strip
TRACKING_PARAMS: Set[str] = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "gclid", "fbclid", "msclkid", "dclid", "_ga", "_gl", "mc_eid", "mc_cid",
    "ref", "source", "session_id", "sessionid", "sid", "phpsessid", "jsessionid",
}

# Non-HTML static assets and binary extensions that must not be queued
IGNORED_EXTENSIONS: Set[str] = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".tar", ".gz", ".7z", ".rar", ".exe", ".bin", ".dmg", ".iso",
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".ico", ".tiff",
    ".mp3", ".mp4", ".avi", ".mov", ".wmv", ".flv", ".webm", ".mkv",
    ".css", ".js", ".json", ".xml", ".rss", ".atom", ".woff", ".woff2", ".ttf", ".eot",
}

# Pagination query parameters
PAGINATION_KEYS: Set[str] = {"page", "p", "pg", "pagenum", "offset", "start"}

# Tier 1: Identity, Contact & Leadership paths (highest priority)
TIER1_PRIORITY_KEYWORDS: Tuple[str, ...] = (
    "contact", "contact-us", "reach", "reach-us", "touch", "get-in-touch",
    "about", "about-us", "about-company", "who-we-are", "our-story", "story",
    "our-business", "company", "company-profile", "corporate", "profile",
    "overview", "history", "heritage", "background",
    "leadership", "our-team", "team", "management", "directors", "board", "board-of-directors",
    "founder", "founders", "executive", "executives", "people", "key-management", "governance",
    "locations", "office", "branches",
)

# Tier 2: Offerings, Capabilities, Certifications, Markets & Industry paths
TIER2_PRIORITY_KEYWORDS: Tuple[str, ...] = (
    "product", "products", "service", "services", "solution", "solutions",
    "offerings", "capabilities", "manufacturing", "facilities", "factory", "plant",
    "infrastructure", "production", "quality", "certifications", "certification",
    "standards", "iso", "markets", "export", "exports", "global-presence",
    "technolog", "technology", "industr", "industries",
)

# Combined high-priority vocabulary for backward compatibility
HIGH_PRIORITY_KEYWORDS: Tuple[str, ...] = TIER1_PRIORITY_KEYWORDS + TIER2_PRIORITY_KEYWORDS


class URLFrontier:
    """
    Manages URL discovery, validation, deduplication, and scheduling for a single company crawl.
    Strictly confines all discovered links within the approved canonical origin boundary.
    Prioritizes high-value corporate identity and contact pages over deep item listings.
    """

    def __init__(
        self,
        canonical_origin: str,
        allow_www_apex: bool = True,
        max_depth: int = 2,
        strip_tracking: bool = True,
    ):
        self.canonical_origin = canonical_origin.lower().rstrip("/")
        self.allow_www_apex = allow_www_apex
        self.max_depth = max_depth
        self.strip_tracking = strip_tracking

        self._priority_queue: Deque[Tuple[str, int]] = deque()
        self._tier2_queue: Deque[Tuple[str, int]] = deque()
        self._queue: Deque[Tuple[str, int]] = deque()
        self._queued_or_visited: Set[str] = set()
        self._visited: Set[str] = set()

    def clean_and_normalize(self, raw_url: str, base_url: Optional[str] = None) -> Optional[str]:
        """
        Cleans and normalizes a candidate URL:
        1. Resolves relative URLs against base_url.
        2. Drops fragment identifiers (#).
        3. Normalizes scheme and host casing.
        4. Strips tracking and session parameters.
        5. Orders query parameters deterministically.
        6. Removes trailing slashes on non-root paths for deduplication.
        """
        if not raw_url or not isinstance(raw_url, str):
            return None

        stripped = raw_url.strip()
        if not stripped or stripped.startswith(("javascript:", "mailto:", "tel:", "data:", "about:")):
            return None

        # Resolve relative URLs
        if base_url:
            resolved = urljoin(base_url, stripped)
        else:
            resolved = stripped

        try:
            parsed = urlsplit(resolved)
        except Exception:
            return None

        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            return None

        hostname = (parsed.hostname or "").lower()
        if not hostname:
            return None

        # Disallow non-HTML binary/asset extensions in path
        path = parsed.path or "/"
        clean_path = path.lower()
        for ext in IGNORED_EXTENSIONS:
            if clean_path.endswith(ext):
                return None

        # Normalize port
        port = parsed.port
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None

        netloc = f"{hostname}:{port}" if port else hostname

        # Normalize query parameters
        clean_query = ""
        if parsed.query:
            query_pairs = parse_qsl(parsed.query, keep_blank_values=False)
            filtered_pairs = []
            for k, v in query_pairs:
                k_lower = k.lower()
                # Strip tracking parameters
                if self.strip_tracking and (k_lower in TRACKING_PARAMS or k_lower.startswith("utm_")):
                    continue
                # Bounded pagination: do not follow deep pagination loops (e.g. page > 3)
                if k_lower in PAGINATION_KEYS:
                    try:
                        val_num = int(v)
                        if val_num > 3:
                            return None
                    except ValueError:
                        pass
                filtered_pairs.append((k, v))

            # Deterministic sorting
            filtered_pairs.sort(key=lambda x: (x[0], x[1]))
            clean_query = urlencode(filtered_pairs)

        # Normalize path trailing slashes (e.g. /about/ -> /about, but / stays /)
        norm_path = path
        if len(norm_path) > 1 and norm_path.endswith("/"):
            norm_path = norm_path.rstrip("/")

        return urlunsplit((scheme, netloc, norm_path, clean_query, ""))

    def is_within_boundary(self, target_url: str) -> bool:
        """
        Verifies that target_url strictly belongs to the allowed canonical origin
        or permitted apex/WWW equivalent.
        """
        try:
            target_origin = extract_canonical_origin(target_url)
            return are_origins_interchangeable(
                self.canonical_origin,
                target_origin,
                allow_www_apex=self.allow_www_apex,
            )
        except Exception:
            return False

    def is_crawl_trap(self, url: str) -> bool:
        """
        Detects repetitive URL segments, cyclic patterns, and infinite nesting:
        - Excessive slash depth (> 6).
        - Immediate consecutive duplicates (e.g., /category/category/).
        - Repeated non-numeric segments across the path (e.g., /en/de/en/de/, /products/item/products/).
        Preserves legitimate non-repeating paths, including multilingual prefixes (e.g. /en/about-us, /de/products).
        """
        try:
            parsed = urlsplit(url)
            segments = [seg for seg in parsed.path.strip("/").split("/") if seg]
            if len(segments) > 6:
                return True

            # 1. Immediate consecutive duplicates
            for i in range(len(segments) - 1):
                if segments[i] == segments[i + 1]:
                    return True

            # 2. Repeated non-numeric segments (e.g. /en/de/en/de/ or /catalog/sub/catalog/)
            for seg in segments:
                if not seg.isdigit() and segments.count(seg) >= 2:
                    return True

            return False
        except Exception:
            return True

    def enqueue(
        self,
        url: str,
        depth: int,
        base_url: Optional[str] = None,
        anchor_text: Optional[str] = None,
    ) -> bool:
        """
        Evaluates, validates, and enqueues a URL:
        Returns True if enqueued, False if rejected or already known.
        Scores relevance using both URL path segments and link anchor text.
        """
        if depth > self.max_depth:
            return False

        normalized = self.clean_and_normalize(url, base_url=base_url)
        if not normalized:
            return False

        if not self.is_within_boundary(normalized):
            return False

        if self.is_crawl_trap(normalized):
            return False

        if normalized in self._queued_or_visited:
            return False

        self._queued_or_visited.add(normalized)
        
        # Check priority using path segments and anchor text tokens
        is_tier1 = (depth == 0)
        is_tier2 = False
        if not is_tier1:
            try:
                p_path = urlsplit(normalized).path.lower()
                segments = [s for s in p_path.split("/") if s]
                seg_tokens = set()
                for seg in segments:
                    seg_tokens.add(seg)
                    seg_tokens.update(t for t in re.split(r"[-_]+", seg) if t)
                anchor_low = re.sub(r"\s+", " ", (anchor_text or "")).strip().lower()
                anchor_slug = anchor_low.replace(" ", "-")
                anchor_tokens = {t for t in re.split(r"[\s\-_/|,]+", anchor_low) if t}
                if anchor_slug:
                    anchor_tokens.add(anchor_slug)
                all_tokens = seg_tokens | anchor_tokens
                is_tier1 = any(
                    k in all_tokens or (len(k) >= 5 and any(s.startswith(k) for s in segments))
                    for k in TIER1_PRIORITY_KEYWORDS
                )
                if not is_tier1:
                    is_tier2 = any(
                        k in all_tokens or (len(k) >= 5 and any(s.startswith(k) for s in segments))
                        for k in TIER2_PRIORITY_KEYWORDS
                    )
            except Exception:
                is_tier1 = False

        if is_tier1:
            self._priority_queue.append((normalized, depth))
        elif is_tier2:
            self._tier2_queue.append((normalized, depth))
        else:
            self._queue.append((normalized, depth))
        return True

    def dequeue(self) -> Optional[Tuple[str, int]]:
        """Pulls the next scheduled (url, depth) from Tier 1, Tier 2, or standard queue."""
        if self._priority_queue:
            item = self._priority_queue.popleft()
        elif self._tier2_queue:
            item = self._tier2_queue.popleft()
        elif self._queue:
            item = self._queue.popleft()
        else:
            return None
        self._visited.add(item[0])
        return item

    def is_empty(self) -> bool:
        """Checks if all priority and standard queues are empty."""
        return len(self._priority_queue) == 0 and len(self._tier2_queue) == 0 and len(self._queue) == 0

    @property
    def total_queued_or_visited(self) -> int:
        return len(self._queued_or_visited)

    @property
    def total_visited(self) -> int:
        return len(self._visited)

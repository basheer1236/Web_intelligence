"""
app/crawler/sitemap.py
Bounded sitemap.xml and sitemap-index parser for Phase 2 crawl discovery.
Strictly enforces canonical origin boundaries, max sitemap fetches, and max URL caps.
"""

import logging
from typing import Callable, List, Optional, Set
import xml.etree.ElementTree as ET

from app.core.security.url_guardrails import are_origins_interchangeable, extract_canonical_origin

logger = logging.getLogger(__name__)


def parse_sitemap_xml(xml_text: str, max_urls: int = 50) -> tuple[List[str], List[str]]:
    """
    Parses a sitemap XML or sitemapindex XML document.
    Returns (page_urls, child_sitemap_urls).
    """
    page_urls: List[str] = []
    child_sitemaps: List[str] = []
    if not xml_text or not xml_text.strip():
        return page_urls, child_sitemaps

    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError as exc:
        logger.debug("Invalid sitemap XML ignored: %s", exc)
        return page_urls, child_sitemaps

    def _local_tag(tag: str) -> str:
        return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()

    root_name = _local_tag(root.tag)
    if root_name == "sitemapindex":
        for elem in root:
            if _local_tag(elem.tag) == "sitemap":
                for child in elem:
                    if _local_tag(child.tag) == "loc" and child.text:
                        loc = child.text.strip()
                        if loc:
                            child_sitemaps.append(loc)
                            if len(child_sitemaps) >= 5:
                                return page_urls, child_sitemaps
    elif root_name == "urlset":
        for elem in root:
            if _local_tag(elem.tag) == "url":
                for child in elem:
                    if _local_tag(child.tag) == "loc" and child.text:
                        loc = child.text.strip()
                        if loc:
                            page_urls.append(loc)
                            if len(page_urls) >= max_urls:
                                return page_urls, child_sitemaps

    return page_urls, child_sitemaps


class SitemapDiscoverer:
    """
    Bounded sitemap discoverer that extracts high-value URLs from robots.txt
    Sitemap directives or /sitemap.xml without unbounded crawling.
    """

    def __init__(
        self,
        session: object,
        user_agent: str,
        max_sitemap_fetches: int = 2,
        max_urls: int = 40,
    ):
        self.session = session
        self.user_agent = user_agent
        self.max_sitemap_fetches = max_sitemap_fetches
        self.max_urls = max_urls

    def discover_urls(
        self,
        canonical_origin: str,
        robots_sitemaps: Optional[List[str]] = None,
        get_remaining_budget: Optional[Callable[[], float]] = None,
        allow_www_apex: bool = True,
    ) -> List[str]:
        """Fetches up to max_sitemap_fetches sitemaps and returns unique same-origin URLs."""
        candidates: List[str] = []
        seen_sitemaps: Set[str] = set()
        for sm in (robots_sitemaps or []):
            sm_clean = sm.strip()
            if sm_clean and sm_clean not in seen_sitemaps:
                seen_sitemaps.add(sm_clean)
                candidates.append(sm_clean)

        if not candidates:
            default_sm = f"{canonical_origin.rstrip('/')}/sitemap.xml"
            candidates.append(default_sm)

        discovered: List[str] = []
        seen_urls: Set[str] = set()
        fetches = 0

        queue = list(candidates)
        while queue and fetches < self.max_sitemap_fetches and len(discovered) < self.max_urls:
            if get_remaining_budget is not None and get_remaining_budget() <= 1.0:
                break

            sm_url = queue.pop(0)
            sm_origin = extract_canonical_origin(sm_url)
            if not sm_origin or not are_origins_interchangeable(
                canonical_origin, sm_origin, allow_www_apex=allow_www_apex
            ):
                continue

            fetches += 1
            try:
                rem = get_remaining_budget() if get_remaining_budget is not None else 5.0
                resp = self.session.get(
                    sm_url,
                    headers={
                        "User-Agent": self.user_agent,
                        "Accept": "application/xml,text/xml;q=0.9,*/*;q=0.8",
                    },
                    allow_redirects=True,
                    total_timeout=min(5.0, max(0.5, rem)),
                )
            except Exception as exc:
                logger.debug("Sitemap fetch failed for %s: %s", sm_url, exc)
                continue

            if getattr(resp, "status_code", 0) != 200:
                continue

            page_urls, child_sitemaps = parse_sitemap_xml(getattr(resp, "text", "") or "", max_urls=self.max_urls)
            for child_sm in child_sitemaps:
                if child_sm not in seen_sitemaps and len(queue) < self.max_sitemap_fetches:
                    seen_sitemaps.add(child_sm)
                    queue.append(child_sm)

            for u in page_urls:
                if u not in seen_urls:
                    seen_urls.add(u)
                    discovered.append(u)
                    if len(discovered) >= self.max_urls:
                        break

        return discovered

"""
app/crawler/html_extractor.py
Lightweight, deterministic HTML parser and metadata extractor.
Extracts title, meta descriptions, headings, outbound links, anchor text,
and clean body text snippets without external dependencies.
"""

import hashlib
from html.parser import HTMLParser
import re
from typing import Dict, List, Optional, Set, Tuple, Union
from urllib.parse import urljoin


# HTML tags whose content should be completely excluded from DOM processing
IGNORED_TAGS: Set[str] = {
    "style", "noscript", "svg"
}

HEADING_TAGS: Set[str] = {"h1", "h2", "h3"}


class _ExtractorParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url

        self.title: Optional[str] = None
        self.meta_description: Optional[str] = None
        self.meta_tags: Dict[str, str] = {}
        self.headings: List[str] = []
        self.links: List[Tuple[str, str]] = []  # (resolved_url, anchor_text)
        self.body_text_parts: List[str] = []
        self.script_sources: List[str] = []
        self.raw_json_ld_blocks: List[str] = []
        self.dom_markers: Set[str] = set()

        self._current_tag: Optional[str] = None
        self._current_anchor_href: Optional[str] = None
        self._current_anchor_text: List[str] = []
        self._current_heading_tag: Optional[str] = None
        self._current_heading_text: List[str] = []
        self._in_title = False
        self._in_script = False
        self._in_json_ld = False
        self._current_json_ld_text: List[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]):
        tag_lower = tag.lower()

        # Extract DOM markers for technology fingerprinting (even on structural tags)
        for attr_k, attr_v in attrs:
            k_lower = attr_k.lower()
            val = (attr_v or "").strip()
            if k_lower in ("data-wf-page", "data-wf-site", "data-reactroot", "ng-app", "ng-controller"):
                self.dom_markers.add(k_lower)
            elif k_lower == "ng-version":
                self.dom_markers.add(f"ng-version={val}" if val else "ng-version")
            elif k_lower.startswith("data-v-"):
                self.dom_markers.add("data-v-")
            elif k_lower.startswith("data-drupal-"):
                self.dom_markers.add(k_lower)
            elif k_lower.startswith("data-shopify"):
                self.dom_markers.add("data-shopify")

            if k_lower == "id" and val:
                val_lower = val.lower()
                if val in ("__next", "__NEXT_DATA__"):
                    self.dom_markers.add(val)
                elif val_lower.startswith("shopify-section"):
                    self.dom_markers.add("shopify-section")
                elif "hs-script" in val_lower:
                    self.dom_markers.add("hs-script-loader")
                elif "gtm" in val_lower or "google-tag" in val_lower:
                    self.dom_markers.add(val)

            if k_lower == "class" and val:
                for c in val.split():
                    c_lower = c.lower()
                    if c_lower in ("w-nav", "w-slider", "w-dropdown"):
                        self.dom_markers.add(c_lower)
                    elif "woocommerce" in c_lower:
                        self.dom_markers.add("woocommerce")
                    elif "wp-content" in c_lower or "wp-includes" in c_lower:
                        self.dom_markers.add(c_lower)

            if k_lower == "type" and val == "text/x-magento-init":
                self.dom_markers.add("text/x-magento-init")

        if tag_lower in IGNORED_TAGS:
            self._ignored_depth += 1
            return

        if self._ignored_depth > 0:
            return

        attr_dict = {k.lower(): v for k, v in attrs if v is not None}

        if tag_lower == "script":
            self._in_script = True
            src = attr_dict.get("src")
            if src:
                self.script_sources.append(urljoin(self.base_url, src.strip()))
            script_type = attr_dict.get("type", "").lower()
            if "application/ld+json" in script_type:
                self._in_json_ld = True
                self._current_json_ld_text = []
            return

        if tag_lower == "title":
            self._in_title = True
        elif tag_lower == "meta":
            name = attr_dict.get("name", "").strip().lower()
            prop = attr_dict.get("property", "").strip().lower()
            http_eq = attr_dict.get("http-equiv", "").strip().lower()
            content = attr_dict.get("content", "").strip()

            key = name or prop or http_eq
            if key and content:
                self.meta_tags[key] = content
                if (key == "description" or key in ("og:description", "twitter:description")) and not self.meta_description:
                    self.meta_description = content
        elif tag_lower in HEADING_TAGS:
            self._current_heading_tag = tag_lower
            self._current_heading_text = []
        elif tag_lower == "a":
            href = attr_dict.get("href")
            if href:
                self._current_anchor_href = href.strip()
                self._current_anchor_text = []

    def handle_endtag(self, tag: str):
        tag_lower = tag.lower()

        if tag_lower in IGNORED_TAGS:
            if self._ignored_depth > 0:
                self._ignored_depth -= 1
            return

        if self._ignored_depth > 0:
            return

        if tag_lower == "script":
            if self._in_json_ld:
                block_str = "".join(self._current_json_ld_text).strip()
                if block_str:
                    self.raw_json_ld_blocks.append(block_str)
                self._in_json_ld = False
                self._current_json_ld_text = []
            self._in_script = False
            return

        if tag_lower == "title":
            self._in_title = False
        elif tag_lower in HEADING_TAGS and self._current_heading_tag == tag_lower:
            full_text = " ".join("".join(self._current_heading_text).split())
            if full_text:
                self.headings.append(full_text)
            self._current_heading_tag = None
            self._current_heading_text = []
        elif tag_lower == "a" and self._current_anchor_href:
            anchor_text = " ".join("".join(self._current_anchor_text).split())
            resolved = urljoin(self.base_url, self._current_anchor_href)
            self.links.append((resolved, anchor_text))
            self._current_anchor_href = None
            self._current_anchor_text = []

    def handle_data(self, data: str):
        if self._ignored_depth > 0:
            return

        if self._in_json_ld:
            self._current_json_ld_text.append(data)
            return

        if self._in_script:
            return

        text = data.strip()
        if not text:
            return

        if self._in_title:
            if self.title is None:
                self.title = text
            else:
                self.title += f" {text}"

        if self._current_heading_tag:
            self._current_heading_text.append(data)

        if self._current_anchor_href:
            self._current_anchor_text.append(data)

        # Body snippet collection
        self.body_text_parts.append(text)


class DeterministicHTMLExtractor:
    """
    Safely parses HTML content and extracts signals for classification, link discovery,
    and structured intelligence metadata (JSON-LD, meta tags, scripts).
    """

    @staticmethod
    def compute_sha256(content: bytes) -> str:
        """Calculates SHA-256 checksum of raw response bytes."""
        return hashlib.sha256(content).hexdigest()

    @classmethod
    def extract(
        cls,
        html_text: Union[str, bytes],
        base_url: str,
        max_snippet_length: int = 1000,
        parser_override: Optional[str] = None,
    ) -> Dict:
        """
        Extracts metadata, headings, outbound links, and snippet from already-fetched HTML.
        Routes to the configured parser via HTMLParserFactory (WEBSITE_HTML_PARSER).
        Fails safely on corrupt or truncated HTML.
        """
        from app.crawler.parsers.factory import HTMLParserFactory

        return HTMLParserFactory.parse(
            html_input=html_text,
            base_url=base_url,
            max_snippet_length=max_snippet_length,
            parser_override=parser_override,
        )


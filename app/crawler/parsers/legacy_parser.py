"""
app/crawler/parsers/legacy_parser.py
Legacy HTMLParser adapter preserving Agent 2's baseline deterministic extraction behavior.
"""

from html.parser import HTMLParser
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple, Union
from urllib.parse import urljoin

from app.crawler.parsers.base import BaseHTMLParserAdapter, normalize_html_input

IGNORED_TAGS: Set[str] = {"style", "noscript", "svg"}
HEADING_TAGS: Set[str] = {"h1", "h2", "h3"}


class _ExtractorParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url

        self.title: Optional[str] = None
        self.meta_description: Optional[str] = None
        self.meta_tags: Dict[str, str] = {}
        self.headings: List[str] = []
        self.links: List[Tuple[str, str]] = []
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
            src = attr_dict.get("src") or attr_dict.get("data-src") or attr_dict.get("data-lazy-src")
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

        self.body_text_parts.append(text)


class LegacyHTMLParserAdapter(BaseHTMLParserAdapter):
    """Adapter wrapping Python's built-in html.parser.HTMLParser."""

    parser_name: str = "legacy"

    def parse(
        self,
        html_input: Union[str, bytes],
        base_url: str,
        max_snippet_length: int = 1000,
    ) -> Dict[str, Any]:
        html_text = normalize_html_input(html_input)
        parser = _ExtractorParser(base_url)
        try:
            parser.feed(html_text)
            parser.close()
        except Exception:
            pass

        full_body_text = " ".join(parser.body_text_parts)
        cleaned_body = re.sub(r"\s+", " ", full_body_text).strip()
        snippet = cleaned_body[:max_snippet_length] if cleaned_body else ""

        parsed_json_ld: List[Dict[str, Any]] = []
        for raw_block in parser.raw_json_ld_blocks:
            try:
                data = json.loads(raw_block)
                if isinstance(data, dict):
                    parsed_json_ld.append(data)
                elif isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict):
                            parsed_json_ld.append(item)
            except Exception:
                pass

        return {
            "title": parser.title.strip() if parser.title else None,
            "meta_description": parser.meta_description,
            "headings": parser.headings[:15],
            "links": parser.links,
            "snippet": snippet,
            "meta_tags": parser.meta_tags,
            "json_ld_blocks": parsed_json_ld,
            "script_sources": parser.script_sources[:100],
            "stylesheet_urls": [],
            "inline_script_snippets": [],
            "html_comments": [],
            "clean_body_text": cleaned_body,
            "dom_markers": sorted(parser.dom_markers),
            "structured_sections": {},
        }

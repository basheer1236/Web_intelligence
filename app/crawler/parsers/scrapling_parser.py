"""
app/crawler/parsers/scrapling_parser.py
In-memory Scrapling Selector HTML parser adapter for Agent 2.
Strictly parses already-fetched HTML using scrapling.Selector (lxml-backed).
Never performs network requests or browser automation.
"""

import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple, Union
from urllib.parse import urljoin

from scrapling import Selector

from app.crawler.parsers.base import BaseHTMLParserAdapter, normalize_html_input

IGNORED_TEXT_TAGS: Tuple[str, ...] = ("script", "style", "noscript", "svg")


def _clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _extract_node_text(node: Any, ignore_tags: Tuple[str, ...] = IGNORED_TEXT_TAGS) -> str:
    try:
        raw = node.get_all_text(separator=" ", strip=True, ignore_tags=ignore_tags)
        return _clean_ws(raw or "")
    except TypeError:
        raw = node.get_all_text(separator=" ", strip=True)
        return _clean_ws(raw or "")
    except Exception:
        return ""


class ScraplingHTMLParserAdapter(BaseHTMLParserAdapter):
    """
    Scrapling Selector adapter for deterministic, resilient in-memory HTML parsing.
    Handles malformed HTML, CSS/XPath queries, structured DOM sections, and technology evidence.
    """

    parser_name: str = "scrapling"

    def parse(
        self,
        html_input: Union[str, bytes],
        base_url: str,
        max_snippet_length: int = 1000,
    ) -> Dict[str, Any]:
        html_text = normalize_html_input(html_input)
        if not html_text or not html_text.strip():
            return self._empty_result()

        sel = Selector(html_text)

        # 1. Title
        title_parts = [t.strip() for t in sel.css("title::text").getall() if t and t.strip()]
        title: Optional[str] = _clean_ws(" ".join(title_parts)) if title_parts else None

        # 2. Meta tags & meta description
        meta_tags: Dict[str, str] = {}
        meta_description: Optional[str] = None
        for meta_el in sel.css("meta"):
            attrib = meta_el.attrib or {}
            name = str(attrib.get("name") or "").strip().lower()
            prop = str(attrib.get("property") or "").strip().lower()
            http_eq = str(attrib.get("http-equiv") or "").strip().lower()
            content = str(attrib.get("content") or "").strip()

            key = name or prop or http_eq
            if key and content:
                meta_tags[key] = content
                if (key == "description" or key in ("og:description", "twitter:description")) and not meta_description:
                    meta_description = content

        # 3. Headings (h1, h2, h3)
        headings: List[str] = []
        for h_el in sel.css("h1, h2, h3"):
            h_text = _extract_node_text(h_el)
            if h_text:
                headings.append(h_text)
            if len(headings) >= 15:
                break

        # 4. Outbound links
        links: List[Tuple[str, str]] = []
        for a_el in sel.css("a[href]"):
            href = str((a_el.attrib or {}).get("href") or "").strip()
            if not href:
                continue
            anchor_text = _extract_node_text(a_el)
            resolved = urljoin(base_url, href)
            links.append((resolved, anchor_text))

        # 5. Scripts (external src, JSON-LD, bounded inline snippets)
        script_sources: List[str] = []
        json_ld_blocks: List[Dict[str, Any]] = []
        inline_script_snippets: List[str] = []

        for s_el in sel.css("script"):
            attrib = s_el.attrib or {}
            src = str(
                attrib.get("src")
                or attrib.get("data-src")
                or attrib.get("data-lazy-src")
                or attrib.get("data-original")
                or ""
            ).strip()
            script_type = str(attrib.get("type") or "").strip().lower()

            if src and len(script_sources) < 100:
                script_sources.append(urljoin(base_url, src))

            raw_script_text = "".join(s_el.css("::text").getall() or []).strip()
            if not raw_script_text:
                continue

            if "application/ld+json" in script_type:
                try:
                    data = json.loads(raw_script_text)
                    if isinstance(data, dict):
                        json_ld_blocks.append(data)
                    elif isinstance(data, list):
                        for item in data:
                            if isinstance(item, dict):
                                json_ld_blocks.append(item)
                except Exception:
                    pass
            elif not src and len(inline_script_snippets) < 40:
                inline_script_snippets.append(raw_script_text[:1500])

        # 6. Stylesheet URLs
        stylesheet_urls: List[str] = []
        for link_el in sel.css("link[href]"):
            attrib = link_el.attrib or {}
            href = str(attrib.get("href") or "").strip()
            rel = str(attrib.get("rel") or "").strip().lower()
            as_attr = str(attrib.get("as") or "").strip().lower()
            if not href:
                continue
            if "stylesheet" in rel or as_attr == "style" or ".css" in href.lower().split("?")[0]:
                resolved_css = urljoin(base_url, href)
                if resolved_css not in stylesheet_urls:
                    stylesheet_urls.append(resolved_css)
                if len(stylesheet_urls) >= 60:
                    break

        # 7. HTML Comments (bounded; Selector strips comments by default, so extract deterministically)
        html_comments: List[str] = []
        for c_raw in re.findall(r"<!--(.*?)-->", html_text, flags=re.DOTALL):
            c_clean = _clean_ws(str(c_raw))
            if c_clean:
                html_comments.append(c_clean[:300])
            if len(html_comments) >= 30:
                break

        # 8. DOM Markers (preserving all legacy markers + enhanced framework markers)
        dom_markers = self._collect_dom_markers(sel)

        # 9. Clean body text & snippet (ignoring script, style, noscript, svg)
        body_nodes = sel.css("body")
        if body_nodes:
            cleaned_body = _extract_node_text(body_nodes[0], ignore_tags=IGNORED_TEXT_TAGS)
        else:
            cleaned_body = _extract_node_text(sel, ignore_tags=IGNORED_TEXT_TAGS)

        snippet = cleaned_body[:max_snippet_length] if cleaned_body else ""

        # 10. Structured DOM sections for enhanced downstream content extraction
        structured_sections = self._collect_structured_sections(sel, base_url)

        return {
            "title": title,
            "meta_description": meta_description,
            "headings": headings,
            "links": links,
            "snippet": snippet,
            "meta_tags": meta_tags,
            "json_ld_blocks": json_ld_blocks,
            "script_sources": script_sources,
            "stylesheet_urls": stylesheet_urls,
            "inline_script_snippets": inline_script_snippets,
            "html_comments": html_comments,
            "clean_body_text": cleaned_body,
            "dom_markers": sorted(dom_markers),
            "structured_sections": structured_sections,
        }

    @staticmethod
    def _empty_result() -> Dict[str, Any]:
        return {
            "title": None,
            "meta_description": None,
            "headings": [],
            "links": [],
            "snippet": "",
            "meta_tags": {},
            "json_ld_blocks": [],
            "script_sources": [],
            "stylesheet_urls": [],
            "inline_script_snippets": [],
            "html_comments": [],
            "clean_body_text": "",
            "dom_markers": [],
            "structured_sections": {},
        }

    @staticmethod
    def _collect_dom_markers(sel: Selector) -> Set[str]:
        markers: Set[str] = set()
        for el in sel.xpath("//*[@id or @class or @data-wf-page or @data-wf-site or @data-reactroot or @data-reactid or @ng-app or @ng-controller or @ng-version or @data-nuxt or @data-n-head or @data-server-rendered or @data-mage-init or @type='text/x-magento-init' or @*[starts-with(name(), 'data-v-') or starts-with(name(), 'data-drupal-') or starts-with(name(), 'data-shopify')]]"):
            attrib = el.attrib or {}
            for attr_k, attr_v in attrib.items():
                k_lower = str(attr_k).lower()
                val = str(attr_v or "").strip()

                if k_lower in (
                    "data-wf-page",
                    "data-wf-site",
                    "data-reactroot",
                    "data-reactid",
                    "ng-app",
                    "ng-controller",
                    "data-nuxt",
                    "data-n-head",
                    "data-server-rendered",
                    "data-mage-init",
                ):
                    markers.add(k_lower)
                elif k_lower == "ng-version":
                    markers.add(f"ng-version={val}" if val else "ng-version")
                elif k_lower.startswith("data-v-"):
                    markers.add("data-v-")
                elif k_lower.startswith("data-drupal-"):
                    markers.add(k_lower)
                elif k_lower.startswith("data-shopify"):
                    markers.add("data-shopify")
                elif k_lower == "id" and val:
                    val_lower = val.lower()
                    if val in ("__next", "__NEXT_DATA__", "__nuxt"):
                        markers.add(val)
                    elif val_lower == "__nuxt":
                        markers.add("__nuxt")
                    elif val_lower.startswith("shopify-section"):
                        markers.add("shopify-section")
                    elif "hs-script" in val_lower:
                        markers.add("hs-script-loader")
                    elif "gtm" in val_lower or "google-tag" in val_lower:
                        markers.add(val)
                elif k_lower == "class" and val:
                    for c in val.split():
                        c_lower = c.lower()
                        if c_lower in ("w-nav", "w-slider", "w-dropdown"):
                            markers.add(c_lower)
                        elif "woocommerce" in c_lower:
                            markers.add("woocommerce")
                        elif "wp-content" in c_lower or "wp-includes" in c_lower:
                            markers.add(c_lower)
                        elif c_lower.startswith("svelte-"):
                            markers.add("svelte-")
                elif k_lower == "type" and val == "text/x-magento-init":
                    markers.add("text/x-magento-init")
        return markers

    @staticmethod
    def _collect_structured_sections(sel: Selector, base_url: str) -> Dict[str, List[str]]:
        def _collect_texts(css_expr: str, limit: int = 10) -> List[str]:
            seen: Set[str] = set()
            items: List[str] = []
            for node in sel.css(css_expr):
                txt = _extract_node_text(node)
                if txt and len(txt) >= 3 and txt not in seen:
                    seen.add(txt)
                    items.append(txt[:1000])
                if len(items) >= limit:
                    break
            return items

        nav_links: List[str] = []
        for a_el in sel.css("nav a[href]")[:30]:
            href = str((a_el.attrib or {}).get("href") or "").strip()
            txt = _extract_node_text(a_el)
            if href:
                nav_links.append(f"{txt} | {urljoin(base_url, href)}" if txt else urljoin(base_url, href))

        return {
            "footer_texts": _collect_texts('footer, [id*="footer"], [class*="footer"]', limit=10),
            "contact_texts": _collect_texts('[id*="contact"], [class*="contact"], [class*="reach-us"]', limit=10),
            "address_texts": _collect_texts('address, [itemtype*="PostalAddress"], [class*="address"], [id*="address"]', limit=10),
            "nav_links": nav_links,
            "product_cards": _collect_texts('[class*="product"], [itemtype*="Product"], [class*="offering"]', limit=20),
            "service_sections": _collect_texts('[class*="service"], [id*="service"], [class*="solution"], [id*="solution"]', limit=20),
            "table_rows": _collect_texts("table tr", limit=30),
        }

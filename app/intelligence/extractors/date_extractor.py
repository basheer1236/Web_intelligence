"""
app/intelligence/extractors/date_extractor.py
Deterministic Website Date Intelligence Extractor.
Extracts, normalizes, and tracks provenance & conflicts for:
- HTML metadata tags
- JSON-LD (top-level, arrays, @graph, nested WebSite/WebPage/Article/Organization)
- HTML <time datetime="..."> and visible publication/update text
- HTTP Last-Modified headers (as RESOURCE_LAST_MODIFIED)
- Copyright year, notice, and holder
"""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import html as html_lib
import re
from typing import Any, Dict, List, Optional, Tuple


class _TimeTagParser(HTMLParser):
    """Lightweight stdlib parser for <time datetime='...'> elements and surrounding text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: List[Tuple[str, str, str]] = []  # (datetime_attr, cls_attr, context_text)
        self._buf: List[str] = []
        self._pre_ctx: str = ""
        self._pending: Optional[Tuple[str, str]] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag.lower() == "time":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            dt_attr = attr_map.get("datetime", "").strip()
            cls_attr = attr_map.get("class", "").strip()
            if dt_attr:
                self._pre_ctx = " ".join("".join(self._buf).split())[-150:]
                self._pending = (dt_attr, cls_attr)
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._pending is not None:
            self._buf.append(data)
        else:
            self._buf.append(data)
            if len(self._buf) > 12:
                self._buf = self._buf[-12:]

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "time" and self._pending is not None:
            dt_attr, cls_attr = self._pending
            ctx = (self._pre_ctx + " " + " ".join("".join(self._buf).split())).strip()[-200:]
            self.results.append((dt_attr, cls_attr, ctx))
            self._pending = None
            self._pre_ctx = ""
            self._buf = []


SOURCE_PRIORITY = {
    "JSON_LD": 1,
    "HTML_META": 2,
    "HTML_TIME": 3,
    "VISIBLE_TEXT": 4,
    "HTTP_LAST_MODIFIED": 5,
    "COPYRIGHT_TEXT": 6,
}

PUB_META_KEYS = (
    "article:published_time",
    "og:published_time",
    "pubdate",
    "publish_date",
    "date",
    "dc.date",
    "dcterms.date",
    "sailthru.date",
)

MOD_META_KEYS = (
    "article:modified_time",
    "og:updated_time",
    "last-modified",
    "modified_time",
    "dc.modified",
    "dcterms.modified",
    "revision",
)

_SITE_ENTITY_TYPES = frozenset({"website", "webpage", "organization", "corporation", "localbusiness"})
_ARTICLE_ENTITY_TYPES = frozenset({"article", "blogposting", "newsarticle", "report", "techarticle"})
_SKIP_ENTITY_TYPES = frozenset({"event", "review", "product", "offer", "aggregaterating", "person"})

_MONTH_DATE_RE = re.compile(
    r"\b(\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{4}|"
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+\d{4}|"
    r"\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?)\b",
    re.IGNORECASE,
)

_AMBIGUOUS_SLASH_RE = re.compile(r"^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$")
_EVENT_PRODUCT_CONTEXT_RE = re.compile(r"\b(expo|conference|webinar|event|trade\s*show|launch|shipping|delivery|valid\s*until|copyright)\b", re.IGNORECASE)


def normalize_date_value(raw_value: Optional[str]) -> Tuple[Optional[str], str]:
    """
    Normalizes a raw date string without inventing a timezone or guessing ambiguous formats.
    Returns (normalized_value, verification_status) where verification_status is one of:
    - VERIFIED: Valid date with explicit timezone normalized to ISO-8601 UTC
    - PARTIAL: Unambiguous date-only / naive timestamp (normalized without inventing timezone)
    - AMBIGUOUS: Ambiguous numeric date (e.g., 03/04/2025)
    - UNPARSEABLE: Invalid or unparseable string
    """
    if not raw_value or not isinstance(raw_value, str):
        return None, "UNPARSEABLE"
    s = raw_value.strip()
    if not s:
        return None, "UNPARSEABLE"

    # Reject ambiguous slash/dash numeric dates like 03/04/2025 where day vs month is unclear
    if _AMBIGUOUS_SLASH_RE.match(s):
        parts = re.split(r"[/-]", s)
        try:
            a, b = int(parts[0]), int(parts[1])
            if a <= 12 and b <= 12 and a != b:
                return None, "AMBIGUOUS"
        except ValueError:
            return None, "UNPARSEABLE"
        return None, "AMBIGUOUS"

    # 1. ISO-8601 full datetime or date-only
    iso_candidate = s.replace("Z", "+00:00") if s.endswith("Z") else s
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            dt = datetime.strptime(s, "%Y-%m-%d")
            return dt.strftime("%Y-%m-%d"), "PARTIAL"
        except ValueError:
            return None, "UNPARSEABLE"

    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc).isoformat(), "VERIFIED"
        return dt.isoformat(), "PARTIAL"
    except ValueError:
        pass

    # 2. RFC 2822 (e.g. HTTP Last-Modified: "Thu, 09 Feb 2023 03:13:47 GMT")
    if "," in s or "GMT" in s.upper() or "UTC" in s.upper():
        try:
            dt = parsedate_to_datetime(s)
            if dt is not None:
                if dt.tzinfo is None:
                    if "GMT" in s.upper() or "UTC" in s.upper():
                        dt = dt.replace(tzinfo=timezone.utc)
                        return dt.isoformat(), "VERIFIED"
                    return dt.isoformat(), "PARTIAL"
                return dt.astimezone(timezone.utc).isoformat(), "VERIFIED"
        except Exception:
            pass

    # 3. Unambiguous named-month dates (e.g., "July 7, 2025" or "7 July 2025")
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
        try:
            dt = datetime.strptime(re.sub(r"\s+", " ", s), fmt)
            return dt.strftime("%Y-%m-%d"), "PARTIAL"
        except ValueError:
            continue

    return None, "UNPARSEABLE"


def _make_record(
    *,
    date_type: str,
    raw_value: str,
    source_type: str,
    source_url: str,
    source_key_or_element: str,
    extraction_timestamp: str,
    base_confidence: float,
) -> Dict[str, Any]:
    normalized, ver_status = normalize_date_value(raw_value)
    conf = base_confidence
    if ver_status == "PARTIAL":
        conf = round(min(conf, 0.75), 2)
    elif ver_status in ("AMBIGUOUS", "UNPARSEABLE"):
        conf = 0.0
    return {
        "date_type": date_type,
        "raw_value": raw_value,
        "normalized_value": normalized,
        "source_type": source_type,
        "source_url": source_url,
        "source_key_or_element": source_key_or_element,
        "extraction_timestamp": extraction_timestamp,
        "confidence": conf,
        "verification_status": ver_status,
    }


def _collect_jsonld_entities(node: Any, out: List[Dict[str, Any]]) -> None:
    """Recursively collects relevant Schema.org dicts from top-level objects, arrays, and @graph."""
    if isinstance(node, list):
        for item in node:
            _collect_jsonld_entities(item, out)
        return
    if not isinstance(node, dict):
        return

    raw_type = node.get("@type")
    if isinstance(raw_type, list):
        types = {str(t).split("/")[-1].lower() for t in raw_type}
    elif raw_type:
        types = {str(raw_type).split("/")[-1].lower()}
    else:
        types = set()

    if types & _SKIP_ENTITY_TYPES and not (types & (_SITE_ENTITY_TYPES | _ARTICLE_ENTITY_TYPES)):
        return

    out.append(node)

    if "@graph" in node:
        _collect_jsonld_entities(node["@graph"], out)
    for nested_key in ("mainEntity", "mainEntityOfPage", "isPartOf"):
        if nested_key in node:
            _collect_jsonld_entities(node[nested_key], out)


class DateIntelligenceExtractor:
    """Extracts structured date intelligence, provenance, and conflicts from PageArtifacts."""

    @classmethod
    def extract(cls, artifacts: List[Any], *, extraction_timestamp: Optional[str] = None) -> Dict[str, Any]:
        now_iso = extraction_timestamp or datetime.now(timezone.utc).isoformat()
        records: List[Dict[str, Any]] = []
        seen_keys = set()

        copyright_notice: Optional[str] = None
        copyright_year: Optional[str] = None
        copyright_holder: Optional[str] = None

        def _add_rec(rec: Dict[str, Any]) -> None:
            dedup = (rec["date_type"], rec["raw_value"], rec["source_type"], rec["source_url"], rec["source_key_or_element"])
            if dedup not in seen_keys:
                seen_keys.add(dedup)
                records.append(rec)

        for art in artifacts or []:
            url = str(getattr(art, "url", "") or "")
            page_type = str(getattr(art, "page_type", "other") or "other").lower()
            is_article_page = page_type in ("blog", "news", "article")
            is_site_page = page_type in ("homepage", "about", "company")

            # 1. HTTP Response Headers (Last-Modified -> RESOURCE_LAST_MODIFIED)
            headers = {str(k).lower(): str(v).strip() for k, v in (getattr(art, "headers", None) or {}).items() if v}
            if "last-modified" in headers:
                _add_rec(_make_record(
                    date_type="RESOURCE_LAST_MODIFIED",
                    raw_value=headers["last-modified"],
                    source_type="HTTP_LAST_MODIFIED",
                    source_url=url,
                    source_key_or_element="HTTP:Last-Modified",
                    extraction_timestamp=now_iso,
                    base_confidence=0.85,
                ))

            # 2. HTML Meta Tags
            meta = {str(k).lower(): str(v).strip() for k, v in (getattr(art, "meta_tags", None) or {}).items() if v}
            for k in PUB_META_KEYS:
                if k in meta:
                    dt_type = "ARTICLE_PUBLISHED" if (k.startswith("article:") or is_article_page) else (
                        "WEBSITE_PUBLISHED" if is_site_page else "PAGE_PUBLISHED"
                    )
                    _add_rec(_make_record(
                        date_type=dt_type,
                        raw_value=meta[k],
                        source_type="HTML_META",
                        source_url=url,
                        source_key_or_element=f"meta:{k}",
                        extraction_timestamp=now_iso,
                        base_confidence=0.90,
                    ))
            for k in MOD_META_KEYS:
                if k in meta:
                    dt_type = "ARTICLE_MODIFIED" if (k.startswith("article:") or is_article_page) else (
                        "WEBSITE_MODIFIED" if is_site_page else "PAGE_MODIFIED"
                    )
                    _add_rec(_make_record(
                        date_type=dt_type,
                        raw_value=meta[k],
                        source_type="HTML_META",
                        source_url=url,
                        source_key_or_element=f"meta:{k}",
                        extraction_timestamp=now_iso,
                        base_confidence=0.90,
                    ))

            # 3. JSON-LD (top-level, arrays, @graph, nested entities)
            entities: List[Dict[str, Any]] = []
            for block in (getattr(art, "json_ld_blocks", None) or []):
                _collect_jsonld_entities(block, entities)
            for ent in entities:
                raw_type = ent.get("@type")
                if isinstance(raw_type, list):
                    types = {str(t).split("/")[-1].lower() for t in raw_type}
                elif raw_type:
                    types = {str(raw_type).split("/")[-1].lower()}
                else:
                    types = set()
                ent_is_article = bool(types & _ARTICLE_ENTITY_TYPES) or is_article_page
                ent_is_site = bool(types & _SITE_ENTITY_TYPES) or is_site_page

                for prop, site_dt, page_dt, art_dt in (
                    ("datePublished", "WEBSITE_PUBLISHED", "PAGE_PUBLISHED", "ARTICLE_PUBLISHED"),
                    ("dateModified", "WEBSITE_MODIFIED", "PAGE_MODIFIED", "ARTICLE_MODIFIED"),
                    ("dateCreated", "WEBSITE_CREATED", "PAGE_CREATED", "ARTICLE_PUBLISHED"),
                ):
                    val = ent.get(prop)
                    if val is not None and str(val).strip():
                        dt_type = art_dt if (ent_is_article and not (types & _SITE_ENTITY_TYPES)) else (
                            site_dt if ent_is_site else page_dt
                        )
                        _add_rec(_make_record(
                            date_type=dt_type,
                            raw_value=str(val).strip(),
                            source_type="JSON_LD",
                            source_url=url,
                            source_key_or_element=f"jsonld:{prop}",
                            extraction_timestamp=now_iso,
                            base_confidence=0.95,
                        ))

                if ent.get("copyrightYear") and not copyright_year:
                    copyright_year = str(ent["copyrightYear"]).strip()
                    _add_rec(_make_record(
                        date_type="COPYRIGHT",
                        raw_value=copyright_year,
                        source_type="JSON_LD",
                        source_url=url,
                        source_key_or_element="jsonld:copyrightYear",
                        extraction_timestamp=now_iso,
                        base_confidence=0.90,
                    ))
                if ent.get("copyrightNotice") and not copyright_notice:
                    copyright_notice = str(ent["copyrightNotice"]).strip()
                if ent.get("copyrightHolder") and not copyright_holder:
                    ch = ent["copyrightHolder"]
                    copyright_holder = str(ch.get("name") if isinstance(ch, dict) else ch).strip() or None

            # 4. HTML <time datetime="..."> & visible publication/update cues
            raw_html = getattr(art, "raw_html", None) or ""
            if raw_html:
                tp = _TimeTagParser()
                try:
                    tp.feed(raw_html)
                except Exception:
                    pass
                for dt_attr, cls_attr, parent_txt in tp.results:
                    if _EVENT_PRODUCT_CONTEXT_RE.search(parent_txt) and not re.search(r"\b(publish|posted|updated|modified)\b", parent_txt, re.I):
                        continue
                    is_mod = bool(re.search(r"\b(updated|modified)\b", parent_txt, re.I) or "updated" in cls_attr.lower())
                    if is_mod:
                        dt_type = "ARTICLE_MODIFIED" if is_article_page else ("WEBSITE_MODIFIED" if is_site_page else "PAGE_MODIFIED")
                    else:
                        dt_type = "ARTICLE_PUBLISHED" if is_article_page else ("WEBSITE_PUBLISHED" if is_site_page else "PAGE_PUBLISHED")
                    _add_rec(_make_record(
                        date_type=dt_type,
                        raw_value=dt_attr,
                        source_type="HTML_TIME",
                        source_url=url,
                        source_key_or_element="time[datetime]",
                        extraction_timestamp=now_iso,
                        base_confidence=0.80,
                    ))

            # 5. Visible publication/update text & copyright footer text
            clean_txt = getattr(art, "clean_body_text", None) or ""
            if clean_txt:
                for label_re, dt_type, key_name in (
                    (r"\b(?:published(?:\s+on)?|posted\s+on)\s*[:\-]?\s*", "ARTICLE_PUBLISHED" if is_article_page else "PAGE_PUBLISHED", "visible:published"),
                    (r"\b(?:last\s+updated|updated\s+on|modified\s+on)\s*[:\-]?\s*", "ARTICLE_MODIFIED" if is_article_page else "PAGE_MODIFIED", "visible:updated"),
                ):
                    for m in re.finditer(label_re + _MONTH_DATE_RE.pattern, clean_txt, re.IGNORECASE):
                        raw_d = m.group(1).strip()
                        _add_rec(_make_record(
                            date_type=dt_type,
                            raw_value=raw_d,
                            source_type="VISIBLE_TEXT",
                            source_url=url,
                            source_key_or_element=key_name,
                            extraction_timestamp=now_iso,
                            base_confidence=0.70,
                        ))

                if not copyright_notice:
                    cm = re.search(
                        r"(?:©|&copy;|copyright)\s*(?:(?:\(c\))?\s*(20\d\d(?:\s*[-–—/]\s*20\d\d)?))(?:\s+([A-Za-z0-9\s.,&-]{2,60}))?",
                        clean_txt,
                        re.IGNORECASE,
                    )
                    if cm:
                        raw_match = html_lib.unescape(cm.group(0).strip()).replace("\ufffd", "©")
                        copyright_notice = raw_match
                        if not copyright_year and cm.group(1):
                            copyright_year = cm.group(1).strip()
                        if not copyright_holder and cm.group(2):
                            holder = re.split(r"\bAll\s+Rights\b", cm.group(2), flags=re.IGNORECASE)[0].strip(" ,-")
                            if holder:
                                copyright_holder = holder
                        _add_rec(_make_record(
                            date_type="COPYRIGHT",
                            raw_value=copyright_year or raw_match,
                            source_type="COPYRIGHT_TEXT",
                            source_url=url,
                            source_key_or_element="text:copyright",
                            extraction_timestamp=now_iso,
                            base_confidence=0.80,
                        ))

        # Conflict detection & preferred selection (keeping article dates separate from website dates)
        conflicts: List[Dict[str, Any]] = []
        pub_cands = [r for r in records if r["date_type"] in ("WEBSITE_PUBLISHED", "PAGE_PUBLISHED") and r["normalized_value"]]
        mod_cands = [r for r in records if r["date_type"] in ("WEBSITE_MODIFIED", "PAGE_MODIFIED", "RESOURCE_LAST_MODIFIED") and r["normalized_value"]]
        art_dates = [r for r in records if r["date_type"] in ("ARTICLE_PUBLISHED", "ARTICLE_MODIFIED")]

        def _select_preferred(cands: List[Dict[str, Any]], label: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
            if not cands:
                return None, None
            ordered = sorted(cands, key=lambda r: (SOURCE_PRIORITY.get(r["source_type"], 99), 0 if r["date_type"].startswith("WEBSITE_") else 1, -r["confidence"]))
            best = ordered[0]
            distinct_vals = {r["normalized_value"] for r in ordered if r["normalized_value"]}
            if len(distinct_vals) > 1:
                conflicts.append({
                    "field": label,
                    "selected_value": best["raw_value"],
                    "selected_normalized": best["normalized_value"],
                    "selected_source_type": best["source_type"],
                    "selection_reason": f"Highest source priority ({best['source_type']})",
                    "candidates": [
                        {
                            "raw_value": r["raw_value"],
                            "normalized_value": r["normalized_value"],
                            "source_type": r["source_type"],
                            "source_url": r["source_url"],
                            "date_type": r["date_type"],
                        }
                        for r in ordered
                    ],
                })
            return best["raw_value"], best

        pref_pub_raw, pref_pub_rec = _select_preferred(pub_cands, "website_published_date")
        pref_mod_raw, pref_mod_rec = _select_preferred(mod_cands, "website_modified_date")

        return {
            "website_published_date": pref_pub_raw,
            "website_published_normalized": pref_pub_rec["normalized_value"] if pref_pub_rec else None,
            "website_published_source": pref_pub_rec["source_type"] if pref_pub_rec else None,
            "website_modified_date": pref_mod_raw,
            "website_modified_normalized": pref_mod_rec["normalized_value"] if pref_mod_rec else None,
            "website_modified_source": pref_mod_rec["source_type"] if pref_mod_rec else None,
            "copyright_year": copyright_year,
            "copyright_notice": copyright_notice,
            "copyright_holder": copyright_holder,
            "records": records,
            "article_dates": art_dates,
            "conflicts": conflicts,
            "extraction_timestamp": now_iso,
        }

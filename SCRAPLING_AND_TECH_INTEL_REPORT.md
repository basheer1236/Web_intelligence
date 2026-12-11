# Agent 2 — Scrapling Integration & Website Technology Intelligence

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Parser Dependency:** `scrapling==0.5.1` (in-memory `scrapling.Selector` / `lxml` parser only)  

---

## 1. Parser Architecture & Configuration

Agent 2 uses a modular in-memory HTML parser adapter layer under `app/crawler/parsers/`:

- `app/crawler/parsers/base.py`: `BaseHTMLParserAdapter` interface and `normalize_html_input()` (handles `str`, `bytes`, `None`, UTF-8/latin-1).
- `app/crawler/parsers/legacy_parser.py`: `LegacyHTMLParserAdapter` wrapping Python's built-in `html.parser.HTMLParser`.
- `app/crawler/parsers/scrapling_parser.py`: `ScraplingHTMLParserAdapter` using `scrapling.Selector` (CSS + XPath, malformed HTML recovery, structured DOM sections, and technology evidence).
- `app/crawler/parsers/factory.py`: `HTMLParserFactory` routing and automatic fallback.

### Configuration (`WEBSITE_HTML_PARSER`)

| Value | Behavior |
|---|---|
| *(unset)* / `legacy` *(Default)* | Uses `LegacyHTMLParserAdapter` (`html.parser.HTMLParser`). |
| `scrapling` | Uses `ScraplingHTMLParserAdapter` (`scrapling.Selector`). |
| *(any other value)* | Raises `ParserConfigError` (`ValueError`) with a clear error message. |

### Fallback & Diagnostics
If `WEBSITE_HTML_PARSER=scrapling` raises an exception during parsing, `HTMLParserFactory` logs a warning and automatically falls back to `LegacyHTMLParserAdapter`. Every extraction records `parser_diagnostics`:
```json
{
  "requested_parser": "scrapling",
  "effective_parser": "scrapling",
  "fallback_triggered": false,
  "fallback_reason": null
}
```

### Security Boundaries
- **No Scrapling network fetchers or browsers** (`Fetcher`, `DynamicFetcher`, `StealthyFetcher`, `curl_cffi`, `Playwright`, `Chromium`) are used or imported.
- All HTTP traffic continues exclusively through `SafeSession` and `SafeDNSAdapter` (SSRF protection, DNS/IP pinning, redirect re-validation, `robots.txt`, rate limiting, and 5 MB body limits).

---

## 2. Technology Evidence Collection & Detection

`ScraplingHTMLParserAdapter` collects in-memory evidence into `PageArtifact` without additional network calls:
- HTTP response headers (`SAFE_RESPONSE_HEADERS`)
- `<meta>` generator and property tags
- `<script src="...">` URLs
- `<link rel="stylesheet" href="...">` stylesheet URLs
- Bounded inline `<script>` snippets (e.g., `gtag('config', 'G-...')`, `fbq('init', ...)`, `_linkedin_partner_id`, `window.__NUXT__`)
- Bounded HTML comments
- Framework/CMS DOM markers

### Supported Technology Categories
- **CMS:** WordPress, Drupal, Joomla, Webflow
- **Frontend Frameworks:** React, Angular, Vue.js, Next.js, Nuxt
- **Backend Technologies:** PHP, Node.js, Python (strictly from HTTP headers/runtime signatures — never body text)
- **Web Servers:** Nginx, Apache
- **Analytics & Tag Management:** Google Analytics, Google Analytics 4, Google Tag Manager, Matomo
- **Marketing & Tracking:** HubSpot, Meta Pixel, LinkedIn Insight Tag
- **E-commerce:** Shopify, WooCommerce, Magento
- **Cloud & CDN Infrastructure:** Cloudflare, AWS, Microsoft Azure

### Confidence & Provenance
Each detected technology records an `ExtractedTechnology` with `category`, `confidence` (`[0.0, 1.0]`), `is_inferred`, `detected_at`, and immutable `EvidenceTuple` records. Multi-page aggregation in `TechnologyExtractor.extract_from_artifacts()` deduplicates technologies and avoids certainty inflation from repeated identical signals.

---

## 3. Running Tests

```powershell
$env:PYTHONPATH="C:\Users\RDGCC\website-intelligence-agent"

# Run with default legacy parser:
.\.venv\Scripts\python.exe -m pytest tests -q

# Run with Scrapling parser:
$env:WEBSITE_HTML_PARSER="scrapling"
.\.venv\Scripts\python.exe -m pytest tests -q
```

---

## 4. Known Limitations
- **JavaScript-rendered SPAs:** Because Scrapling is strictly used as an in-memory HTML parser (no Playwright/Chromium), client-side-only SPAs that return an empty `<div id="root"></div>` shell without SSR/hydration markers will only expose shell metadata.
- **Backend technologies:** PHP, Node.js, and Python are only detected when servers expose runtime/framework headers (`Server`, `X-Powered-By`); servers that strip these headers will not produce false positives.

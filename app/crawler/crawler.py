"""
app/crawler/crawler.py
Deterministic, security-first bounded website crawler for company website intelligence.
Strictly respects canonical domain boundaries, robots.txt directives, resource ceilings,
and fail-closed socket timeout controls using Phase 2 security modules.
"""

from datetime import datetime, timezone
import logging
import random
import time
from typing import Any, Callable, Dict, List, Optional

from app.config import get_enrichment_settings
from app.core.error_classifier import (
    ErrorClassification,
    classify_http_status,
    classify_technical_error_code,
    detect_access_challenge,
    is_retryable,
)
from app.core.security.domain_canonicalizer import DomainCanonicalizer
from app.core.security.exceptions import SecurityError
from app.core.security.safe_session import SafeSession
from app.crawler.classifier import DeterministicPageClassifier
from app.crawler.config import CrawlLimits
from app.crawler.html_extractor import DeterministicHTMLExtractor
from app.crawler.models import CrawledPageResult, CrawlJobSummary
from app.crawler.playwright_renderer import (
    PlaywrightRenderer,
    evaluate_http_extraction_quality,
    is_excluded_fallback_route,
    should_discover_js_navigation,
)
from app.crawler.rate_limiter import OriginRateLimiter
from app.crawler.robots import RobotsDecisionCache, RobotsTxtManager
from app.crawler.sitemap import SitemapDiscoverer
from app.crawler.url_frontier import URLFrontier
from app.intelligence.models import PageArtifact

logger = logging.getLogger(__name__)

# Safe response headers required for downstream intelligence (technology fingerprinting, protocol metadata)
SAFE_RESPONSE_HEADERS: frozenset[str] = frozenset({
    # Server & Technology fingerprinting headers
    "server",
    "x-powered-by",
    "x-aspnet-version",
    "x-aspnetmvc-version",
    "x-generator",
    "via",
    "x-varnish",
    "x-drupal-cache",
    "x-cache",
    "x-cache-lookup",
    "x-served-by",
    "x-cdn",
    "x-fastly-request-id",
    "cf-ray",
    "cf-cache-status",
    "x-amz-cf-id",
    "x-amz-cf-pop",
    "x-amz-request-id",
    "x-azure-ref",
    "x-azure-fdid",
    "x-ms-request-id",
    "x-runtime",
    # Content & protocol metadata
    "content-type",
    "content-length",
    "content-encoding",
    "content-language",
    "last-modified",
    "etag",
    "date",
    # Security posture & policy
    "strict-transport-security",
    "content-security-policy",
    "x-frame-options",
    "x-content-type-options",
    "x-xss-protection",
    "access-control-allow-origin",
    "link",
})

# Sensitive authentication, cookie, and credential headers to exclude strictly
SENSITIVE_RESPONSE_HEADERS: frozenset[str] = frozenset({
    "set-cookie",
    "set-cookie2",
    "authorization",
    "proxy-authorization",
    "cookie",
    "www-authenticate",
    "proxy-authenticate",
    "x-api-key",
})


def filter_safe_headers(headers: Any) -> Dict[str, str]:
    """
    Sanitizes HTTP response headers for in-memory PageArtifact storage.
    Strictly excludes Set-Cookie, Authorization, and other sensitive authentication headers.
    Enforces an explicit allowlist of headers required by downstream intelligence extraction.
    """
    if not headers:
        return {}
    sanitized: Dict[str, str] = {}
    for k, v in headers.items():
        k_lower = str(k).lower().strip()
        if k_lower in SENSITIVE_RESPONSE_HEADERS:
            continue
        if k_lower in SAFE_RESPONSE_HEADERS:
            sanitized[k_lower] = str(v)
    return sanitized


class BoundedWebsiteCrawler:
    """
    Crawls publicly accessible company website pages within strictly enforced boundaries.
    Guarantees that 100% of network traffic passes through Phase 2 security guardrails.
    """

    def __init__(
        self,
        session: Optional[SafeSession] = None,
        canonicalizer: Optional[DomainCanonicalizer] = None,
        limits: Optional[CrawlLimits] = None,
        rate_limiter: Optional[OriginRateLimiter] = None,
        max_request_retries: Optional[int] = None,
        retry_backoff_base_seconds: Optional[float] = None,
    ):
        self.limits = limits or CrawlLimits()
        enrichment_cfg = get_enrichment_settings()
        self.max_request_retries = (
            max_request_retries if max_request_retries is not None else enrichment_cfg.max_request_retries
        )
        self.retry_backoff_base_seconds = (
            retry_backoff_base_seconds
            if retry_backoff_base_seconds is not None
            else enrichment_cfg.retry_backoff_base_seconds
        )
        self.rate_limiter = rate_limiter or OriginRateLimiter()
        # SafeSession with centrally configured limits and browser-compatible default headers
        self.session = session or SafeSession(
            max_redirects=self.limits.max_redirects,
            total_timeout=self.limits.max_crawl_duration_seconds,
            connect_timeout=self.limits.request_connect_timeout,
            read_timeout=self.limits.request_read_timeout,
            max_body_bytes=self.limits.max_page_bytes,
            default_headers={
                "User-Agent": self.limits.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
                "Sec-Ch-Ua-Mobile": "?0",
                "Sec-Ch-Ua-Platform": '"Windows"',
                "Upgrade-Insecure-Requests": "1",
            },
        )
        self.canonicalizer = canonicalizer or DomainCanonicalizer(
            session=self.session,
            allow_www_apex=self.limits.allow_www_apex_subdomains,
            max_redirects=self.limits.max_redirects,
            total_timeout=self.limits.max_crawl_duration_seconds,
        )
        self.robots_cache = RobotsDecisionCache(
            max_entries=getattr(self.limits.robots_policy, "cache_max_entries", 1000),
            ttl_seconds=getattr(self.limits.robots_policy, "cache_ttl_seconds", 3600.0),
        )

    def close(self) -> None:
        """Closes the underlying secure session."""
        if self.session:
            self.session.close()

    def _fetch_page_with_retry(
        self,
        url: str,
        get_remaining_budget: Callable[[], float],
    ) -> Any:
        """
        Fetches a single page via SafeSession with bounded exponential-backoff retries
        strictly for transient (RETRYABLE) network or HTTP 429/502/503/504 errors.
        Never retries SecurityError or permanent client/SSRF failures.
        """
        headers = {
            "User-Agent": self.limits.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        max_retries = max(0, int(self.max_request_retries))
        last_exc: Optional[BaseException] = None
        last_resp: Any = None

        for attempt in range(max_retries + 1):
            rem = get_remaining_budget()
            if rem <= 0:
                if last_exc is not None:
                    raise last_exc
                return last_resp

            try:
                resp = self.session.get(
                    url,
                    headers=headers,
                    allow_redirects=True,
                    redirect_validator=self.canonicalizer._validate_origin_transition,
                    total_timeout=rem,
                )
                if (
                    attempt < max_retries
                    and classify_http_status(resp.status_code) == ErrorClassification.RETRYABLE
                ):
                    backoff = self.retry_backoff_base_seconds * (2 ** attempt) * random.uniform(0.75, 1.25)
                    if get_remaining_budget() > backoff + 0.5:
                        logger.debug(
                            "Retryable HTTP %d for %s (attempt %d/%d); sleeping %.2fs",
                            resp.status_code,
                            url,
                            attempt + 1,
                            max_retries,
                            backoff,
                        )
                        time.sleep(backoff)
                        last_resp = resp
                        continue
                return resp
            except Exception as exc:
                last_exc = exc
                if attempt >= max_retries or not is_retryable(exc):
                    raise
                backoff = self.retry_backoff_base_seconds * (2 ** attempt) * random.uniform(0.75, 1.25)
                if get_remaining_budget() <= backoff + 0.5:
                    raise
                logger.debug(
                    "Transient fetch error for %s (%s, attempt %d/%d); sleeping %.2fs",
                    url,
                    type(exc).__name__,
                    attempt + 1,
                    max_retries,
                    backoff,
                )
                time.sleep(backoff)

        if last_exc is not None:
            raise last_exc
        return last_resp

    def crawl_company(
        self,
        target_url: str,
        exhibitor_id: Optional[str] = None,
    ) -> CrawlJobSummary:
        """
        Executes a bounded, classified crawl for a single company website:
        1. Pre-flight domain canonicalization & origin boundary determination.
        2. Safe robots.txt retrieval and policy evaluation.
        3. Breadth-first bounded crawling with resource/memory/duration checks.
        4. Deterministic multi-signal page classification.
        """
        crawl_start_time = time.monotonic()
        crawl_deadline = crawl_start_time + self.limits.max_crawl_duration_seconds

        def get_remaining_budget() -> float:
            return crawl_deadline - time.monotonic()

        # 1. Pre-flight Domain Canonicalization
        initial_budget = get_remaining_budget()
        if initial_budget <= 0:
            return CrawlJobSummary(
                exhibitor_id=exhibitor_id,
                target_url=target_url,
                canonical_origin="",
                final_landing_url=target_url,
                status="FAILED",
                error_summary=f"Crawl deadline of {self.limits.max_crawl_duration_seconds}s exceeded before canonicalization",
                duration_seconds=round(time.monotonic() - crawl_start_time, 2),
            )

        canon_result = self.canonicalizer.canonicalize(target_url, total_timeout=initial_budget)
        if not canon_result.is_valid:
            return CrawlJobSummary(
                exhibitor_id=exhibitor_id,
                target_url=target_url,
                canonical_origin=canon_result.canonical_origin or "",
                final_landing_url=canon_result.final_url or target_url,
                status="FAILED",
                error_summary=f"Pre-flight canonicalization failed: {canon_result.error_message}",
                duration_seconds=round(time.monotonic() - crawl_start_time, 2),
            )

        canonical_origin = canon_result.canonical_origin
        landing_url = canon_result.final_url

        # 2. Evaluate Robots.txt within remaining crawl budget
        # Check cache before acquiring rate-limiter slot; coalesce concurrent misses
        robots_mgr = RobotsTxtManager(
            session=self.session,
            user_agent=self.limits.user_agent,
            respect_robots_txt=self.limits.respect_robots_txt,
            policy=getattr(self.limits, "robots_policy", None),
            cache=self.robots_cache,
        )
        if not self.limits.respect_robots_txt:
            robots_mgr.fetch_and_parse(canonical_origin)
        elif self.robots_cache.get(canonical_origin) is not None:
            robots_mgr.fetch_and_parse(canonical_origin)
        else:
            robots_budget = get_remaining_budget()
            if robots_budget > 0:
                is_leader, evt = self.robots_cache.acquire_inflight(canonical_origin)
                if is_leader:
                    try:
                        waited = self.rate_limiter.acquire(
                            canonical_origin,
                            delay_seconds=self.limits.polite_delay_seconds,
                            max_wait=get_remaining_budget(),
                        )
                        if waited == -1.0:
                            robots_mgr.status = "TIMEOUT"
                        else:
                            robots_mgr.fetch_and_parse(canonical_origin, total_timeout=get_remaining_budget())
                    finally:
                        self.robots_cache.release_inflight(canonical_origin)
                else:
                    evt.wait(timeout=max(0.1, min(robots_budget, 10.0)))
                    if self.robots_cache.get(canonical_origin) is not None:
                        robots_mgr.fetch_and_parse(canonical_origin)
                    else:
                        robots_mgr.status = "TIMEOUT"
            else:
                robots_mgr.status = "TIMEOUT"

        # 3. Initialize Frontier
        frontier = URLFrontier(
            canonical_origin=canonical_origin,
            allow_www_apex=self.limits.allow_www_apex_subdomains,
            max_depth=self.limits.max_depth,
            strip_tracking=self.limits.strip_tracking_parameters,
        )
        frontier.enqueue(landing_url, depth=0)

        # 3b. Bounded Sitemap Discovery (enqueues high-value pages within frontier limits)
        if get_remaining_budget() > 3.0 and (robots_mgr.sitemap_urls or self.limits.max_pages > 1):
            sitemap_discoverer = SitemapDiscoverer(
                session=self.session,
                user_agent=self.limits.user_agent,
                max_sitemap_fetches=2,
                max_urls=30,
            )
            for sm_url in sitemap_discoverer.discover_urls(
                canonical_origin=canonical_origin,
                robots_sitemaps=robots_mgr.sitemap_urls,
                get_remaining_budget=get_remaining_budget,
                allow_www_apex=self.limits.allow_www_apex_subdomains,
            ):
                frontier.enqueue(sm_url, depth=1, base_url=landing_url)

        crawled_pages: List[CrawledPageResult] = []
        crawled_artifacts: List[PageArtifact] = []
        js_shell_indicators: List[str] = []
        technical_issues: List[Dict[str, Any]] = []
        cumulative_bytes = 0
        status = "COMPLETED"
        error_summary: Optional[str] = None

        enrichment_settings = getattr(self, "_enrichment_settings", None) or get_enrichment_settings()
        js_nav_attempted = False

        # 4. Bounded Crawl Loop (HTTP-first, with optional bounded JS navigation discovery)
        while True:
            if frontier.is_empty():
                if (
                    not js_nav_attempted
                    and getattr(enrichment_settings, "playwright_fallback_enabled", False)
                    and len(crawled_pages) < self.limits.max_pages
                    and get_remaining_budget() > 2.0
                ):
                    js_nav_attempted = True
                    js_nav_url = should_discover_js_navigation(crawled_artifacts, canonical_origin)
                    if js_nav_url:
                        nav_renderer = PlaywrightRenderer(
                            max_concurrency=enrichment_settings.browser_max_concurrency,
                            navigation_timeout_ms=enrichment_settings.browser_navigation_timeout_ms,
                            render_wait_ms=enrichment_settings.browser_render_wait_ms,
                            max_pages=1,
                            max_total_duration_seconds=enrichment_settings.browser_max_total_duration_seconds,
                        )
                        discovered = nav_renderer.discover_navigation_links(js_nav_url)
                        added_any = False
                        for link_url, _anchor_text in discovered:
                            if frontier.enqueue(link_url, depth=1, base_url=js_nav_url):
                                added_any = True
                        if added_any:
                            continue
                break
            # Check duration ceiling before pulling next request
            rem_budget = get_remaining_budget()
            if rem_budget <= 0:
                status = "PARTIAL_LIMIT_REACHED"
                error_summary = f"Crawl stopped: exceeded duration ceiling of {self.limits.max_crawl_duration_seconds}s"
                break

            # Check page count ceiling
            if len(crawled_pages) >= self.limits.max_pages:
                status = "PARTIAL_LIMIT_REACHED"
                error_summary = f"Crawl stopped: reached page ceiling of {self.limits.max_pages} pages"
                break

            # Check cumulative bytes ceiling
            if cumulative_bytes >= self.limits.max_total_bytes:
                status = "PARTIAL_LIMIT_REACHED"
                error_summary = f"Crawl stopped: reached cumulative size ceiling of {self.limits.max_total_bytes} bytes"
                break

            dequeued = frontier.dequeue()
            if not dequeued:
                break
            current_url, current_depth = dequeued

            # Check robots.txt permission
            if not robots_mgr.is_allowed(current_url):
                logger.info("Skipping URL disallowed by robots.txt: %s", current_url)
                technical_issues.append({
                    "code": "ROBOTS_BLOCKED",
                    "url": current_url,
                    "http_status": None,
                    "description": "Blocked by robots.txt directive",
                    "manual_review_recommended": True,
                })
                continue

            # Enforce per-origin politeness delay within remaining crawl budget
            rem_budget = get_remaining_budget()
            if rem_budget <= 0:
                status = "PARTIAL_LIMIT_REACHED"
                error_summary = f"Crawl stopped: exceeded duration ceiling of {self.limits.max_crawl_duration_seconds}s"
                break

            waited = self.rate_limiter.acquire(
                canonical_origin,
                delay_seconds=self.limits.polite_delay_seconds,
                max_wait=rem_budget,
            )
            if waited == -1.0 or get_remaining_budget() <= 0:
                status = "PARTIAL_LIMIT_REACHED"
                error_summary = f"Crawl stopped: exceeded duration ceiling of {self.limits.max_crawl_duration_seconds}s"
                break

            req_start = time.monotonic()
            try:
                # Fetch through SafeSession with bounded retries for transient errors
                resp = self._fetch_page_with_retry(current_url, get_remaining_budget)
                response_time_ms = int((time.monotonic() - req_start) * 1000)
            except SecurityError as sec_err:
                logger.warning("Security policy blocked URL %s: %s", current_url, sec_err)
                technical_issues.append({
                    "code": classify_technical_error_code(sec_err),
                    "url": current_url,
                    "http_status": None,
                    "description": str(sec_err),
                    "manual_review_recommended": True,
                })
                continue
            except Exception as req_err:
                logger.warning("HTTP fetch error for URL %s: %s", current_url, req_err)
                technical_issues.append({
                    "code": classify_technical_error_code(req_err),
                    "url": current_url,
                    "http_status": 0,
                    "description": str(req_err),
                    "manual_review_recommended": True,
                })
                crawled_pages.append(
                    CrawledPageResult(
                        url=current_url,
                        canonical_url=current_url,
                        page_type="other",
                        http_status=0,
                        crawl_depth=current_depth,
                        content_hash=DeterministicHTMLExtractor.compute_sha256(b""),
                        raw_content_length_bytes=0,
                        response_time_ms=int((time.monotonic() - req_start) * 1000),
                        error_message=str(req_err),
                    )
                )
                continue

            content_bytes = resp.content or b""
            content_length = len(content_bytes)
            cumulative_bytes += content_length

            # Check Content-Type header
            content_type_header = resp.headers.get("Content-Type", "").lower().split(";")[0].strip()
            is_html = content_type_header in self.limits.allowed_content_types or "html" in content_type_header

            if not is_html or resp.status_code != 200:
                if is_html or resp.status_code in (401, 403, 404, 429) or resp.status_code >= 500:
                    chal = detect_access_challenge(resp.status_code, resp.text or "", resp.url)
                    if chal:
                        technical_issues.append(chal)
                    elif resp.status_code == 404:
                        technical_issues.append({
                            "code": "HTTP_404",
                            "url": resp.url,
                            "http_status": 404,
                            "description": "HTTP 404 Not Found",
                            "manual_review_recommended": False,
                        })
                    elif resp.status_code >= 500:
                        technical_issues.append({
                            "code": "HTTP_5XX",
                            "url": resp.url,
                            "http_status": resp.status_code,
                            "description": f"HTTP {resp.status_code} Server Error",
                            "manual_review_recommended": True,
                        })
                # Store audit record for non-HTML or error page without enqueuing child links
                crawled_pages.append(
                    CrawledPageResult(
                        url=current_url,
                        canonical_url=resp.url,
                        page_type="other",
                        http_status=resp.status_code,
                        crawl_depth=current_depth,
                        content_hash=DeterministicHTMLExtractor.compute_sha256(content_bytes),
                        raw_content_length_bytes=content_length,
                        response_time_ms=response_time_ms,
                        error_message=(
                            f"Non-HTML content type ({content_type_header})"
                            if not is_html else f"HTTP {resp.status_code}"
                        ),
                    )
                )
                continue

            # Extract HTML signals and discovered links
            raw_html = resp.text or ""
            chal_200 = detect_access_challenge(resp.status_code, raw_html, resp.url)
            if chal_200:
                technical_issues.append(chal_200)
            extracted = DeterministicHTMLExtractor.extract(
                resp.text or "",
                base_url=resp.url,
                max_snippet_length=self.limits.max_snippet_length,
            )

            # Classify page
            classification = DeterministicPageClassifier.classify(
                url=resp.url,
                title=extracted["title"],
                meta_description=extracted["meta_description"],
                headings=extracted["headings"],
            )

            discovered_urls = [link[0] for link in extracted["links"]]

            page_result = CrawledPageResult(
                url=current_url,
                canonical_url=resp.url,
                page_type=classification.category,
                http_status=resp.status_code,
                crawl_depth=current_depth,
                content_hash=DeterministicHTMLExtractor.compute_sha256(content_bytes),
                raw_content_length_bytes=content_length,
                extracted_text_snippet=extracted["snippet"],
                response_time_ms=response_time_ms,
                classification=classification,
                discovered_links=discovered_urls,
                title=extracted["title"],
                meta_description=extracted["meta_description"],
                headings=extracted["headings"],
            )
            crawled_pages.append(page_result)

            # Detect likely JS-rendered SPA shell (sparse static text + SPA root/noscript markers)
            raw_html = resp.text or ""
            clean_text = extracted.get("clean_body_text", "") or ""
            script_srcs = extracted.get("script_sources", []) or []
            page_js_indicators: List[str] = []
            if len(clean_text.strip()) < 150 and len(script_srcs) >= 2:
                page_js_indicators.append("sparse_text_with_scripts")
            lower_html = raw_html.lower()
            if any(m in lower_html for m in ('id="root"></div>', 'id="app"></div>', 'id="__next"></div>', 'id="__nuxt"></div>')):
                page_js_indicators.append("empty_spa_root_container")
            if "enable javascript" in lower_html or "javascript is required" in lower_html:
                page_js_indicators.append("noscript_js_required")
            if page_js_indicators:
                for ind in page_js_indicators:
                    if ind not in js_shell_indicators:
                        js_shell_indicators.append(ind)

            parser_diag = dict(extracted.get("parser_diagnostics", {}))
            parser_diag["extraction_source"] = "http"
            if page_js_indicators:
                parser_diag["js_rendering_suspected"] = True
                parser_diag["js_shell_indicators"] = page_js_indicators

            # Milestone 4.1: Construct in-memory PageArtifact for downstream extraction
            artifact = PageArtifact(
                requested_url=current_url,
                final_url=resp.url,
                http_status=resp.status_code,
                crawl_depth=current_depth,
                page_type=classification.category,
                content_hash=page_result.content_hash,
                response_time_ms=response_time_ms,
                headers=filter_safe_headers(resp.headers),
                title=extracted.get("title"),
                meta_tags=extracted.get("meta_tags", {}),
                json_ld_blocks=extracted.get("json_ld_blocks", []),
                headings=extracted.get("headings", []),
                lead_snippet=extracted.get("snippet", ""),
                clean_body_text=clean_text,
                anchor_links=extracted.get("links", []),
                script_sources=script_srcs,
                stylesheet_urls=extracted.get("stylesheet_urls", []),
                inline_script_snippets=extracted.get("inline_script_snippets", []),
                html_comments=extracted.get("html_comments", []),
                dom_markers=extracted.get("dom_markers", []),
                structured_sections=extracted.get("structured_sections", {}),
                parser_diagnostics=parser_diag,
            )
            crawled_artifacts.append(artifact)

            # Check remaining budget before scheduling new requests
            if get_remaining_budget() <= 0:
                status = "PARTIAL_LIMIT_REACHED"
                error_summary = f"Crawl stopped: exceeded duration ceiling of {self.limits.max_crawl_duration_seconds}s"
                break

            # Enqueue discovered links if within depth limit
            if current_depth < self.limits.max_depth:
                for link_url, link_text in extracted["links"]:
                    frontier.enqueue(link_url, depth=current_depth + 1, base_url=resp.url, anchor_text=link_text)

        # Determine preliminary crawl outcome classification
        if len(crawled_pages) == 0:
            if robots_mgr.status.startswith("BLOCKED_") or not robots_mgr.is_allowed(landing_url):
                crawl_outcome = "BLOCKED_BY_ROBOTS"
            else:
                crawl_outcome = "NO_PAGES_CRAWLED"
        elif robots_mgr.status == "UNAVAILABLE_PERMISSIVE_4XX":
            crawl_outcome = "ROBOTS_UNAVAILABLE_4XX"
        elif status == "PARTIAL_LIMIT_REACHED":
            crawl_outcome = "PARTIAL_SUCCESS"
        else:
            crawl_outcome = "SUCCESS"

        # Selective per-page Playwright fallback (HTTP-first: evaluates each page independently)
        extraction_source = "http"
        fallback_triggered = False
        fallback_reason: Optional[str] = None
        fallback_succeeded = False
        fallback_error: Optional[str] = None
        rendering_duration_ms = 0
        pages_rendered = 0

        if crawled_artifacts and getattr(enrichment_settings, "playwright_fallback_enabled", False):
            decision = evaluate_http_extraction_quality(
                crawled_artifacts,
                max_pages=enrichment_settings.browser_max_pages_per_exhibitor,
            )
            if decision.should_fallback:
                fallback_triggered = True
                fallback_reason = decision.reason
                page_index_by_url = {p.url: idx for idx, p in enumerate(crawled_pages)}
                page_index_by_canon = {p.canonical_url: idx for idx, p in enumerate(crawled_pages)}
                for t_url in decision.target_urls:
                    p_idx = page_index_by_url.get(t_url)
                    if p_idx is None:
                        p_idx = page_index_by_canon.get(t_url)
                    if p_idx is not None:
                        crawled_pages[p_idx].fallback_triggered = True
                        crawled_pages[p_idx].fallback_reason = decision.per_page_reasons.get(t_url, decision.reason)

                renderer = PlaywrightRenderer(
                    max_concurrency=enrichment_settings.browser_max_concurrency,
                    navigation_timeout_ms=enrichment_settings.browser_navigation_timeout_ms,
                    render_wait_ms=enrichment_settings.browser_render_wait_ms,
                    max_pages=enrichment_settings.browser_max_pages_per_exhibitor,
                    max_total_duration_seconds=enrichment_settings.browser_max_total_duration_seconds,
                )
                render_res = renderer.render_urls(
                    urls=decision.target_urls,
                    fallback_reason=decision.reason,
                    existing_artifacts=crawled_artifacts,
                )
                rendering_duration_ms = render_res.rendering_duration_ms
                pages_rendered = render_res.pages_rendered
                fallback_error = render_res.fallback_error

                # Merge rendered artifacts only where Playwright yielded richer content (no duplicate pages)
                art_index_by_req = {a.requested_url: idx for idx, a in enumerate(crawled_artifacts)}
                art_index_by_url = {
                    (a.final_url or a.requested_url): idx for idx, a in enumerate(crawled_artifacts)
                }
                upgraded_any = False
                for r_art in render_res.artifacts:
                    r_url = r_art.final_url or r_art.requested_url
                    r_len = len((r_art.clean_body_text or "").strip())
                    # Match requested_url first so browser-side SPA redirects to /login never overwrite /login's slot
                    idx = art_index_by_req.get(r_art.requested_url)
                    if idx is None:
                        idx = art_index_by_url.get(r_url)
                    if idx is not None:
                        http_art = crawled_artifacts[idx]
                        p_idx = (
                            page_index_by_url.get(r_art.requested_url)
                            or page_index_by_canon.get(r_url)
                            or page_index_by_url.get(r_url)
                        )
                        if (
                            not is_excluded_fallback_route(r_art.requested_url)
                            and is_excluded_fallback_route(r_url)
                        ):
                            if p_idx is not None:
                                crawled_pages[p_idx].fallback_reason = "redirected_to_auth_route"
                            technical_issues.append({
                                "code": "LOGIN_REQUIRED",
                                "url": r_art.requested_url,
                                "http_status": r_art.http_status,
                                "description": f"Redirected to authentication route ({r_url})",
                                "manual_review_recommended": True,
                            })
                            continue
                        http_len = len((http_art.clean_body_text or "").strip())
                        if r_len > http_len or len(r_art.anchor_links) > len(http_art.anchor_links):
                            crawled_artifacts[idx] = r_art
                            upgraded_any = True
                            if p_idx is not None:
                                crawled_pages[p_idx].extracted_text_snippet = r_art.lead_snippet
                                crawled_pages[p_idx].title = r_art.title
                                crawled_pages[p_idx].headings = r_art.headings
                                crawled_pages[p_idx].extraction_source = "playwright_fallback"
                                crawled_pages[p_idx].fallback_triggered = True
                                crawled_pages[p_idx].fallback_succeeded = True
                                crawled_pages[p_idx].fallback_reason = decision.per_page_reasons.get(
                                    r_art.requested_url,
                                    decision.per_page_reasons.get(r_url, decision.reason),
                                )
                    elif r_len > 0:
                        crawled_artifacts.append(r_art)
                        upgraded_any = True

                fallback_succeeded = bool(render_res.fallback_succeeded and upgraded_any)
                if fallback_succeeded:
                    extraction_source = "playwright_fallback"

        return CrawlJobSummary(
            exhibitor_id=exhibitor_id,
            target_url=target_url,
            canonical_origin=canonical_origin,
            final_landing_url=landing_url,
            pages=crawled_pages,
            artifacts=crawled_artifacts,
            total_pages_crawled=len(crawled_pages),
            total_bytes_downloaded=cumulative_bytes,
            duration_seconds=round(time.monotonic() - crawl_start_time, 2),
            status=status,
            robots_status=str(robots_mgr.status),
            outcome=crawl_outcome,
            error_summary=error_summary,
            js_rendering_suspected=bool(js_shell_indicators),
            js_shell_indicators=js_shell_indicators,
            extraction_source=extraction_source,
            fallback_triggered=fallback_triggered,
            fallback_reason=fallback_reason,
            fallback_succeeded=fallback_succeeded,
            fallback_error=fallback_error,
            rendering_duration_ms=rendering_duration_ms,
            pages_rendered=pages_rendered,
            technical_issues=technical_issues,
        )

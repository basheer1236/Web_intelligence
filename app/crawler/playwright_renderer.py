"""
app/crawler/playwright_renderer.py
Selective, SSRF-enforced Playwright fallback renderer for JavaScript-rendered websites.

Design:
- HTTP-first: Never invoked unless evaluate_http_extraction_quality() confirms
  HTTP extraction produced insufficient content with JS-shell indicators.
- Bounded concurrency: Uses an independent threading.Semaphore(max_concurrency)
  separate from HTTP worker pools.
- SSRF-enforced: Intercepts every browser network request (main document, redirects,
  XHR/fetch, scripts, images, frames) and validates hostnames + resolved IPs against
  Agent 2's url_guardrails before allowing the request to proceed.
"""

from dataclasses import dataclass, field
import hashlib
import ipaddress
import logging
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from app.core.security.url_guardrails import (
    is_hostname_obviously_internal,
    is_safe_destination_ip,
    validate_url,
)
from app.crawler.classifier import DeterministicPageClassifier
from app.crawler.html_extractor import DeterministicHTMLExtractor
from app.intelligence.models import PageArtifact

logger = logging.getLogger(__name__)

_SEMAPHORE_LOCK = threading.Lock()
_BROWSER_SEMAPHORES: Dict[int, threading.Semaphore] = {}


def _get_browser_semaphore(max_concurrency: int) -> threading.Semaphore:
    bounded = max(1, min(4, int(max_concurrency)))
    with _SEMAPHORE_LOCK:
        sem = _BROWSER_SEMAPHORES.get(bounded)
        if sem is None:
            sem = threading.Semaphore(bounded)
            _BROWSER_SEMAPHORES[bounded] = sem
        return sem


@dataclass
class FallbackDecision:
    should_fallback: bool
    reason: str
    target_urls: List[str] = field(default_factory=list)
    per_page_reasons: Dict[str, str] = field(default_factory=dict)


@dataclass
class PlaywrightRenderResult:
    fallback_triggered: bool = False
    fallback_succeeded: bool = False
    fallback_reason: Optional[str] = None
    fallback_error: Optional[str] = None
    pages_rendered: int = 0
    rendering_duration_ms: int = 0
    blocked_requests: int = 0
    artifacts: List[PageArtifact] = field(default_factory=list)


def validate_browser_request_url(
    url: str,
    resolver: Optional[Callable[..., Any]] = None,
) -> Tuple[bool, str]:
    """
    Validates every Playwright network request (document, redirect, XHR/fetch, script, frame)
    against Agent 2 SSRF rules: scheme/port checks, internal hostname suffix checks, and
    live DNS resolution to publicly routable IPs only.
    """
    if not url or not isinstance(url, str):
        return False, "Empty URL"

    low = url.strip().lower()
    if low == "about:blank" or low.startswith("data:"):
        return True, "Allowed internal browser data/blank URL"

    try:
        normalized = validate_url(url.strip())
        parsed = urlsplit(normalized)
        if parsed.scheme.lower() not in ("http", "https"):
            return False, f"Disallowed scheme: {parsed.scheme}"
        host = parsed.hostname or ""
        if not host:
            return False, "Missing hostname"
    except Exception as exc:
        return False, f"URL structure rejected: {exc}"

    if is_hostname_obviously_internal(host):
        return False, f"Internal hostname blocked: {host}"

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)

    # Direct IP literal check
    try:
        ip_obj = ipaddress.ip_address(host)
        if not is_safe_destination_ip(ip_obj):
            return False, f"Unsafe IP destination blocked: {host}"
        return True, "Safe public IP"
    except ValueError:
        pass

    # Hostname DNS resolution check (fail closed)
    resolve_fn = resolver or socket.getaddrinfo
    try:
        addr_info = resolve_fn(host, port, type=socket.SOCK_STREAM)
    except Exception as exc:
        return False, f"DNS resolution failed for {host}: {exc}"

    if not addr_info:
        return False, f"No DNS records resolved for {host}"

    for entry in addr_info:
        ip_str = entry[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, f"Invalid resolved IP '{ip_str}' for {host}"
        if not is_safe_destination_ip(ip_obj):
            return False, f"Resolved IP '{ip_str}' for {host} is private/reserved/loopback"

    return True, "Safe resolved public host"


EXCLUDED_FALLBACK_PATH_SEGMENTS = frozenset({
    "login", "signin", "sign-in", "register", "signup", "sign-up",
    "forgot-password", "reset-password", "account", "cart", "checkout",
    "auth", "wp-admin", "admin", "logout",
})


def is_excluded_fallback_route(url: str) -> bool:
    """
    Deterministic path-segment check excluding auth, account, cart, and admin routes
    from consuming scarce Playwright fallback slots.
    """
    if not url:
        return False
    path = (urlsplit(url).path or "").strip("/").lower()
    if not path:
        return False
    segments = [seg for seg in path.split("/") if seg]
    return any(seg in EXCLUDED_FALLBACK_PATH_SEGMENTS for seg in segments)


def _fallback_page_priority(art: PageArtifact) -> int:
    ptype = (getattr(art, "page_type", "") or "").lower()
    if ptype in ("home", "homepage") or getattr(art, "crawl_depth", 1) == 0:
        return 0
    if ptype == "contact":
        return 1
    if ptype in ("about", "company"):
        return 2
    if ptype in ("leadership", "team", "board", "management"):
        return 3
    if ptype == "locations":
        return 4
    if ptype in ("products", "services", "solutions"):
        return 5
    if ptype in ("technology", "industry"):
        return 6
    return 7


def evaluate_http_extraction_quality(
    artifacts: List[PageArtifact],
    max_pages: int = 2,
) -> FallbackDecision:
    """
    Determines per-page whether selective Playwright fallback is justified.
    A rich homepage never blocks fallback for a sparse Contact/Leadership/Team/About page.
    Excludes auth/account/cart/admin routes and prioritizes Homepage -> Contact -> About ->
    Leadership/Team/Board/Management -> Locations -> Products/Services -> Tech/Industry -> Other.
    """
    if not artifacts:
        return FallbackDecision(should_fallback=False, reason="No HTTP artifacts available")

    ok_artifacts = [a for a in artifacts if 200 <= int(getattr(a, "http_status", 0) or 0) < 400]
    if not ok_artifacts:
        return FallbackDecision(should_fallback=False, reason="No 2xx/3xx HTTP pages to render")

    sparse_targets: List[Tuple[int, int, str, str]] = []
    reasons: List[str] = []
    for idx, art in enumerate(ok_artifacts):
        url = art.final_url or art.requested_url
        if is_excluded_fallback_route(url):
            continue

        text_len = len((getattr(art, "clean_body_text", "") or "").strip())
        heading_cnt = len(getattr(art, "headings", []) or [])
        script_cnt = len(getattr(art, "script_sources", []) or [])
        anchor_cnt = len(getattr(art, "anchor_links", []) or [])
        diag = getattr(art, "parser_diagnostics", {}) or {}
        shell_inds = list(diag.get("js_shell_indicators") or [])

        # Per-page sufficiency check: if THIS page already has rich HTTP content, keep HTTP
        if text_len >= 250 and heading_cnt >= 1:
            continue

        is_sparse = text_len < 200 and heading_cnt < 2
        has_js_signal = (
            bool(shell_inds)
            or (text_len < 120 and script_cnt >= 2)
            or (anchor_cnt == 0 and script_cnt >= 2 and text_len < 220)
        )
        if is_sparse and has_js_signal:
            prio = _fallback_page_priority(art)
            page_reason_list = list(shell_inds) if shell_inds else ["sparse_text_with_scripts"]
            page_reason = ", ".join(page_reason_list)
            sparse_targets.append((prio, idx, url, page_reason))
            for ind in page_reason_list:
                if ind not in reasons:
                    reasons.append(ind)

    if not sparse_targets:
        return FallbackDecision(
            should_fallback=False,
            reason="HTTP extraction yielded sufficient content on all evaluated pages",
        )

    sparse_targets.sort(key=lambda x: (x[0], x[1]))
    dedup_urls: List[str] = []
    per_page_reasons: Dict[str, str] = {}
    for _, _, u, p_reason in sparse_targets:
        if u not in dedup_urls:
            dedup_urls.append(u)
            per_page_reasons[u] = p_reason
        if len(dedup_urls) >= max_pages:
            break

    return FallbackDecision(
        should_fallback=True,
        reason=", ".join(reasons) or "insufficient_http_content",
        target_urls=dedup_urls,
        per_page_reasons=per_page_reasons,
    )


def should_discover_js_navigation(
    artifacts: List[PageArtifact],
    canonical_origin: str,
    min_internal_links: int = 2,
) -> Optional[str]:
    """
    Returns the homepage URL if HTTP crawling discovered too few internal links
    AND the homepage exhibits JS-shell or heavy script indicators, warranting a
    bounded navigation-link discovery render.
    """
    if not artifacts:
        return None

    origin_host = (urlsplit(canonical_origin).hostname or "").lower()
    internal_links = set()
    home_art: Optional[PageArtifact] = None
    for art in artifacts:
        if getattr(art, "crawl_depth", 1) == 0 or (getattr(art, "page_type", "") or "").lower() in ("home", "homepage"):
            if home_art is None:
                home_art = art
        for link_url, _ in (getattr(art, "anchor_links", []) or []):
            if not link_url:
                continue
            parsed = urlsplit(link_url)
            host = (parsed.hostname or "").lower()
            if not host or host == origin_host:
                internal_links.add(link_url)

    if len(internal_links) > min_internal_links or home_art is None:
        return None

    diag = getattr(home_art, "parser_diagnostics", {}) or {}
    shell_inds = list(diag.get("js_shell_indicators") or [])
    script_cnt = len(getattr(home_art, "script_sources", []) or [])
    if shell_inds or script_cnt >= 2:
        return home_art.final_url or home_art.requested_url
    return None


class PlaywrightRenderer:
    """Bounded, SSRF-protected Playwright fallback renderer."""

    def __init__(
        self,
        max_concurrency: int = 2,
        navigation_timeout_ms: int = 12000,
        render_wait_ms: int = 1500,
        max_pages: int = 2,
        max_total_duration_seconds: float = 20.0,
    ):
        self.max_concurrency = max(1, min(4, int(max_concurrency)))
        self.navigation_timeout_ms = navigation_timeout_ms
        self.render_wait_ms = render_wait_ms
        self.max_pages = max_pages
        self.max_total_duration_seconds = max_total_duration_seconds
        self.extractor = DeterministicHTMLExtractor()
        self.classifier = DeterministicPageClassifier()

    def render_urls(
        self,
        urls: List[str],
        fallback_reason: str = "js_shell_detected",
        existing_artifacts: Optional[List[PageArtifact]] = None,
    ) -> PlaywrightRenderResult:
        """
        Renders target URLs in an isolated Playwright BrowserContext under bounded
        concurrency, strict timeouts, and full SSRF request interception.
        Never raises to caller; returns PlaywrightRenderResult with failure details if any.
        """
        result = PlaywrightRenderResult(
            fallback_triggered=bool(urls),
            fallback_reason=fallback_reason,
        )
        if not urls:
            return result

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            result.fallback_error = f"Playwright unavailable: {exc}"
            return result

        sem = _get_browser_semaphore(self.max_concurrency)
        start_time = time.monotonic()
        existing_by_url = {
            (a.final_url or a.requested_url): a for a in (existing_artifacts or [])
        }

        acquired = sem.acquire(timeout=min(10.0, self.max_total_duration_seconds))
        if not acquired:
            result.fallback_error = "Browser concurrency slots exhausted (timeout)"
            return result

        browser = None
        context = None
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    ignore_https_errors=False,
                    java_script_enabled=True,
                )

                def _ssrf_route_handler(route: Any) -> None:
                    req_url = route.request.url
                    allowed, _why = validate_browser_request_url(req_url)
                    if not allowed:
                        result.blocked_requests += 1
                        route.abort("blockedbyclient")
                    else:
                        route.continue_()

                context.route("**/*", _ssrf_route_handler)

                for target_url in urls[: self.max_pages]:
                    if (time.monotonic() - start_time) >= self.max_total_duration_seconds:
                        break
                    allowed_init, init_why = validate_browser_request_url(target_url)
                    if not allowed_init:
                        result.blocked_requests += 1
                        result.fallback_error = init_why
                        continue

                    page = None
                    try:
                        page = context.new_page()
                        page.set_default_navigation_timeout(self.navigation_timeout_ms)
                        resp = page.goto(
                            target_url,
                            wait_until="domcontentloaded",
                            timeout=self.navigation_timeout_ms,
                        )
                        # Bounded wait for JS hydration (never infinite networkidle)
                        page.wait_for_timeout(self.render_wait_ms)

                        final_url = page.url or target_url
                        allowed_final, final_why = validate_browser_request_url(final_url)
                        if not allowed_final:
                            result.blocked_requests += 1
                            result.fallback_error = f"Redirect blocked: {final_why}"
                            continue

                        rendered_html = page.content() or ""
                        http_status = resp.status if resp is not None else 200
                        extracted = self.extractor.extract(html_text=rendered_html, base_url=final_url)
                        clean_text = extracted.get("clean_body_text", "") or ""
                        prev_art = existing_by_url.get(target_url) or existing_by_url.get(final_url)
                        prev_len = len((prev_art.clean_body_text or "").strip()) if prev_art else 0

                        # Preserve original HTTP headers if available
                        safe_headers = dict(prev_art.headers) if prev_art else {}
                        classification = self.classifier.classify(
                            url=final_url,
                            title=extracted.get("title") or "",
                            headings=extracted.get("headings", []),
                        )
                        content_hash = hashlib.sha256(rendered_html.encode("utf-8", errors="ignore")).hexdigest()
                        diag = dict(extracted.get("parser_diagnostics", {}))
                        diag["extraction_source"] = "playwright_fallback"
                        diag["fallback_reason"] = fallback_reason
                        diag["http_text_len"] = prev_len
                        diag["rendered_text_len"] = len(clean_text.strip())

                        rendered_art = PageArtifact(
                            requested_url=target_url,
                            final_url=final_url,
                            http_status=http_status,
                            crawl_depth=prev_art.crawl_depth if prev_art else 0,
                            page_type=prev_art.page_type if prev_art else classification.category,
                            content_hash=content_hash,
                            response_time_ms=int((time.monotonic() - start_time) * 1000),
                            headers=safe_headers,
                            title=extracted.get("title"),
                            meta_tags=extracted.get("meta_tags", {}),
                            json_ld_blocks=extracted.get("json_ld_blocks", []),
                            headings=extracted.get("headings", []),
                            lead_snippet=extracted.get("snippet", ""),
                            clean_body_text=clean_text,
                            anchor_links=extracted.get("links", []),
                            script_sources=extracted.get("script_sources", []),
                            stylesheet_urls=extracted.get("stylesheet_urls", []),
                            inline_script_snippets=extracted.get("inline_script_snippets", []),
                            html_comments=extracted.get("html_comments", []),
                            dom_markers=extracted.get("dom_markers", []),
                            structured_sections=extracted.get("structured_sections", {}),
                            parser_diagnostics=diag,
                        )
                        result.artifacts.append(rendered_art)
                        result.pages_rendered += 1
                    except Exception as page_exc:
                        logger.warning("Playwright page render failed for %s: %s", target_url, page_exc)
                        result.fallback_error = f"{type(page_exc).__name__}: {page_exc}"
                    finally:
                        if page is not None:
                            try:
                                page.close()
                            except Exception:
                                pass

                result.fallback_succeeded = result.pages_rendered > 0
        except Exception as exc:
            logger.warning("Playwright browser lifecycle error: %s", exc)
            result.fallback_error = f"{type(exc).__name__}: {exc}"
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
            sem.release()
            result.rendering_duration_ms = int((time.monotonic() - start_time) * 1000)

        return result

    def discover_navigation_links(self, url: str) -> List[Tuple[str, str]]:
        """
        Bounded Playwright navigation-link discovery for JS-only menus/sidebars.
        Only invoked when HTTP crawling found <= 2 internal links on a JS-shell homepage.
        Returns (href, anchor_text) tuples; never raises.
        """
        allowed_init, _why = validate_browser_request_url(url)
        if not allowed_init:
            return []

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return []

        sem = _get_browser_semaphore(self.max_concurrency)
        acquired = sem.acquire(timeout=min(10.0, self.max_total_duration_seconds))
        if not acquired:
            return []

        browser = None
        context = None
        page = None
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    ignore_https_errors=False,
                    java_script_enabled=True,
                )

                def _ssrf_route_handler(route: Any) -> None:
                    allowed, _ = validate_browser_request_url(route.request.url)
                    if not allowed:
                        route.abort("blockedbyclient")
                    else:
                        route.continue_()

                context.route("**/*", _ssrf_route_handler)
                page = context.new_page()
                page.set_default_navigation_timeout(self.navigation_timeout_ms)
                page.goto(url, wait_until="domcontentloaded", timeout=self.navigation_timeout_ms)
                page.wait_for_timeout(self.render_wait_ms)
                final_url = page.url or url
                allowed_final, _ = validate_browser_request_url(final_url)
                if not allowed_final:
                    return []
                rendered_html = page.content() or ""
                extracted = self.extractor.extract(html_text=rendered_html, base_url=final_url)
                return list(extracted.get("links", []) or [])
        except Exception as exc:
            logger.warning("Playwright navigation discovery failed for %s: %s", url, exc)
            return []
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
            sem.release()

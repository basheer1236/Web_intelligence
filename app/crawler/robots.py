"""
app/crawler/robots.py
Milestone 4.4.5.1 Phase A: Configurable, status-aware robots.txt policy manager.
Retrieves and evaluates robots.txt using Phase 2 SafeSession with RFC 9309 compliance.
Features bounded cache with expiration, origin rate limiting integration, granular HTTP 4xx/5xx handling,
and explicit recording of whether crawling was permitted by rule evaluation or resource unavailability.
"""

import logging
import threading
import time
from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from app.core.security.exceptions import HTTPTimeoutError, SecurityError
from app.core.security.safe_session import SafeSession
from app.crawler.config import RobotsPolicy

logger = logging.getLogger(__name__)


class RobotsDecisionCache:
    """
    Thread-safe bounded in-memory cache with TTL for robots.txt policies.
    Evicts the oldest entries when capacity is reached.
    """

    def __init__(self, max_entries: int = 1000, ttl_seconds: float = 3600.0):
        self._max_entries = max_entries
        self._ttl_seconds = ttl_seconds
        self._cache: Dict[str, Tuple[float, str, Optional[RobotFileParser], str]] = {}
        self._lock = threading.Lock()
        self._inflight: Dict[str, threading.Event] = {}

    def acquire_inflight(self, origin: str) -> Tuple[bool, threading.Event]:
        """
        Coordinates concurrent cache misses for the same origin.
        Returns (is_leader, event). The leader fetches robots.txt and calls
        release_inflight(origin); followers wait on event and read from cache.
        """
        with self._lock:
            existing = self._inflight.get(origin)
            if existing is not None:
                return False, existing
            evt = threading.Event()
            self._inflight[origin] = evt
            return True, evt

    def release_inflight(self, origin: str) -> None:
        """Signals waiting followers that the origin robots.txt fetch has finished."""
        with self._lock:
            evt = self._inflight.pop(origin, None)
        if evt is not None:
            evt.set()

    def get(self, origin: str) -> Optional[Tuple[str, Optional[RobotFileParser], str]]:
        """Retrieves cached status, parser, and decision reason if not expired."""
        with self._lock:
            entry = self._cache.get(origin)
            if not entry:
                return None
            ts, status, parser, reason = entry
            if (time.time() - ts) > self._ttl_seconds:
                self._cache.pop(origin, None)
                return None
            return status, parser, reason

    def set(
        self,
        origin: str,
        status: str,
        parser: Optional[RobotFileParser],
        reason: str,
    ) -> None:
        """Stores policy evaluation result with LRU-style eviction on capacity limit."""
        with self._lock:
            if len(self._cache) >= self._max_entries and origin not in self._cache:
                oldest_key = min(self._cache.keys(), key=lambda k: self._cache[k][0], default=None)
                if oldest_key:
                    self._cache.pop(oldest_key, None)
            self._cache[origin] = (time.time(), status, parser, reason)

    def clear(self) -> None:
        """Flushes the cache."""
        with self._lock:
            self._cache.clear()


# Process-wide shared robots policy cache
GLOBAL_ROBOTS_CACHE = RobotsDecisionCache()


class RobotsTxtManager:
    """
    Retrieves, caches, and parses robots.txt using the pinned, SSRF-safe networking session.
    Provides deterministic authorization checks for outbound page crawling with RFC 9309 semantics.
    """

    def __init__(
        self,
        session: SafeSession,
        user_agent: str,
        respect_robots_txt: Optional[bool] = None,
        policy: Optional[RobotsPolicy] = None,
        cache: Optional[RobotsDecisionCache] = None,
    ):
        self.session = session
        self.user_agent = user_agent

        # Centralized configuration model initialization
        if policy is not None:
            self.policy = policy.model_copy()
            if respect_robots_txt is not None:
                self.policy.respect_robots_txt = respect_robots_txt
        else:
            self.policy = RobotsPolicy(
                respect_robots_txt=respect_robots_txt if respect_robots_txt is not None else True
            )

        self.cache = cache
        self.parser: Optional[RobotFileParser] = None
        self.status: str = "NOT_EVALUATED"
        self.decision_reason: str = "NOT_EVALUATED"
        self.http_status_code: Optional[int] = None
        self.sitemap_urls: List[str] = []

    @property
    def respect_robots_txt(self) -> bool:
        """Backward-compatible property for respect_robots_txt."""
        return self.policy.respect_robots_txt

    @respect_robots_txt.setter
    def respect_robots_txt(self, val: bool) -> None:
        self.policy.respect_robots_txt = bool(val)

    def fetch_and_parse(self, canonical_origin: str, total_timeout: Optional[float] = None) -> None:
        """
        Fetches robots.txt from <canonical_origin>/robots.txt or retrieves from bounded cache.
        Enforces RFC 9309 failure semantics and explicit application policy:
        - Cache hit: Reuses status, parsed rules, and decision reason without outbound network request.
        - Disabled: Sets DISABLED and permits crawling.
        - HTTP 200: Parsed and evaluated via RobotFileParser.
        - HTTP 404/410: Treated as NOT_FOUND (unavailable); permissive crawl.
        - HTTP 4xx (including 406): Treated as unavailable under RFC 9309; permits crawling if allow_on_4xx is True (UNAVAILABLE_PERMISSIVE_4XX).
        - HTTP 401 / 403: Conservative policy: deny crawling (FORBIDDEN).
        - HTTP 5xx: Server error -> fail-closed per RFC 9309 (HTTP_5xx).
        - Timeout / DNS / Network failures: Fail-closed (TIMEOUT / FETCH_FAILED).
        - Malformed: Recorded as MALFORMED; evaluated permissively per RFC 9309 fallback.
        """
        if not self.policy.respect_robots_txt:
            self.status = "DISABLED"
            self.decision_reason = "Robots policy disabled by application configuration"
            logger.debug("Robots policy disabled for %s; permissive crawl permitted", canonical_origin)
            return

        # 1. Check bounded cache if attached
        if self.cache is not None:
            cached = self.cache.get(canonical_origin)
            if cached:
                self.status, self.parser, self.decision_reason = cached
                logger.debug(
                    "Robots policy cache hit for %s: status=%s, reason=%s",
                    canonical_origin,
                    self.status,
                    self.decision_reason,
                )
                return

        robots_url = f"{canonical_origin.rstrip('/')}/robots.txt"
        self.parser = RobotFileParser()
        self.parser.set_url(robots_url)

        try:
            get_kwargs = {
                "allow_redirects": True,
                "headers": {
                    "User-Agent": self.user_agent,
                    "Accept": "text/plain,text/html,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            }
            if total_timeout is not None:
                get_kwargs["total_timeout"] = total_timeout

            resp = self.session.get(robots_url, **get_kwargs)
            self.http_status_code = resp.status_code

            if resp.status_code == 200:
                text_content = resp.text or ""
                lines = text_content.splitlines()
                self.sitemap_urls = [
                    line.split(":", 1)[1].strip()
                    for line in lines
                    if line.strip().lower().startswith("sitemap:") and ":" in line
                ]
                try:
                    self.parser.parse(lines)
                    self.status = "PARSED"
                    self.decision_reason = f"Parsed {len(lines)} rules from HTTP 200 response"
                    logger.info("Successfully parsed robots.txt for %s (%d lines)", canonical_origin, len(lines))
                except Exception as parse_err:
                    self.status = "MALFORMED"
                    self.decision_reason = f"Malformed robots.txt content: {parse_err}"
                    logger.warning("Malformed robots.txt content for %s: %s", canonical_origin, parse_err)

            elif resp.status_code in (404, 410):
                self.status = "NOT_FOUND"
                self.decision_reason = f"HTTP {resp.status_code} not found; site has no robots policy (permissive)"
                logger.debug("No robots.txt found for %s (status %d); permissive mode", canonical_origin, resp.status_code)

            elif resp.status_code in (401, 403):
                # Conservative policy: explicitly unauthorized or forbidden
                self.status = "FORBIDDEN"
                self.decision_reason = f"HTTP {resp.status_code} Forbidden; crawl denied per conservative policy"
                logger.warning("Robots.txt restricted (%d) for %s; restricting crawl", resp.status_code, canonical_origin)

            elif 400 <= resp.status_code < 500:
                # Other HTTP 4xx (including 406 Not Acceptable): RFC 9309 treats as unavailable resource
                if self.policy.allow_on_4xx:
                    self.status = "UNAVAILABLE_PERMISSIVE_4XX"
                    self.decision_reason = f"HTTP {resp.status_code} treated as unavailable under RFC 9309; crawling permitted"
                    logger.info("Robots.txt unavailable (%d) for %s; crawling permitted under RFC 9309 policy", resp.status_code, canonical_origin)
                else:
                    self.status = f"BLOCKED_HTTP_{resp.status_code}"
                    self.decision_reason = f"HTTP {resp.status_code} rejected by application policy"
                    logger.warning("Robots.txt HTTP %d for %s denied by application policy", resp.status_code, canonical_origin)

            elif 500 <= resp.status_code < 600:
                # HTTP 5xx: Check deny_on_5xx policy
                if not self.policy.deny_on_5xx:
                    self.status = "UNAVAILABLE_PERMISSIVE_5XX"
                    self.decision_reason = f"HTTP {resp.status_code} server error; crawling permitted per application policy"
                    logger.info("Robots.txt server error (%d) for %s; crawling permitted per policy", resp.status_code, canonical_origin)
                else:
                    self.status = f"HTTP_{resp.status_code}"
                    self.decision_reason = f"HTTP {resp.status_code} server error; restricting crawl per RFC 9309"
                    logger.warning("Robots.txt server error (%d) for %s; restricting crawl per RFC 9309", resp.status_code, canonical_origin)

            else:
                self.status = f"HTTP_{resp.status_code}"
                self.decision_reason = f"Unexpected HTTP status {resp.status_code}"
                logger.warning("Robots.txt unexpected status (%d) for %s", resp.status_code, canonical_origin)

        except HTTPTimeoutError as timeout_err:
            if not self.policy.deny_on_timeout:
                self.status = "TIMEOUT_PERMISSIVE"
                self.decision_reason = f"Robots.txt timed out; crawling permitted per application policy: {timeout_err}"
                logger.info("Robots.txt timed out for %s; crawling permitted per policy", canonical_origin)
            else:
                self.status = "TIMEOUT"
                self.decision_reason = f"Robots.txt request timed out: {timeout_err}"
                logger.warning("Robots.txt timed out for %s: %s", canonical_origin, timeout_err)
        except SecurityError as sec_err:
            self.status = "SECURITY_BLOCKED"
            self.decision_reason = f"Robots.txt fetch blocked by security guardrails: {sec_err}"
            logger.warning("Robots.txt security violation for %s: %s", canonical_origin, sec_err)
        except Exception as exc:
            self.status = "FETCH_FAILED"
            self.decision_reason = f"Failed to fetch robots.txt: {exc}"
            logger.warning("Failed to fetch robots.txt for %s: %s", canonical_origin, exc)

        # Store in bounded cache if attached
        if self.cache is not None:
            self.cache.set(canonical_origin, self.status, self.parser, self.decision_reason)

    def is_allowed(self, target_url: str) -> bool:
        """
        Checks whether our User-Agent is permitted to fetch target_url.
        Policy evaluation:
        - DISABLED: True (policy disabled).
        - UNAVAILABLE_PERMISSIVE_4XX, UNAVAILABLE_PERMISSIVE_5XX, TIMEOUT_PERMISSIVE, or NOT_FOUND: True.
        - PARSED: Evaluates rules via RobotFileParser.
        - FORBIDDEN (401/403), HTTP_5xx, TIMEOUT, SECURITY_BLOCKED, FETCH_FAILED: False.
        """
        if not self.policy.respect_robots_txt or self.status in (
            "DISABLED",
            "UNAVAILABLE_PERMISSIVE_4XX",
            "UNAVAILABLE_PERMISSIVE_5XX",
            "TIMEOUT_PERMISSIVE",
            "NOT_FOUND",
        ):
            return True

        if self.status == "PARSED" and self.parser:
            try:
                allowed = bool(self.parser.can_fetch(self.user_agent, target_url))
                if not allowed:
                    self.decision_reason = f"Explicit disallow rule matched for user-agent '{self.user_agent}' on {target_url}"
                return allowed
            except Exception as e:
                logger.warning("Error evaluating robots.txt rule for %s: %s", target_url, e)
                return False

        if self.status == "MALFORMED":
            # RFC 9309: Unparseable lines ignored; if entire file malformed, allow if 4xx policy permits
            return bool(self.policy.allow_on_4xx)

        # Fail closed on all blocked states
        return False

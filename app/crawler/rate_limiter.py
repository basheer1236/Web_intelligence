"""
app/crawler/rate_limiter.py
Thread-safe, per-origin politeness rate limiter for website intelligence crawling.
Guarantees that consecutive HTTP requests to the same canonical origin are spaced
by at least `polite_delay_seconds`, while distinct origins execute without contention.
"""

from collections.abc import Callable
import logging
import threading
import time
from typing import Dict, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)


def normalize_origin_key(origin_or_url: str) -> str:
    """
    Extracts and normalizes the canonical origin key (scheme + registered host + port).
    Strips 'www.' prefix to treat apex and www hosts identically under politeness policy.
    """
    if not origin_or_url or not isinstance(origin_or_url, str):
        return ""
    candidate = origin_or_url.strip()
    if "://" not in candidate:
        candidate = f"https://{candidate}"
    try:
        parsed = urlsplit(candidate)
        scheme = (parsed.scheme or "https").lower()
        host = (parsed.hostname or "").lower().strip()
        if host.startswith("www."):
            host = host[4:]
        port = f":{parsed.port}" if parsed.port and parsed.port not in (80, 443) else ""
        return f"{scheme}://{host}{port}"
    except Exception:
        return origin_or_url.strip().lower()


class OriginRateLimiter:
    """
    Thread-safe per-origin rate limiter for crawler politeness.
    Ensures that consecutive requests to the same origin are spaced by at least `delay_seconds`.
    Supports injectable clock and sleep functions for fully deterministic testing without wall-clock delays.
    """

    def __init__(
        self,
        time_func: Optional[Callable[[], float]] = None,
        sleep_func: Optional[Callable[[float], None]] = None,
    ):
        self._time_func: Callable[[], float] = time_func or time.monotonic
        self._sleep_func: Callable[[float], None] = sleep_func or time.sleep
        self._registry_lock = threading.Lock()
        self._origin_locks: Dict[str, threading.Lock] = {}
        self._last_request_times: Dict[str, float] = {}

    def _get_origin_lock(self, norm_origin: str) -> threading.Lock:
        """Retrieves or creates a thread-safe lock for a specific origin."""
        with self._registry_lock:
            lock = self._origin_locks.get(norm_origin)
            if lock is None:
                lock = threading.Lock()
                self._origin_locks[norm_origin] = lock
            return lock

    def acquire(
        self,
        origin_or_url: str,
        delay_seconds: float = 0.5,
        max_wait: Optional[float] = None,
    ) -> float:
        """
        Coordinates and enforces the politeness delay for a target origin.

        Args:
            origin_or_url: Target origin or URL to rate-limit.
            delay_seconds: Minimum delay in seconds between consecutive requests to this origin.
            max_wait: Maximum wall-clock budget available to wait. If the required wait would
                      exceed max_wait, returns -1.0 without sleeping.

        Returns:
            The number of seconds waited (>= 0.0), or -1.0 if max_wait would be exceeded.
        """
        if delay_seconds <= 0.0:
            return 0.0

        norm_origin = normalize_origin_key(origin_or_url)
        if not norm_origin:
            return 0.0

        origin_lock = self._get_origin_lock(norm_origin)
        with origin_lock:
            now = self._time_func()
            last_time = self._last_request_times.get(norm_origin)
            time_to_wait = 0.0

            if last_time is not None:
                elapsed = now - last_time
                remaining_delay = delay_seconds - elapsed
                if remaining_delay > 0.0:
                    time_to_wait = remaining_delay

            if time_to_wait > 0.0:
                if max_wait is not None and time_to_wait > max_wait:
                    # Politeness delay exceeds remaining crawl budget; do not violate deadline
                    logger.warning(
                        "Politeness wait for %s (%.2fs) exceeds remaining budget (%.2fs)",
                        norm_origin,
                        time_to_wait,
                        max_wait,
                    )
                    return -1.0
                self._sleep_func(time_to_wait)

            # Record timestamp of request after wait completes
            self._last_request_times[norm_origin] = self._time_func()
            return time_to_wait

    def record_request(self, origin_or_url: str) -> None:
        """Explicitly records that a request was dispatched to this origin."""
        norm_origin = normalize_origin_key(origin_or_url)
        if norm_origin:
            origin_lock = self._get_origin_lock(norm_origin)
            with origin_lock:
                self._last_request_times[norm_origin] = self._time_func()

    def get_last_request_time(self, origin_or_url: str) -> Optional[float]:
        """Returns the recorded timestamp of the last request to the given origin, or None."""
        norm_origin = normalize_origin_key(origin_or_url)
        with self._registry_lock:
            return self._last_request_times.get(norm_origin)

    def reset(self) -> None:
        """Resets all per-origin tracking state (useful between tests)."""
        with self._registry_lock:
            self._origin_locks.clear()
            self._last_request_times.clear()

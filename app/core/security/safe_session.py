"""
app/core/security/safe_session.py
Hardened HTTP session enforcing pre-flight validation, socket IP pinning,
bounded redirect re-validation, sensitive header stripping, and streaming size limits.
"""

import logging
import socket
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse
import uuid

import requests
import urllib3

from app.core.security.dns_resolver import resolve_and_validate_host
from app.core.security.exceptions import (
    HTTPTimeoutError,
    ResponseTooLargeError,
    SSRFError,
    TooManyRedirectsError,
)
from app.core.security.safe_adapter import SafeDNSAdapter
from app.core.security.url_guardrails import validate_url

logger = logging.getLogger(__name__)

# Headers stripped when cross-origin redirect occurs
SENSITIVE_HEADER_NAMES: Set[str] = {
    "authorization",
    "cookie",
    "proxy-authorization",
    "x-api-key",
    "x-auth-token",
    "token",
}

DEFAULT_MAX_REDIRECTS = 5
DEFAULT_TOTAL_TIMEOUT = 10.0
DEFAULT_CONNECT_TIMEOUT = 3.0
DEFAULT_READ_TIMEOUT = 7.0
DEFAULT_MAX_BODY_BYTES = 5 * 1024 * 1024  # 5 MB

# Standard browser client headers to prevent false-positive blocks by WAFs (Mod_Security, Cloudflare, Akamai)
DEFAULT_CLIENT_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Upgrade-Insecure-Requests": "1",
}


class SafeSession:
    """
    Hardened HTTP client managing pre-flight validation, destination IP pinning,
    and iterative redirect verification.
    """

    def __init__(
        self,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        total_timeout: float = DEFAULT_TOTAL_TIMEOUT,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        read_timeout: float = DEFAULT_READ_TIMEOUT,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
        default_headers: Optional[Dict[str, str]] = None,
    ):
        self.max_redirects = max_redirects
        self.total_timeout = total_timeout
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.max_body_bytes = max_body_bytes
        self.default_headers = dict(default_headers) if default_headers is not None else dict(DEFAULT_CLIENT_HEADERS)

        self._thread_local = threading.local()
        self._sessions_lock = threading.Lock()
        self._all_sessions: List[requests.Session] = []

        # Eagerly initialize session for the creating thread (preserves self.adapter compatibility)
        initial_session = self._get_session()
        self.adapter = initial_session.get_adapter("https://")

    def _create_thread_session(self) -> requests.Session:
        """Creates an isolated requests.Session with SafeDNSAdapter for the current thread."""
        sess = requests.Session()
        sess.headers.clear()
        sess.headers.update(self.default_headers)
        adapter = SafeDNSAdapter()
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        with self._sessions_lock:
            self._all_sessions.append(sess)
        return sess

    def _get_session(self) -> requests.Session:
        """Returns the thread-local requests.Session, creating it lazily if needed."""
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = self._create_thread_session()
            self._thread_local.session = sess
        return sess

    @property
    def session(self) -> requests.Session:
        """Thread-local requests.Session for the calling thread."""
        return self._get_session()

    def close(self) -> None:
        """Closes all thread-local sessions and releases adapter connection pools."""
        with self._sessions_lock:
            sessions_to_close = list(self._all_sessions)
            self._all_sessions.clear()
        for sess in sessions_to_close:
            try:
                sess.close()
            except Exception as exc:
                logger.debug("Error closing thread-local SafeSession: %s", exc)
        if hasattr(self._thread_local, "session"):
            delattr(self._thread_local, "session")

    def _strip_sensitive_headers(
        self, headers: Dict[str, str], old_url: str, new_url: str
    ) -> Dict[str, str]:
        """Strips credentials and tokens when redirect traverses cross-origin."""
        old_parsed = urlparse(old_url)
        new_parsed = urlparse(new_url)
        origin_changed = (
            new_parsed.scheme != old_parsed.scheme
            or new_parsed.hostname != old_parsed.hostname
            or new_parsed.port != old_parsed.port
        )
        if origin_changed:
            return {
                k: v for k, v in headers.items()
                if k.lower() not in SENSITIVE_HEADER_NAMES
            }
        return dict(headers)

    def _switch_redirect_method(
        self, status_code: int, method: str, data: Any = None, json: Any = None
    ) -> Tuple[str, Any, Any]:
        """Applies HTTP redirect method rewrite rules (e.g. 301/302/303 rewrite to GET)."""
        if status_code in {301, 302, 303}:
            return "GET", None, None
        return method, data, json

    def request(
        self,
        method: str,
        url: str,
        allow_redirects: bool = True,
        redirect_validator: Optional[Any] = None,
        **kwargs,
    ) -> requests.Response:
        """
        Executes HTTP request through SafeDNSAdapter with full SSRF and redirect checks.
        Optionally accepts a redirect_validator(current_url, next_url) hook.
        """
        start_time = time.monotonic()
        total_timeout_override = kwargs.pop("total_timeout", None)
        effective_total_timeout = (
            float(total_timeout_override)
            if total_timeout_override is not None
            else float(self.total_timeout)
        )
        current_url = url
        current_method = method.upper()
        current_data = kwargs.get("data")
        current_json = kwargs.get("json")
        headers = dict(self.default_headers)
        if kwargs.get("headers"):
            headers.update(kwargs["headers"])
        verify = kwargs.get("verify", True)
        cert = kwargs.get("cert", None)

        redirect_count = 0
        redirect_chain: List[str] = []

        while True:
            # 1. Budget check
            elapsed = time.monotonic() - start_time
            remaining_time = effective_total_timeout - elapsed
            if remaining_time <= 0:
                raise HTTPTimeoutError(f"Total request deadline of {effective_total_timeout:.2f}s exceeded.")

            # Effective timeout per request attempt (clamped by overall remaining time)
            timeout_tuple = (
                min(self.connect_timeout, remaining_time),
                min(self.read_timeout, max(0.01, remaining_time - min(self.connect_timeout, remaining_time))),
            )

            # 2. Syntactic URL validation & host extraction
            validated_url = validate_url(current_url)
            parsed = urlparse(validated_url)
            port = parsed.port or (443 if parsed.scheme == "https" else 80)

            # 3. DNS resolution & IP safety check
            safe_ips = resolve_and_validate_host(parsed.hostname, port)
            pinned_ip = safe_ips[0]

            # 4. Prepare request with pinned IP attribute
            req = requests.Request(
                method=current_method,
                url=validated_url,
                headers=headers,
                data=current_data,
                json=current_json,
            )
            active_session = self._get_session()
            prep = active_session.prepare_request(req)
            prep._pinned_ip = pinned_ip
            prep._expected_host = parsed.hostname
            prep._request_id = uuid.uuid4().hex

            # 5. Dispatch via SafeDNSAdapter (never standard unpinned socket)
            try:
                resp = active_session.send(
                    prep,
                    timeout=timeout_tuple,
                    verify=verify,
                    cert=cert,
                    allow_redirects=False,
                    stream=True,
                )
            except requests.Timeout as exc:
                raise HTTPTimeoutError(f"Request to {validated_url} timed out: {exc}") from exc
            except (SSRFError, requests.exceptions.RequestException):
                raise

            # 6. Check for redirect
            if allow_redirects and resp.status_code in {301, 302, 303, 307, 308}:
                location = resp.headers.get("Location")
                if location:
                    redirect_count += 1
                    if redirect_count > self.max_redirects:
                        resp.close()
                        raise TooManyRedirectsError(
                            f"Exceeded maximum allowed redirects ({self.max_redirects}) for URL: {url}"
                        )

                    next_url = urljoin(validated_url, location)
                    next_parsed = urlparse(next_url)

                    # External policy hook (e.g. DomainCanonicalizer checking apex/origin boundary)
                    if redirect_validator:
                        redirect_validator(validated_url, next_url)

                    # Cross-origin header stripping (case-insensitive)
                    headers = self._strip_sensitive_headers(headers, validated_url, next_url)

                    # Method rewrite rules for 301/302/303
                    current_method, current_data, current_json = self._switch_redirect_method(
                        resp.status_code, current_method, current_data, current_json
                    )

                    redirect_chain.append(validated_url)
                    resp.close()
                    current_url = next_url
                    continue

            # Terminal non-redirect response reached
            break

        # 7. Incremental response-size and cumulative deadline enforcement
        cl_header = resp.headers.get("Content-Length")
        if cl_header:
            try:
                cl_int = int(cl_header)
                if cl_int > self.max_body_bytes:
                    resp.close()
                    raise ResponseTooLargeError(
                        f"Response Content-Length ({cl_int} bytes) exceeds limit of {self.max_body_bytes} bytes"
                    )
            except ValueError:
                pass

        chunks = []
        bytes_read = 0

        def _get_underlying_socket():
            raw_obj = getattr(resp, "raw", None)
            if not raw_obj:
                return None
            conn = getattr(raw_obj, "_connection", None)
            sock = getattr(conn, "sock", None)
            if sock and hasattr(sock, "settimeout"):
                return sock
            fp = getattr(raw_obj, "_fp", None)
            inner_fp = getattr(fp, "fp", None)
            raw_io = getattr(inner_fp, "raw", None) or getattr(fp, "raw", None)
            sock = getattr(raw_io, "_sock", None)
            if sock and hasattr(sock, "settimeout"):
                return sock
            return None

        try:
            raw_stream = getattr(resp, "raw", None)
            # Use read1 when raw stream is available: reads whatever is immediately available
            # without blocking to accumulate a complete buffer of chunk_size bytes.
            if raw_stream and hasattr(raw_stream, "read1"):
                while True:
                    # Check if stream has already cleanly closed at EOF
                    if getattr(raw_stream, "isclosed", lambda: False)() or getattr(raw_stream, "closed", False):
                        break

                    elapsed = time.monotonic() - start_time
                    remaining = effective_total_timeout - elapsed
                    if remaining <= 0:
                        resp.close()
                        raise HTTPTimeoutError(
                            f"Total request deadline of {effective_total_timeout:.2f}s exceeded during response streaming."
                        )

                    # Fail-closed enforcement: acquire physical socket
                    sock = _get_underlying_socket()
                    if sock is None:
                        resp.close()
                        raise HTTPTimeoutError(
                            "Fail-closed: unable to acquire physical socket to enforce streaming read deadline."
                        )

                    # Fail-closed enforcement: adjust socket timeout
                    try:
                        sock.settimeout(min(self.read_timeout, max(0.01, remaining)))
                    except (OSError, socket.error) as exc:
                        resp.close()
                        raise HTTPTimeoutError(
                            f"Fail-closed: socket timeout adjustment failed: {exc}"
                        ) from exc

                    try:
                        chunk = raw_stream.read1(8192, decode_content=True)
                    except (socket.timeout, urllib3.exceptions.ReadTimeoutError, urllib3.exceptions.TimeoutError) as exc:
                        resp.close()
                        raise HTTPTimeoutError(
                            f"Read timed out after {remaining:.2f}s remaining budget: {exc}"
                        ) from exc

                    if not chunk:
                        break

                    bytes_read += len(chunk)
                    if bytes_read > self.max_body_bytes:
                        resp.close()
                        raise ResponseTooLargeError(
                            f"Response stream exceeded limit of {self.max_body_bytes} bytes"
                        )
                    chunks.append(chunk)
            else:
                # Fallback for mocked responses in unit testing
                for chunk in resp.iter_content(chunk_size=8192):
                    if not chunk:
                        continue
                    if (time.monotonic() - start_time) > effective_total_timeout:
                        resp.close()
                        raise HTTPTimeoutError(
                            f"Total request deadline of {effective_total_timeout:.2f}s exceeded during response streaming."
                        )
                    bytes_read += len(chunk)
                    if bytes_read > self.max_body_bytes:
                        resp.close()
                        raise ResponseTooLargeError(
                            f"Response stream exceeded limit of {self.max_body_bytes} bytes"
                        )
                    chunks.append(chunk)
        finally:
            resp.close()

        resp._content = b"".join(chunks)
        resp.redirect_chain = redirect_chain
        resp.redirects_followed = redirect_count
        resp.pinned_ip = getattr(prep, "_pinned_ip", None)
        return resp

    def get(self, url: str, **kwargs) -> requests.Response:
        """Sends a GET request."""
        return self.request("GET", url, **kwargs)

    def head(self, url: str, **kwargs) -> requests.Response:
        """Sends a HEAD request."""
        return self.request("HEAD", url, **kwargs)

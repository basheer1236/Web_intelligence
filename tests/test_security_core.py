"""
tests/test_security_core.py
Comprehensive, hermetic unit tests for Agent 2 Security Core & Domain Canonicalization:
1. URL normalization, scheme & port validation
2. IANA special-purpose network denial matrix (RFC 6890 / 8190 IPv4 & IPv6 SSRF protection)
3. DNS resolution and DNS-rebinding immunity
4. Physical socket peer verification (_verify_socket_peer)
5. SafeSession redirect, header stripping, and 5MB body stream cap
6. Domain canonicalization and origin boundary enforcement
7. Parity verification with Agent 1 baseline behavior
"""

import ipaddress
import os
import socket
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.core.security.dns_resolver import (
    clear_dns_cache,
    resolve_and_validate_host,
    validate_untrusted_url,
)
from app.core.security.domain_canonicalizer import (
    CanonicalDomainResult,
    DomainCanonicalizer,
)
from app.core.security.exceptions import (
    BlockedRedirectError,
    DNSResolutionError,
    HTTPTimeoutError,
    InvalidURLError,
    ResponseTooLargeError,
    RestrictedPortError,
    SSRFError,
    TooManyRedirectsError,
    UnapprovedOriginError,
)
from app.core.security.safe_adapter import (
    InstrumentedHTTPConnection,
    InstrumentedHTTPSConnection,
    SafeDNSAdapter,
    _verify_socket_peer,
)
from app.core.security.safe_session import SafeSession
from app.core.security.url_guardrails import (
    ALLOWED_PORTS,
    are_origins_interchangeable,
    extract_canonical_origin,
    is_hostname_obviously_internal,
    is_safe_destination_ip,
    normalize_url,
    validate_url,
)


@pytest.fixture(autouse=True)
def clean_dns():
    clear_dns_cache()
    yield
    clear_dns_cache()


# ============================================================================
# 1. URL NORMALIZATION & SYNTAX TESTS
# ============================================================================

class TestURLGuardrails:

    def test_normalize_valid_urls(self):
        assert normalize_url("HTTP://Example.COM:80/path/") == "http://example.com:80/path/"
        assert normalize_url("https://example.com:443/test") == "https://example.com:443/test"
        assert normalize_url("  https://acme.org/about  ") == "https://acme.org/about"
        assert normalize_url("https://example.com.") == "https://example.com"

    def test_normalize_punycode(self):
        # Internationalized domain name (münchen.de -> xn--mnchen-3ya.de)
        url = "https://münchen.de/"
        normalized = normalize_url(url)
        assert "xn--mnchen-3ya.de" in normalized

    def test_reject_unsupported_schemes(self):
        for bad_scheme in ["ftp://example.com", "file:///etc/passwd", "gopher://host", "javascript:alert(1)"]:
            with pytest.raises(InvalidURLError, match="Unsupported scheme"):
                validate_url(bad_scheme)

    def test_reject_user_credentials(self):
        with pytest.raises(InvalidURLError, match="Embedded credentials"):
            validate_url("https://user:password@example.com/path")

    def test_reject_empty_or_whitespace_urls(self):
        with pytest.raises(InvalidURLError):
            validate_url("")
        with pytest.raises(InvalidURLError):
            validate_url("   ")

    def test_reject_missing_hostname(self):
        with pytest.raises(InvalidURLError, match="missing authority/host"):
            validate_url("https:///path/only")

    def test_reject_whitespace_in_host(self):
        with pytest.raises(InvalidURLError):
            validate_url("https://exam ple.com")

    def test_port_whitelist(self):
        # Permitted standard ports
        assert validate_url("http://example.com:80") == "http://example.com:80"
        assert validate_url("https://example.com:443") == "https://example.com:443"
        assert validate_url("http://example.com:8080") == "http://example.com:8080"
        assert validate_url("https://example.com:8443") == "https://example.com:8443"

        # Prohibited ports (SSH, SMTP, DBs, internal services)
        for bad_port in [21, 22, 25, 3306, 5432, 6379, 27017]:
            with pytest.raises(RestrictedPortError, match="not allowed"):
                validate_url(f"http://example.com:{bad_port}")

    def test_obviously_internal_hostnames(self):
        for bad_host in ["localhost", "app.local", "server.internal", "db.lan", "corp.corp", "intranet.home"]:
            assert is_hostname_obviously_internal(bad_host) is True
            with pytest.raises(SSRFError, match="internal hostname"):
                validate_url(f"http://{bad_host}")

        assert is_hostname_obviously_internal("example.com") is False
        assert is_hostname_obviously_internal("acme-corp.com") is False

    def test_canonical_origin_extraction(self):
        assert extract_canonical_origin("http://example.com:80/page") == "http://example.com"
        assert extract_canonical_origin("https://example.com:443/page") == "https://example.com"
        assert extract_canonical_origin("http://example.com:8080/page") == "http://example.com:8080"
        assert extract_canonical_origin("https://www.example.com/sub/dir") == "https://www.example.com"

    def test_origin_interchangeability(self):
        # Exact match
        assert are_origins_interchangeable("https://example.com", "https://example.com") is True
        # Apex <-> WWW
        assert are_origins_interchangeable("https://example.com", "https://www.example.com") is True
        assert are_origins_interchangeable("https://www.example.com", "https://example.com") is True
        # Scheme mismatch is NOT interchangeable
        assert are_origins_interchangeable("http://example.com", "https://example.com") is False
        # Port mismatch is NOT interchangeable
        assert are_origins_interchangeable("http://example.com:8080", "http://example.com:80") is False
        # Arbitrary subdomains are NOT interchangeable
        assert are_origins_interchangeable("https://example.com", "https://shop.example.com") is False
        # Unrelated domains are NOT interchangeable
        assert are_origins_interchangeable("https://example.com", "https://other.com") is False


# ============================================================================
# 2. SSRF & IANA SPECIAL-PURPOSE DENIAL MATRIX (RFC 6890 / 8190)
# ============================================================================

class TestSSRFDenialMatrix:

    @pytest.mark.parametrize("ip_str", [
        # IPv4 Loopback
        "127.0.0.1", "127.0.0.2", "127.1.2.3",
        # IPv4 RFC 1918 Private
        "10.0.0.1", "10.254.254.1", "172.16.0.1", "172.31.255.254", "192.168.0.1", "192.168.1.100",
        # IPv4 Cloud Metadata & Link-Local
        "169.254.169.254", "169.254.1.1",
        # IPv4 CGNAT (Shared Address Space)
        "100.64.0.1", "100.127.255.254",
        # IPv4 Test Networks & Benchmarking
        "192.0.2.1", "198.51.100.1", "203.0.113.1", "198.18.0.1",
        # IPv4 Reserved / Broadcast
        "0.0.0.0", "240.0.0.1", "255.255.255.255",
        # IPv6 Loopback & Unspecified
        "::1", "::",
        # IPv6 Unique Local (ULA)
        "fc00::1", "fd12:3456:789a::1",
        # IPv6 Link-Local
        "fe80::1",
        # IPv6 Documentation
        "2001:db8::1", "3fff::1",
        # IPv4-Mapped IPv6 addressing private/loopback
        "::ffff:127.0.0.1", "::ffff:169.254.169.254", "::ffff:10.0.0.1",
        # IPv4-Compatible IPv6
        "::127.0.0.1", "::10.0.0.1",
    ])
    def test_unsafe_ips_blocked(self, ip_str):
        ip = ipaddress.ip_address(ip_str)
        assert is_safe_destination_ip(ip) is False

        # As IP literal URL
        if ":" in ip_str:
            url = f"http://[{ip_str}]/"
        else:
            url = f"http://{ip_str}/"

        with pytest.raises(SSRFError):
            validate_url(url)

    @pytest.mark.parametrize("safe_ip_str", [
        "93.184.216.34",       # example.com IPv4
        "8.8.8.8",              # Google DNS
        "1.1.1.1",              # Cloudflare
        "142.250.190.46",       # Google public
        "2606:2800:220:1:248:1893:25c8:1946",  # example.com IPv6
    ])
    def test_safe_public_ips_allowed(self, safe_ip_str):
        ip = ipaddress.ip_address(safe_ip_str)
        assert is_safe_destination_ip(ip) is True


# ============================================================================
# 3. DNS RESOLVER TESTS & DNS REBINDING IMMUNITY
# ============================================================================

class TestDNSResolver:

    def test_resolve_ip_literal_safe(self):
        ips = resolve_and_validate_host("93.184.216.34", 80)
        assert ips == ["93.184.216.34"]

    def test_resolve_ip_literal_unsafe(self):
        with pytest.raises(SSRFError, match="unsafe destination IP"):
            resolve_and_validate_host("127.0.0.1", 80)

    @patch("socket.getaddrinfo")
    def test_resolve_hostname_safe(self, mock_getaddrinfo):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 80)),
            (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2606:2800:220:1:248:1893:25c8:1946", 80)),
        ]
        ips = resolve_and_validate_host("trusted-company.com", 80)
        assert "93.184.216.34" in ips
        assert "2606:2800:220:1:248:1893:25c8:1946" in ips

    @patch("socket.getaddrinfo")
    def test_mixed_safe_and_unsafe_ips_fails_closed(self, mock_getaddrinfo):
        # Attacker tries dual-homing or round-robin DNS to sneak past SSRF filters
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 80)),  # Safe public IP
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 80)),        # Private loopback!
        ]
        with pytest.raises(SSRFError, match="returned unsafe IP address"):
            resolve_and_validate_host("malicious-dual-homed.com", 80)

    @patch("socket.getaddrinfo")
    def test_cloud_metadata_resolution_blocked(self, mock_getaddrinfo):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("169.254.169.254", 80))
        ]
        with pytest.raises(SSRFError, match="returned unsafe IP address"):
            resolve_and_validate_host("metadata-trick.com", 80)

    @patch("socket.getaddrinfo")
    def test_dns_resolution_failure_raises(self, mock_getaddrinfo):
        mock_getaddrinfo.side_effect = socket.gaierror("Name or service not known")
        with pytest.raises(DNSResolutionError, match="DNS resolution failed"):
            resolve_and_validate_host("nonexistent-domain-xyz123.com", 80)

    @patch("socket.getaddrinfo")
    def test_dns_empty_resolution_raises(self, mock_getaddrinfo):
        mock_getaddrinfo.return_value = []
        with pytest.raises(DNSResolutionError, match="No IP addresses resolved"):
            resolve_and_validate_host("empty-domain.com", 80)

    @patch("socket.getaddrinfo")
    def test_validate_untrusted_url_pipeline(self, mock_getaddrinfo):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ]
        canon_url, ips = validate_untrusted_url("https://company.org:443/products")
        assert canon_url == "https://company.org:443/products"
        assert ips == ["93.184.216.34"]


# ============================================================================
# 4. PHYSICAL SOCKET PEER VERIFICATION TESTS
# ============================================================================

class TestSocketPeerVerification:

    def test_peer_verification_matches(self):
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.getpeername.return_value = ("93.184.216.34", 443)

        verified_ip, verified_port = _verify_socket_peer(mock_sock, "93.184.216.34")
        assert verified_ip == "93.184.216.34"
        assert verified_port == 443
        assert not mock_sock.close.called

    def test_peer_verification_mismatch_fails_closed(self):
        mock_sock = MagicMock(spec=socket.socket)
        # Socket actually connected to 127.0.0.1 (e.g. TOCTOU DNS rebinding)
        mock_sock.getpeername.return_value = ("127.0.0.1", 443)

        with pytest.raises(SSRFError, match="Physical peer mismatch"):
            _verify_socket_peer(mock_sock, "93.184.216.34")

        # Must close the compromised socket immediately
        mock_sock.close.assert_called_once()

    def test_peer_verification_uninitialized_socket(self):
        with pytest.raises(SSRFError, match="Socket is closed or uninitialized"):
            _verify_socket_peer(None, "93.184.216.34")

    def test_peer_verification_os_error(self):
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.getpeername.side_effect = OSError("Socket not connected")

        with pytest.raises(SSRFError, match="failed closed"):
            _verify_socket_peer(mock_sock, "93.184.216.34")

        mock_sock.close.assert_called_once()

    def test_instrumented_http_connection_missing_pin(self):
        conn = InstrumentedHTTPConnection("example.com", 80, pinned_ip=None)
        with pytest.raises(SSRFError, match="missing destination IP pin"):
            conn._new_conn()


# ============================================================================
# 5. SAFE SESSION & REDIRECT HANDLING TESTS
# ============================================================================

class TestSafeSession:

    def test_session_init_configuration(self):
        session = SafeSession(
            max_redirects=3,
            total_timeout=5.0,
            connect_timeout=2.0,
            read_timeout=3.0,
            max_body_bytes=1024 * 1024,
        )
        assert session.max_redirects == 3
        assert session.total_timeout == 5.0
        assert session.max_body_bytes == 1024 * 1024

    def test_strip_sensitive_headers_cross_origin(self):
        session = SafeSession()
        headers = {
            "Authorization": "Bearer secret-token",
            "Cookie": "session_id=abc",
            "User-Agent": "Agent2/1.0",
            "Accept": "text/html",
        }

        # Cross origin: example.com -> other.com
        sanitized = session._strip_sensitive_headers(
            headers,
            old_url="https://example.com/login",
            new_url="https://other.com/landing",
        )
        assert "authorization" not in {k.lower(): v for k, v in sanitized.items()}
        assert "cookie" not in {k.lower(): v for k, v in sanitized.items()}
        assert sanitized["User-Agent"] == "Agent2/1.0"
        assert sanitized["Accept"] == "text/html"

    def test_preserve_headers_same_origin(self):
        session = SafeSession()
        headers = {
            "Authorization": "Bearer secret-token",
            "Cookie": "session_id=abc",
            "User-Agent": "Agent2/1.0",
        }

        # Same origin redirect
        preserved = session._strip_sensitive_headers(
            headers,
            old_url="https://example.com/step1",
            new_url="https://example.com/step2",
        )
        assert preserved["Authorization"] == "Bearer secret-token"
        assert preserved["Cookie"] == "session_id=abc"

    def test_redirect_method_switch(self):
        session = SafeSession()
        # 301, 302, 303 switch POST to GET and drop payload
        method, body, json_payload = session._switch_redirect_method(301, "POST", data=b"form=data")
        assert method == "GET"
        assert body is None
        assert json_payload is None

        # 307 and 308 preserve POST method and body
        method, body, json_payload = session._switch_redirect_method(307, "POST", data=b"form=data")
        assert method == "POST"
        assert body == b"form=data"

    @patch("requests.Session.send")
    @patch("socket.getaddrinfo")
    def test_streaming_body_limit_enforced(self, mock_getaddrinfo, mock_send):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ]

        # Simulate response with stream exceeding 100 bytes limit
        mock_response = MagicMock(spec=requests.Response)
        mock_response.status_code = 200
        mock_response.headers = {"Content-Length": "1000"}
        mock_response.iter_content.return_value = [b"x" * 60, b"x" * 60]  # 120 bytes total
        mock_response.is_redirect = False
        mock_send.return_value = mock_response

        session = SafeSession(max_body_bytes=100)

        with pytest.raises(ResponseTooLargeError, match="exceeds limit"):
            session.request("GET", "https://example.com/large-file")

    @patch("requests.Session.send")
    @patch("socket.getaddrinfo")
    def test_too_many_redirects_enforced(self, mock_getaddrinfo, mock_send):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ]

        # Simulate infinite 302 redirect loop
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 302
        mock_resp.is_redirect = True
        mock_resp.headers = {"Location": "https://example.com/loop"}
        mock_resp.iter_content.return_value = []
        mock_send.return_value = mock_resp

        session = SafeSession(max_redirects=2)

        with pytest.raises(TooManyRedirectsError, match="Exceeded maximum allowed redirects"):
            session.request("GET", "https://example.com/loop")

    @patch("requests.Session.send")
    @patch("socket.getaddrinfo")
    def test_cumulative_timeout_slow_streaming_enforced(self, mock_getaddrinfo, mock_send):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ]

        def slow_generator(chunk_size=8192):
            import time
            yield b"first small chunk"
            # Simulate slow response exceeding short total deadline
            time.sleep(0.15)
            yield b"second small chunk"

        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.is_redirect = False
        mock_resp.headers = {}
        mock_resp.iter_content = slow_generator
        mock_send.return_value = mock_resp

        # Set strict total timeout of 100ms
        session = SafeSession(total_timeout=0.10)

        with pytest.raises(HTTPTimeoutError, match="Total request deadline"):
            session.request("GET", "https://example.com/slow-stream")

    @patch("requests.Session.send")
    @patch("socket.getaddrinfo")
    def test_slow_drip_read1_unbuffered_deadline_enforced(self, mock_getaddrinfo, mock_send):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ]

        class SlowDripRaw:
            def __init__(self):
                self._calls = 0
                self._connection = MagicMock()
                self._connection.sock = MagicMock()

            def read1(self, amt=8192, decode_content=True):
                import time
                self._calls += 1
                if self._calls == 1:
                    return b"small 1"
                # Slow server sending periodic small data
                time.sleep(0.12)
                return b"small 2"

        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.is_redirect = False
        mock_resp.headers = {"Content-Length": "10000"}
        mock_resp.raw = SlowDripRaw()
        mock_send.return_value = mock_resp

        # Strict 100ms total timeout
        session = SafeSession(total_timeout=0.10)

        with pytest.raises(HTTPTimeoutError, match="Total request deadline"):
            session.request("GET", "https://example.com/slow-drip")

    @patch("requests.Session.send")
    @patch("socket.getaddrinfo")
    def test_slow_stream_socket_timeout_clamp(self, mock_getaddrinfo, mock_send):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ]

        mock_sock = MagicMock()

        class TimeoutRaw:
            def __init__(self):
                self._connection = MagicMock()
                self._connection.sock = mock_sock

            def read1(self, amt=8192, decode_content=True):
                raise socket.timeout("timed out")

        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.is_redirect = False
        mock_resp.headers = {}
        mock_resp.raw = TimeoutRaw()
        mock_send.return_value = mock_resp

        session = SafeSession(total_timeout=5.0)

        with pytest.raises(HTTPTimeoutError, match="Read timed out"):
            session.request("GET", "https://example.com/socket-timeout")

    @patch("requests.Session.send")
    @patch("socket.getaddrinfo")
    def test_socket_retrieval_failure_fails_closed(self, mock_getaddrinfo, mock_send):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ]

        class NoSocketRaw:
            def __init__(self):
                self._connection = None
                self._fp = None

            def read1(self, amt=8192, decode_content=True):
                return b"some data"

        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.is_redirect = False
        mock_resp.headers = {}
        mock_resp.raw = NoSocketRaw()
        mock_send.return_value = mock_resp

        session = SafeSession(total_timeout=5.0)

        with pytest.raises(HTTPTimeoutError, match="Fail-closed: unable to acquire physical socket"):
            session.request("GET", "https://example.com/missing-socket")

    @patch("requests.Session.send")
    @patch("socket.getaddrinfo")
    def test_socket_timeout_adjustment_failure_fails_closed(self, mock_getaddrinfo, mock_send):
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))
        ]

        bad_sock = MagicMock()
        bad_sock.settimeout.side_effect = OSError("Bad file descriptor")

        class BadSocketRaw:
            def __init__(self):
                self._connection = MagicMock()
                self._connection.sock = bad_sock

            def read1(self, amt=8192, decode_content=True):
                return b"some data"

        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.is_redirect = False
        mock_resp.headers = {}
        mock_resp.raw = BadSocketRaw()
        mock_send.return_value = mock_resp

        session = SafeSession(total_timeout=5.0)

        with pytest.raises(HTTPTimeoutError, match="Fail-closed: socket timeout adjustment failed"):
            session.request("GET", "https://example.com/bad-socket")

    def test_real_local_http_slow_drip_integration(self):
        """
        Live loopback TCP integration test verifying deadline enforcement
        over real operating system sockets and SafeDNSAdapter.
        """
        import threading
        import time

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)

        def srv_worker():
            try:
                conn, _ = srv.accept()
                conn.recv(1024)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n")
                # Drips 10 bytes every 100ms for 1000ms total
                for _ in range(10):
                    time.sleep(0.10)
                    conn.sendall(b"0123456789")
                conn.close()
            except Exception:
                pass
            finally:
                srv.close()

        th = threading.Thread(target=srv_worker, daemon=True)
        th.start()

        allowed_ports = {80, 443, 8080, 8443, port}
        with patch("app.core.security.url_guardrails.is_safe_destination_ip", return_value=True), \
             patch("app.core.security.dns_resolver.is_safe_destination_ip", return_value=True), \
             patch("app.core.security.url_guardrails.ALLOWED_PORTS", allowed_ports):
            session = SafeSession(total_timeout=0.25)
            start_t = time.monotonic()
            with pytest.raises(HTTPTimeoutError):
                session.request("GET", f"http://127.0.0.1:{port}/slow-drip")
            elapsed = time.monotonic() - start_t
            # Confirms execution stopped around 250ms, well before the 1000ms drip finished
            assert elapsed < 0.50


# ============================================================================
# 6. DOMAIN CANONICALIZER & ORIGIN BOUNDARY TESTS
# ============================================================================

class TestDomainCanonicalizer:

    @patch.object(SafeSession, "request")
    def test_http_to_https_upgrade_accepted(self, mock_request):
        # 301 from http://example.com/ to https://example.com/
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.url = "https://example.com/"
        mock_resp.content = b"<html>Welcome</html>"
        mock_resp.redirect_chain = [
            "http://example.com/",
            "https://example.com/",
        ]
        mock_request.return_value = mock_resp

        canonicalizer = DomainCanonicalizer()
        result = canonicalizer.canonicalize("http://example.com")

        assert result.is_valid is True
        assert result.is_https is True
        assert result.canonical_origin == "https://example.com"
        assert result.final_url == "https://example.com/"
        assert result.registered_host == "example.com"

    @patch.object(SafeSession, "request")
    def test_apex_to_www_transition_accepted(self, mock_request):
        # 301 from https://example.com/ to https://www.example.com/
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.url = "https://www.example.com/"
        mock_resp.content = b"<html>Welcome</html>"
        mock_resp.redirect_chain = [
            "https://example.com/",
            "https://www.example.com/",
        ]
        mock_request.return_value = mock_resp

        canonicalizer = DomainCanonicalizer(allow_www_apex=True)
        result = canonicalizer.canonicalize("https://example.com")

        assert result.is_valid is True
        assert result.canonical_origin == "https://www.example.com"
        assert result.registered_host == "example.com"

    @patch.object(SafeSession, "request")
    def test_www_to_apex_transition_accepted(self, mock_request):
        # 301 from https://www.example.com/ to https://example.com/
        mock_resp = MagicMock(spec=requests.Response)
        mock_resp.status_code = 200
        mock_resp.url = "https://example.com/"
        mock_resp.content = b"<html>Welcome</html>"
        mock_resp.redirect_chain = [
            "https://www.example.com/",
            "https://example.com/",
        ]
        mock_request.return_value = mock_resp

        canonicalizer = DomainCanonicalizer(allow_www_apex=True)
        result = canonicalizer.canonicalize("https://www.example.com")

        assert result.is_valid is True
        assert result.canonical_origin == "https://example.com"
        assert result.registered_host == "example.com"

    def test_arbitrary_subdomain_redirect_rejected(self):
        canonicalizer = DomainCanonicalizer()
        # Origin hook test: example.com -> shop.example.com
        with pytest.raises(UnapprovedOriginError, match="redirect rejected"):
            canonicalizer._validate_origin_transition(
                current_url="https://example.com",
                next_url="https://shop.example.com",
            )

    def test_unrelated_domain_redirect_rejected(self):
        canonicalizer = DomainCanonicalizer()
        # Origin hook test: example.com -> attacker.com
        with pytest.raises(UnapprovedOriginError, match="Unrelated domain redirect rejected"):
            canonicalizer._validate_origin_transition(
                current_url="https://example.com",
                next_url="https://attacker.com",
            )

    def test_https_to_http_downgrade_rejected(self):
        canonicalizer = DomainCanonicalizer()
        # HTTPS -> HTTP downgrade transition
        with pytest.raises(BlockedRedirectError, match="Insecure downgrade"):
            canonicalizer._validate_origin_transition(
                current_url="https://example.com",
                next_url="http://example.com",
            )

    def test_preflight_rejection_of_internal_or_unsafe_url(self):
        canonicalizer = DomainCanonicalizer()
        result = canonicalizer.canonicalize("http://127.0.0.1:8080")
        assert result.is_valid is False
        assert "Blocked unsafe IP address literal" in (result.error_message or "")


# ============================================================================
# 7. AGENT 1 PARITY VERIFICATION TESTS
# ============================================================================

class TestAgent1Parity:
    """
    Verifies that Agent 2's ported security components accept and reject
    the exact same classes of URLs as Agent 1's guardrails.
    """

    def test_syntax_normalization_parity(self):
        # Both strip trailing dots, lowercase schemes/hosts
        u1 = "HTTP://Example.COM:80/about."
        assert normalize_url(u1) == "http://example.com:80/about."

        u2 = "HTTPS://acme.org:443/home"
        assert normalize_url(u2) == "https://acme.org:443/home"

        u3 = "https://example.com."
        assert normalize_url(u3) == "https://example.com"

    def test_rejected_url_parity(self):
        bad_urls = [
            "ftp://files.example.com",
            "javascript:void(0)",
            "https://user:pass@example.com",
            "http://example.com:22",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/admin",
            "http://localhost:8080",
            "http://[::1]/",
        ]
        for url in bad_urls:
            with pytest.raises((InvalidURLError, RestrictedPortError, SSRFError)):
                validate_url(url)


# ============================================================================
# 8. SAFEDNSADAPTER TLS TRUST & CA BUNDLE CONFIGURATION TESTS
# ============================================================================

class TestSafeDNSAdapterTLSConfiguration:
    """
    Milestone 4.4.4.7D: Verifies SafeDNSAdapter CA bundle resolution,
    urllib3 pool configuration kwargs, and TLS verification modes without network calls.
    """

    @pytest.fixture
    def mock_https_request(self):
        req = requests.PreparedRequest()
        req.method = "GET"
        req.url = "https://example.com/test"
        req.headers = {}
        req._pinned_ip = "93.184.215.14"
        req._expected_host = "example.com"
        return req

    def _setup_mock_pool(self, adapter):
        mock_pool = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.headers = {}
        mock_resp.read.return_value = b"OK"
        mock_pool.urlopen.return_value = mock_resp
        adapter.pinned_pool_manager.get_pinned_pool = MagicMock(return_value=mock_pool)
        return adapter.pinned_pool_manager.get_pinned_pool

    def test_verify_true_resolves_and_passes_certifi_where(self, mock_https_request):
        import certifi
        import ssl

        adapter = SafeDNSAdapter()
        mock_get_pool = self._setup_mock_pool(adapter)

        adapter.send(mock_https_request, verify=True)

        assert mock_get_pool.called
        pool_kwargs = mock_get_pool.call_args.kwargs["pool_kwargs"]
        assert pool_kwargs["ca_certs"] == certifi.where()
        assert pool_kwargs["cert_reqs"] == ssl.CERT_REQUIRED
        assert os.path.isfile(pool_kwargs["ca_certs"])

    def test_custom_ca_bundle_path_preserved(self, mock_https_request, tmp_path):
        import ssl

        custom_ca = tmp_path / "custom_ca.pem"
        custom_ca.write_text("-----BEGIN CERTIFICATE-----\nFAKE\n-----END CERTIFICATE-----")

        adapter = SafeDNSAdapter()
        mock_get_pool = self._setup_mock_pool(adapter)

        adapter.send(mock_https_request, verify=str(custom_ca))

        assert mock_get_pool.called
        pool_kwargs = mock_get_pool.call_args.kwargs["pool_kwargs"]
        assert pool_kwargs["ca_certs"] == str(custom_ca)
        assert pool_kwargs["cert_reqs"] == ssl.CERT_REQUIRED

    def test_verify_false_disables_verification_without_ca_certs(self, mock_https_request):
        import ssl

        adapter = SafeDNSAdapter()
        mock_get_pool = self._setup_mock_pool(adapter)

        adapter.send(mock_https_request, verify=False)

        assert mock_get_pool.called
        pool_kwargs = mock_get_pool.call_args.kwargs["pool_kwargs"]
        assert pool_kwargs["cert_reqs"] == ssl.CERT_NONE
        assert "ca_certs" not in pool_kwargs

    def test_missing_custom_ca_bundle_raises_file_not_found(self, mock_https_request):
        adapter = SafeDNSAdapter()
        self._setup_mock_pool(adapter)

        with pytest.raises(FileNotFoundError, match="Custom CA bundle not found"):
            adapter.send(mock_https_request, verify="/nonexistent/ca.pem")

    def test_missing_certifi_bundle_fails_closed(self, mock_https_request):
        adapter = SafeDNSAdapter()
        self._setup_mock_pool(adapter)

        with patch("certifi.where", return_value="/nonexistent/certifi.pem"):
            with pytest.raises(FileNotFoundError, match="Default certifi CA bundle not found"):
                adapter.send(mock_https_request, verify=True)

    def test_ssl_context_verify_preserved(self, mock_https_request):
        import ssl

        ctx = ssl.create_default_context()

        adapter = SafeDNSAdapter()
        mock_get_pool = self._setup_mock_pool(adapter)

        adapter.send(mock_https_request, verify=ctx)

        assert mock_get_pool.called
        pool_kwargs = mock_get_pool.call_args.kwargs["pool_kwargs"]
        assert pool_kwargs["ssl_context"] is ctx
        assert pool_kwargs["cert_reqs"] == ctx.verify_mode

    def test_http_scheme_omits_tls_pool_kwargs(self):
        req = requests.PreparedRequest()
        req.method = "GET"
        req.url = "http://example.com/test"
        req.headers = {}
        req._pinned_ip = "93.184.215.14"
        req._expected_host = "example.com"

        adapter = SafeDNSAdapter()
        mock_get_pool = self._setup_mock_pool(adapter)

        adapter.send(req, verify=True)

        assert mock_get_pool.called
        pool_kwargs = mock_get_pool.call_args.kwargs["pool_kwargs"]
        assert pool_kwargs == {}


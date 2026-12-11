"""
app/core/security/safe_adapter.py
Socket-level destination IP pinning and instrumented connection pools for Agent 2.
Guarantees that outbound TCP connections physically dial the pre-validated IP address,
preventing DNS rebinding (TOCTOU) attacks at the OS socket layer.
"""

import hashlib
import ipaddress
import logging
import os
import socket
import ssl
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import uuid

import certifi
import requests.adapters
import urllib3
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.poolmanager import PoolManager

from app.core.security.exceptions import SecurityError, SSRFError

logger = logging.getLogger(__name__)


def _verify_socket_peer(sock: socket.socket, expected_ip_str: str) -> Tuple[str, int]:
    """
    Directly queries the OS socket via getpeername() and performs a canonical
    IP object comparison against the pre-validated pinned destination.
    Fails closed immediately if the peer does not match or is malformed.
    """
    if not sock:
        raise SSRFError("Socket is closed or uninitialized.")

    try:
        peername = sock.getpeername()
        if not peername or not isinstance(peername, tuple) or len(peername) < 2:
            sock.close()
            raise SSRFError(f"Malformed socket peername returned by OS: {peername!r}")

        raw_peer_ip, raw_peer_port = peername[0], peername[1]
        peer_ip_obj = ipaddress.ip_address(raw_peer_ip)
        pinned_ip_obj = ipaddress.ip_address(expected_ip_str)
    except (OSError, ValueError, TypeError) as exc:
        sock.close()
        raise SSRFError(f"Socket peer verification failed closed: {exc}") from exc

    if peer_ip_obj != pinned_ip_obj:
        sock.close()
        raise SSRFError(
            f"Physical peer mismatch: socket connected to {peer_ip_obj}, "
            f"expected pinned destination {pinned_ip_obj}"
        )

    return str(peer_ip_obj), raw_peer_port


class InstrumentedHTTPConnection(HTTPConnection):
    """Subclasses urllib3 HTTPConnection to dial pre-validated pinned_ip directly."""

    def __init__(self, *args, pinned_ip: Optional[str] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.pinned_ip = pinned_ip
        self.observed_peer = None
        self.observed_local = None
        self.first_connected_at = None
        self.request_count = 0

    def _new_conn(self) -> socket.socket:
        if not self.pinned_ip:
            raise SSRFError("Egress forbidden: missing destination IP pin.")

        extra_args = {}
        if self.source_address:
            extra_args["source_address"] = self.source_address

        sock = socket.create_connection(
            (self.pinned_ip, self.port),
            self.timeout,
            **extra_args
        )
        for opt in self.socket_options:
            sock.setsockopt(*opt)

        peer_ip, peer_port = _verify_socket_peer(sock, self.pinned_ip)
        self.observed_peer = (peer_ip, peer_port)
        self.observed_local = sock.getsockname()
        if self.first_connected_at is None:
            self.first_connected_at = time.time()
        return sock


class InstrumentedHTTPSConnection(HTTPSConnection):
    """Subclasses urllib3 HTTPSConnection to dial pinned_ip directly while preserving standard TLS."""

    def __init__(self, *args, pinned_ip: Optional[str] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.pinned_ip = pinned_ip
        self.observed_peer = None
        self.observed_local = None
        self.first_connected_at = None
        self.request_count = 0
        self.observed_tls_version = None
        self.observed_tls_cipher = None

    def _new_conn(self) -> socket.socket:
        if not self.pinned_ip:
            raise SSRFError("Egress forbidden: missing destination IP pin.")

        extra_args = {}
        if self.source_address:
            extra_args["source_address"] = self.source_address

        # Dial pre-validated IP directly at the socket layer
        sock = socket.create_connection(
            (self.pinned_ip, self.port),
            self.timeout,
            **extra_args
        )
        for opt in self.socket_options:
            sock.setsockopt(*opt)

        peer_ip, peer_port = _verify_socket_peer(sock, self.pinned_ip)
        self.observed_peer = (peer_ip, peer_port)
        self.observed_local = sock.getsockname()
        if self.first_connected_at is None:
            self.first_connected_at = time.time()
        return sock

    def connect(self):
        super().connect()
        if self.sock:
            try:
                self.observed_tls_version = self.sock.version() if hasattr(self.sock, "version") else None
                c_info = self.sock.cipher() if hasattr(self.sock, "cipher") else None
                self.observed_tls_cipher = c_info[0] if c_info else None
            except Exception:
                self.observed_tls_version = None
                self.observed_tls_cipher = None


class PinnedHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = InstrumentedHTTPConnection

    def __init__(self, host, port=None, pinned_ip=None, **kwargs):
        self.pinned_ip = pinned_ip
        super().__init__(host, port, **kwargs)
        self.conn_kw["pinned_ip"] = pinned_ip

    def _make_request(self, conn, *args, **kwargs):
        # Pre-send verification: confirm socket peer before sending request payload
        if getattr(conn, "sock", None):
            _verify_socket_peer(conn.sock, self.pinned_ip)

        resp = super()._make_request(conn, *args, **kwargs)
        resp._captured_peer = getattr(conn, "observed_peer", None)
        resp._captured_local = getattr(conn, "observed_local", None)
        req_count = getattr(conn, "request_count", 0)
        resp._captured_reused = req_count > 0
        conn.request_count = req_count + 1
        resp._captured_tls_version = None
        resp._captured_tls_cipher = None
        return resp


class PinnedHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = InstrumentedHTTPSConnection

    def __init__(self, host, port=None, pinned_ip=None, **kwargs):
        self.pinned_ip = pinned_ip
        super().__init__(host, port, **kwargs)
        self.conn_kw["pinned_ip"] = pinned_ip

    def _make_request(self, conn, *args, **kwargs):
        # Pre-send verification: confirm socket peer before sending request payload
        if getattr(conn, "sock", None):
            _verify_socket_peer(conn.sock, self.pinned_ip)

        resp = super()._make_request(conn, *args, **kwargs)
        resp._captured_peer = getattr(conn, "observed_peer", None)
        resp._captured_local = getattr(conn, "observed_local", None)
        req_count = getattr(conn, "request_count", 0)
        resp._captured_reused = req_count > 0
        conn.request_count = req_count + 1

        resp._captured_tls_version = getattr(conn, "observed_tls_version", None)
        resp._captured_tls_cipher = getattr(conn, "observed_tls_cipher", None)
        return resp


class PinnedPoolManager(PoolManager):
    """
    PoolManager isolating connection pools by 5-tuple:
    (scheme, host.lower(), port, pinned_ip, tls_identity).
    """

    def __init__(self, maxsize=20, **connection_pool_kw):
        super().__init__(**connection_pool_kw)
        self.maxsize = maxsize
        self.pinned_pools: Dict[Tuple, urllib3.connectionpool.ConnectionPool] = {}
        self.pool_lru_keys: List[Tuple] = []

    def get_pinned_pool(
        self,
        scheme: str,
        host: str,
        port: int,
        pinned_ip: str,
        tls_identity: Tuple,
        pool_kwargs: dict,
    ):
        scheme = scheme.lower()
        host = host.lower()
        port = port or (443 if scheme == "https" else 80)
        pool_key = (scheme, host, port, pinned_ip, tls_identity)

        if pool_key in self.pinned_pools:
            self.pool_lru_keys.remove(pool_key)
            self.pool_lru_keys.append(pool_key)
            return self.pinned_pools[pool_key]

        # Enforce LRU eviction if at pool capacity
        if len(self.pinned_pools) >= self.maxsize:
            oldest_key = self.pool_lru_keys.pop(0)
            evicted_pool = self.pinned_pools.pop(oldest_key, None)
            if evicted_pool:
                try:
                    evicted_pool.close()
                except Exception:
                    pass

        kw = dict(self.connection_pool_kw)
        kw.update(pool_kwargs)
        kw["pinned_ip"] = pinned_ip

        if scheme == "https":
            pool = PinnedHTTPSConnectionPool(host, port, **kw)
        else:
            pool = PinnedHTTPConnectionPool(host, port, **kw)

        self.pinned_pools[pool_key] = pool
        self.pool_lru_keys.append(pool_key)
        return pool


class SafeDNSAdapter(requests.adapters.HTTPAdapter):
    """
    Requests HTTPAdapter enforcing destination IP pinning and capturing verified socket evidence.
    Prevents DNS rebinding by requiring a pre-validated _pinned_ip on every request.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pinned_pool_manager = PinnedPoolManager()

    def _compute_tls_identity(self, verify, cert) -> Tuple:
        """Computes a stable fingerprint of the TLS trust configuration."""
        if verify is True:
            trust_type = "SYSTEM_DEFAULT"
            ca_fingerprint = "SYSTEM_DEFAULT"
        elif verify is False:
            trust_type = "INSECURE_DISABLED"
            ca_fingerprint = "DISABLED"
        elif isinstance(verify, str):
            trust_type = "CUSTOM_CA_FILE"
            if os.path.isfile(verify):
                stat = os.stat(verify)
                try:
                    with open(verify, "rb") as f:
                        file_hash = hashlib.sha256(f.read()).hexdigest()
                    ca_fingerprint = f"{verify}:{stat.st_mtime}:{file_hash}"
                except Exception:
                    ca_fingerprint = f"{verify}:{stat.st_mtime}:{stat.st_size}"
            else:
                ca_fingerprint = f"MISSING:{verify}"
        else:
            trust_type = "CUSTOM_CONTEXT"
            ca_fingerprint = str(id(verify))

        if cert:
            cert_file = cert if isinstance(cert, str) else (cert[0] if cert else None)
            if cert_file and os.path.isfile(cert_file):
                try:
                    with open(cert_file, "rb") as f:
                        cert_hash = hashlib.sha256(f.read()).hexdigest()
                    client_fingerprint = f"CERT:{cert_file}:{cert_hash}"
                except Exception:
                    client_fingerprint = f"CERT:{cert_file}"
            else:
                client_fingerprint = f"CERT_SPECIFIED:{cert_file}"
        else:
            client_fingerprint = "NO_CLIENT_CERT"

        return (trust_type, ca_fingerprint, client_fingerprint)

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        pinned_ip = getattr(request, "_pinned_ip", None)
        expected_host = getattr(request, "_expected_host", None)
        request_id = getattr(request, "_request_id", uuid.uuid4().hex)

        if not pinned_ip:
            raise SSRFError("Egress forbidden: PreparedRequest lacks a validated destination IP pin.")

        parsed = urlparse(request.url)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https"}:
            raise SecurityError(f"Unsupported scheme: {scheme}. Only HTTP and HTTPS egress permitted.")
        host = parsed.hostname or expected_host
        port = parsed.port or (443 if scheme == "https" else 80)

        # Prohibit unapproved client proxies
        if proxies:
            proxy_url = proxies.get(scheme) or proxies.get("all")
            if proxy_url:
                raise SSRFError("Explicit client proxies forbidden: direct egress pinning required.")

        tls_identity = self._compute_tls_identity(verify, cert)

        pool_kwargs = {}
        if scheme == "https":
            if isinstance(verify, str):
                if not os.path.isfile(verify):
                    raise FileNotFoundError(f"Custom CA bundle not found: '{verify}'")
                pool_kwargs["ca_certs"] = verify
                pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED
            elif verify is True:
                ca_bundle = certifi.where()
                if not ca_bundle or not os.path.isfile(ca_bundle):
                    raise FileNotFoundError(f"Default certifi CA bundle not found at: '{ca_bundle}'")
                pool_kwargs["ca_certs"] = ca_bundle
                pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED
            elif verify is False:
                pool_kwargs["cert_reqs"] = ssl.CERT_NONE
            elif hasattr(verify, "verify_mode"):
                pool_kwargs["ssl_context"] = verify
                pool_kwargs["cert_reqs"] = verify.verify_mode

            if cert:
                if isinstance(cert, (tuple, list)):
                    pool_kwargs["cert_file"] = cert[0]
                    pool_kwargs["key_file"] = cert[1] if len(cert) > 1 else None
                elif isinstance(cert, str):
                    pool_kwargs["cert_file"] = cert

        pool = self.pinned_pool_manager.get_pinned_pool(
            scheme=scheme,
            host=host,
            port=port,
            pinned_ip=pinned_ip,
            tls_identity=tls_identity,
            pool_kwargs=pool_kwargs,
        )

        url = parsed.path
        if parsed.query:
            url += f"?{parsed.query}"
        if not url:
            url = "/"

        if isinstance(timeout, tuple):
            timeout_obj = urllib3.util.Timeout(connect=timeout[0], read=timeout[1])
        elif isinstance(timeout, urllib3.util.Timeout):
            timeout_obj = timeout
        elif isinstance(timeout, (int, float)):
            timeout_obj = urllib3.util.Timeout(connect=timeout, read=timeout)
        else:
            timeout_obj = urllib3.util.Timeout(connect=3.0, read=7.0)

        try:
            resp = pool.urlopen(
                method=request.method,
                url=url,
                body=request.body,
                headers=request.headers,
                redirect=False,
                assert_same_host=False,
                preload_content=False,
                decode_content=False,
                retries=False,
                timeout=timeout_obj,
            )
        except Exception:
            raise

        response = self.build_response(request, resp)
        response._captured_peer = getattr(resp, "_captured_peer", None)
        response._captured_local = getattr(resp, "_captured_local", None)
        response._captured_reused = getattr(resp, "_captured_reused", False)
        response._captured_tls_version = getattr(resp, "_captured_tls_version", None)
        response._captured_tls_cipher = getattr(resp, "_captured_tls_cipher", None)
        response._request_id = request_id
        return response

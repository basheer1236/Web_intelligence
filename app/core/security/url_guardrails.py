"""
app/core/security/url_guardrails.py
URL parsing, normalization, scheme validation, and IP safety checks for Agent 2.
Implements the IANA special-purpose network denial matrix (RFC 6890 / 8190)
with exact parity to Agent 1's battle-tested security core.
"""

import ipaddress
import re
from typing import Optional, Set, Tuple
from urllib.parse import urlsplit, urlunsplit

import idna

from app.core.security.exceptions import (
    InvalidURLError,
    RestrictedPortError,
    SSRFError,
)

# Standard outbound web ports permitted for company website discovery
ALLOWED_PORTS: Set[int] = {80, 443, 8080, 8443}

# Obvious internal/private host suffixes
INTERNAL_HOST_SUFFIXES: Tuple[str, ...] = (
    "localhost",
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".corp",
    ".intranet",
    ".home",
    ".arpa",
)

# Authoritative IANA Special-Purpose Denial Matrix (RFC 6890 / 8190)
IANA_SPECIAL_PURPOSE_NETWORKS: Tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    # IPv4 Special-Purpose Registries
    ipaddress.ip_network("0.0.0.0/8"),          # RFC 1122 (This host on this network)
    ipaddress.ip_network("10.0.0.0/8"),         # RFC 1918 (Private-Use)
    ipaddress.ip_network("100.64.0.0/10"),      # RFC 6598 (Shared Address Space / CGNAT)
    ipaddress.ip_network("127.0.0.0/8"),        # RFC 1122 (Loopback)
    ipaddress.ip_network("169.254.0.0/16"),     # RFC 3927 (Link-Local & Cloud Metadata 169.254.169.254)
    ipaddress.ip_network("172.16.0.0/12"),      # RFC 1918 (Private-Use)
    ipaddress.ip_network("192.0.0.0/24"),       # RFC 6890 (IETF Protocol Assignments)
    ipaddress.ip_network("192.0.2.0/24"),       # RFC 5737 (TEST-NET-1)
    ipaddress.ip_network("192.31.196.0/24"),    # RFC 7535 (AS112-v4)
    ipaddress.ip_network("192.52.193.0/24"),    # RFC 7450 (AMT Anycast)
    ipaddress.ip_network("192.88.99.0/24"),     # RFC 7526 (Deprecated 6to4 Relay)
    ipaddress.ip_network("192.168.0.0/16"),     # RFC 1918 (Private-Use)
    ipaddress.ip_network("192.175.48.0/24"),    # RFC 7534 (Direct Delegation AS112)
    ipaddress.ip_network("198.18.0.0/15"),      # RFC 2544 (Benchmarking)
    ipaddress.ip_network("198.51.100.0/24"),    # RFC 5737 (TEST-NET-2)
    ipaddress.ip_network("203.0.113.0/24"),     # RFC 5737 (TEST-NET-3)
    ipaddress.ip_network("240.0.0.0/4"),        # RFC 1112 (Reserved for Future Use)
    ipaddress.ip_network("255.255.255.255/32"), # RFC 8190 / RFC 919 (Limited Broadcast)

    # IPv6 Special-Purpose Registries
    ipaddress.ip_network("::1/128"),            # RFC 4291 (Loopback)
    ipaddress.ip_network("::/128"),             # RFC 4291 (Unspecified)
    ipaddress.ip_network("64:ff9b::/96"),       # RFC 6052 (IPv4-IPv6 Translation)
    ipaddress.ip_network("64:ff9b:1::/48"),     # RFC 8215 (Local-Use Translation)
    ipaddress.ip_network("100::/64"),           # RFC 6666 (Discard-Only Address Block)
    ipaddress.ip_network("100:0:0:1::/64"),     # RFC 9780 (Dummy IPv6 Prefix)
    ipaddress.ip_network("2001::/23"),          # RFC 2928 (IETF Protocol Assignments)
    ipaddress.ip_network("2001:db8::/32"),      # RFC 3849 (Documentation)
    ipaddress.ip_network("2002::/16"),          # RFC 3056 (6to4 Tunnel Reflection)
    ipaddress.ip_network("2620:4f:8000::/48"),  # RFC 7534 (Direct Delegation AS112)
    ipaddress.ip_network("3fff::/20"),          # RFC 9637 (Documentation)
    ipaddress.ip_network("5f00::/16"),          # RFC 9602 (Segment Routing SIDs)
    ipaddress.ip_network("fc00::/7"),           # RFC 4193 (Unique Local Unicast / ULA)
    ipaddress.ip_network("fe80::/10"),          # RFC 4291 (Link-Local Unicast)
    ipaddress.ip_network("ff00::/8"),           # RFC 4291 (Multicast)
)


def is_safe_destination_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """
    Checks whether an IP address is a safe, publicly routable unicast destination.
    Accepts an address if and only if it is globally routable and outside all
    prohibited IANA special-purpose and private networks.
    Fails closed on all non-global, loopback, or cloud-metadata destinations.
    """
    # Normalize IPv4-mapped IPv6 (e.g. ::ffff:127.0.0.1 -> 127.0.0.1)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if not ip.is_global:
        return False

    if (
        ip.is_multicast
        or ip.is_unspecified
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or ip.is_reserved
    ):
        return False

    if isinstance(ip, ipaddress.IPv4Address):
        if ip == ipaddress.IPv4Address("255.255.255.255") or ip == ipaddress.IPv4Address("0.0.0.0"):
            return False

    for denied_net in IANA_SPECIAL_PURPOSE_NETWORKS:
        if ip in denied_net:
            return False

    return True


def is_hostname_obviously_internal(hostname: str) -> bool:
    """Checks if a hostname matches obvious internal or private domain suffixes."""
    cleaned = hostname.lower().strip(".")
    if cleaned == "localhost":
        return True
    return any(cleaned.endswith(suffix) for suffix in INTERNAL_HOST_SUFFIXES)


def normalize_url(url: str) -> str:
    """
    Deterministic URL normalization pipeline:
    - Strips whitespace and rejects control characters (ord < 32 or ord == 127).
    - Enforces strict http/https scheme.
    - Rejects embedded userinfo credentials (@, username, password).
    - Converts Unicode domain names to ASCII Punycode via IDNA UTS #46.
    - Strips trailing FQDN dots from the authority hostname.
    - Rejects IPv6 zone identifiers (%).
    - Validates port is in the valid integer range 1-65535.
    """
    if not url or not isinstance(url, str):
        raise InvalidURLError("URL must be a non-empty string.")

    if any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise InvalidURLError("URL contains invalid control characters or null bytes.")

    stripped = url.strip()
    try:
        split_result = urlsplit(stripped)
    except Exception as exc:
        raise InvalidURLError(f"Malformed URL syntax: {exc}") from exc

    scheme = split_result.scheme.lower()
    if scheme not in {"http", "https"}:
        raise InvalidURLError(f"Unsupported scheme '{scheme}'. Only HTTP and HTTPS are permitted.")

    netloc = split_result.netloc
    if not netloc:
        raise InvalidURLError("Invalid URL: missing authority/host.")

    if "@" in netloc or split_result.username or split_result.password:
        raise InvalidURLError("Embedded credentials in URL authority are strictly prohibited.")

    try:
        hostname = split_result.hostname
        port = split_result.port
    except ValueError as exc:
        raise InvalidURLError(f"Invalid URL authority or port: {exc}") from exc

    if not hostname:
        raise InvalidURLError("Invalid URL: missing hostname.")

    if hostname.endswith("."):
        hostname = hostname[:-1]

    if not hostname:
        raise InvalidURLError("Invalid URL: empty hostname after trailing-dot removal.")

    if "%" in hostname:
        raise SSRFError(f"IPv6 zone identifiers are not permitted in target URLs: {hostname}")

    try:
        ip = ipaddress.ip_address(hostname)
        host_for_netloc = f"[{ip}]" if ip.version == 6 else str(ip)
    except ValueError:
        try:
            normalized_host = idna.encode(hostname, uts46=True).decode("ascii").lower()
            host_for_netloc = normalized_host
        except (idna.IDNAError, UnicodeError) as exc:
            raise InvalidURLError(f"Invalid hostname IDNA encoding for '{hostname}': {exc}") from exc

    if port is not None:
        if not (1 <= port <= 65535):
            raise InvalidURLError(f"Port {port} is out of valid range (1-65535).")
        final_netloc = f"{host_for_netloc}:{port}"
    else:
        final_netloc = host_for_netloc

    return urlunsplit((
        scheme,
        final_netloc,
        split_result.path,
        split_result.query,
        split_result.fragment,
    ))


def validate_url(url: str, allowed_ports: Optional[Set[int]] = None) -> str:
    """
    Validates URL scheme, port, IP literals, and obvious internal hostnames.
    Returns the normalized canonical URL string or raises SecurityError subclass.
    """
    ports = allowed_ports if allowed_ports is not None else ALLOWED_PORTS

    canonical_url = normalize_url(url)
    parsed = urlsplit(canonical_url)
    hostname = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    if port not in ports:
        raise RestrictedPortError(
            f"Port {port} is not allowed. Allowed ports: {sorted(ports)}"
        )

    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None

    if ip is not None:
        if not is_safe_destination_ip(ip):
            raise SSRFError(f"Blocked unsafe IP address literal: {hostname}")
        return canonical_url

    if is_hostname_obviously_internal(hostname):
        raise SSRFError(f"Blocked internal hostname: {hostname}")

    return canonical_url


def extract_canonical_origin(url: str) -> str:
    """
    Extracts the canonical origin (scheme://hostname[:port]) from a validated URL.
    Omits port 80 for HTTP and port 443 for HTTPS.
    """
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    port = parsed.port

    if port:
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            return f"{scheme}://{hostname}"
        return f"{scheme}://{hostname}:{port}"
    return f"{scheme}://{hostname}"


def are_origins_interchangeable(origin_a: str, origin_b: str, allow_www_apex: bool = True) -> bool:
    """
    Determines whether two origins are interchangeable:
    1. Exact origin match (same scheme, host, and port).
    2. Controlled www <-> apex interchange (if allow_www_apex=True and same scheme/port).
    """
    if origin_a.lower() == origin_b.lower():
        return True

    if not allow_www_apex:
        return False

    parsed_a = urlsplit(origin_a)
    parsed_b = urlsplit(origin_b)

    if parsed_a.scheme.lower() != parsed_b.scheme.lower():
        return False

    port_a = parsed_a.port or (443 if parsed_a.scheme == "https" else 80)
    port_b = parsed_b.port or (443 if parsed_b.scheme == "https" else 80)
    if port_a != port_b:
        return False

    host_a = (parsed_a.hostname or "").lower()
    host_b = (parsed_b.hostname or "").lower()

    if host_a.startswith("www.") and host_a[4:] == host_b:
        return True
    if host_b.startswith("www.") and host_b[4:] == host_a:
        return True

    return False

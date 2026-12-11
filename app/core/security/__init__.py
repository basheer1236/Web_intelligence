"""
app/core/security/__init__.py
Security Core and Domain Canonicalization public exports for Agent 2.
Provides complete SSRF protection, DNS safety verification, socket-level IP pinning,
and strict origin boundary enforcement.
"""

from app.core.security.exceptions import (
    BlockedRedirectError,
    DNSResolutionError,
    HTTPTimeoutError,
    InvalidURLError,
    ResponseTooLargeError,
    RestrictedPortError,
    SecurityError,
    SSRFError,
    TooManyRedirectsError,
    UnapprovedOriginError,
)
from app.core.security.url_guardrails import (
    ALLOWED_PORTS,
    IANA_SPECIAL_PURPOSE_NETWORKS,
    INTERNAL_HOST_SUFFIXES,
    are_origins_interchangeable,
    extract_canonical_origin,
    is_safe_destination_ip,
    normalize_url,
    validate_url,
)
from app.core.security.dns_resolver import (
    clear_dns_cache,
    resolve_and_validate_host,
    validate_untrusted_url,
)
from app.core.security.safe_adapter import (
    SafeDNSAdapter,
    _verify_socket_peer,
)
from app.core.security.safe_session import SafeSession
from app.core.security.domain_canonicalizer import (
    CanonicalDomainResult,
    DomainCanonicalizer,
)

__all__ = [
    # Exceptions
    "SecurityError",
    "InvalidURLError",
    "SSRFError",
    "DNSResolutionError",
    "BlockedRedirectError",
    "TooManyRedirectsError",
    "RestrictedPortError",
    "ResponseTooLargeError",
    "HTTPTimeoutError",
    "UnapprovedOriginError",
    # Guardrails
    "ALLOWED_PORTS",
    "INTERNAL_HOST_SUFFIXES",
    "IANA_SPECIAL_PURPOSE_NETWORKS",
    "is_safe_destination_ip",
    "normalize_url",
    "validate_url",
    "extract_canonical_origin",
    "are_origins_interchangeable",
    # DNS
    "resolve_and_validate_host",
    "validate_untrusted_url",
    "clear_dns_cache",
    # Adapter & Session
    "SafeDNSAdapter",
    "_verify_socket_peer",
    "SafeSession",
    # Domain Canonicalization
    "DomainCanonicalizer",
    "CanonicalDomainResult",
]

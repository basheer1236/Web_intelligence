"""
app/core/security/exceptions.py
Structured security and network guardrail exceptions for Agent 2.
Inherits from WebsiteIntelError to maintain hierarchy integrity.
"""

from app.core.exceptions import WebsiteIntelError


class SecurityError(WebsiteIntelError):
    """Base class for URL, DNS, and network security failures."""
    pass


class InvalidURLError(SecurityError):
    """Raised when URL syntax, scheme, or formatting is invalid."""
    pass


class SSRFError(SecurityError):
    """Raised when destination IP or host resolves to a private, loopback, or unsafe range."""
    pass


class DNSResolutionError(SecurityError):
    """Raised when DNS resolution fails or returns no valid addresses."""
    pass


class BlockedRedirectError(SecurityError):
    """Raised when a redirect target violates security or origin boundary policies."""
    pass


class TooManyRedirectsError(SecurityError):
    """Raised when redirect depth exceeds the configured limit."""
    pass


class RestrictedPortError(SecurityError):
    """Raised when target port is not in the allowed outbound port list."""
    pass


class ResponseTooLargeError(SecurityError):
    """Raised when HTTP response body exceeds the bounded memory threshold."""
    pass


class HTTPTimeoutError(SecurityError):
    """Raised when an HTTP request exceeds the total, connection, or read deadline."""
    pass


class UnapprovedOriginError(BlockedRedirectError):
    """Raised when a redirect attempts to leave the permitted origin/apex-www boundary."""
    pass

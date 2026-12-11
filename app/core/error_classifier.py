"""
app/core/error_classifier.py
Deterministic error classification for Agent 2 operational reliability and retry handling.
Strictly distinguishes retryable transient failures from permanent unrecoverable errors.
"""

from enum import Enum
import re
import socket
from typing import Any, Dict, Optional, Set, Type

from app.core.exceptions import (
    DatabaseConnectionError,
    DatabaseQueryError,
    ExhibitorNotFoundError,
    FencingError,
    InvalidTargetError,
    JobMismatchError,
    MigrationError,
    MissingWebsiteError,
    OwnershipViolationError,
    PayloadValidationError,
    PermissionViolationError,
    PersistenceIntegrityError,
    SecurityViolationError,
    SequenceCollisionError,
    WebsiteIntelError,
)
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


class ErrorClassification(str, Enum):
    """Deterministic categorization of application and network errors."""
    RETRYABLE = "RETRYABLE"
    PERMANENT = "PERMANENT"


# Explicitly permanent exception types: retrying will NEVER succeed and poses security/data risks
PERMANENT_EXCEPTION_TYPES: Set[Type[BaseException]] = {
    # Identity and target validity
    ExhibitorNotFoundError,
    MissingWebsiteError,
    InvalidTargetError,
    # Security guardrails & SSRF (must NEVER be retried)
    SSRFError,
    InvalidURLError,
    RestrictedPortError,
    BlockedRedirectError,
    UnapprovedOriginError,
    SecurityViolationError,
    TooManyRedirectsError,
    ResponseTooLargeError,
    # Architectural and data integrity contracts
    PermissionViolationError,
    OwnershipViolationError,
    JobMismatchError,
    PayloadValidationError,
    PersistenceIntegrityError,
    MigrationError,
    # Argument & type errors
    ValueError,
    TypeError,
    KeyError,
}

# Explicitly retryable transient exception types
RETRYABLE_EXCEPTION_TYPES: Set[Type[BaseException]] = {
    # Network & DNS transients
    HTTPTimeoutError,
    DNSResolutionError,
    socket.timeout,
    ConnectionResetError,
    ConnectionRefusedError,
    ConnectionAbortedError,
    BrokenPipeError,
    # Database transients
    DatabaseConnectionError,
    # Concurrency lease race condition
    FencingError,
    SequenceCollisionError,
}

# Standardized technical error codes (Stage 3)
CAPTCHA_PATTERNS = (
    re.compile(r"challenges\.cloudflare\.com/turnstile", re.IGNORECASE),
    re.compile(r"cf-chl-opt|cf_chl_prog|__cf_chl_tk", re.IGNORECASE),
    re.compile(r"g-recaptcha|google\.com/recaptcha/api", re.IGNORECASE),
    re.compile(r"h-captcha|hcaptcha\.com/1/api\.js", re.IGNORECASE),
    re.compile(r"verify\s+you\s+are\s+human", re.IGNORECASE),
)
WAF_ANTI_BOT_PATTERNS = (
    re.compile(r"Attention Required!\s*\|\s*Cloudflare", re.IGNORECASE),
    re.compile(r"cf-error-details|_Incapsula_Resource|Request unsuccessful\.\s*Incapsula", re.IGNORECASE),
    re.compile(r"Access\s+Denied.*Reference\s+#", re.IGNORECASE),
)


def detect_access_challenge(http_status: int, html_text: str, final_url: str = "") -> Optional[Dict[str, Any]]:
    """
    Deterministically detects CAPTCHA, anti-bot WAF challenges, and HTTP 401/403/429
    access restrictions without bypassing any security control.
    """
    body = html_text or ""
    for pat in CAPTCHA_PATTERNS:
        m = pat.search(body)
        if m:
            return {
                "code": "CAPTCHA_DETECTED",
                "url": final_url,
                "http_status": http_status,
                "description": f"CAPTCHA challenge marker detected ({m.group(0)[:60]})",
                "manual_review_recommended": True,
            }
    if http_status in (403, 429, 503):
        for pat in WAF_ANTI_BOT_PATTERNS:
            m = pat.search(body)
            if m:
                return {
                    "code": "ANTI_BOT_DETECTED",
                    "url": final_url,
                    "http_status": http_status,
                    "description": f"WAF/anti-bot block detected ({m.group(0)[:60]})",
                    "manual_review_recommended": True,
                }
    if http_status == 401:
        return {
            "code": "HTTP_401",
            "url": final_url,
            "http_status": 401,
            "description": "HTTP 401 Unauthorized — authentication required",
            "manual_review_recommended": True,
        }
    if http_status == 403:
        return {
            "code": "HTTP_403",
            "url": final_url,
            "http_status": 403,
            "description": "HTTP 403 Forbidden — access restricted",
            "manual_review_recommended": True,
        }
    if http_status == 429:
        return {
            "code": "HTTP_429",
            "url": final_url,
            "http_status": 429,
            "description": "HTTP 429 Too Many Requests — rate limited",
            "manual_review_recommended": True,
        }
    return None


def classify_technical_error_code(exc: BaseException) -> str:
    """Maps an exception to a standardized Agent 2 technical error code."""
    if isinstance(exc, HTTPTimeoutError) or isinstance(exc, socket.timeout):
        return "TIMEOUT"
    if isinstance(exc, DNSResolutionError):
        return "DNS_ERROR"
    if isinstance(exc, (TooManyRedirectsError, BlockedRedirectError)):
        return "REDIRECT_FAILURE"
    if isinstance(exc, InvalidURLError):
        return "INVALID_URL"
    msg = str(exc).lower()
    if "ssl" in msg or "tls" in msg or "cert" in msg:
        return "SSL_ERROR"
    if "timed out" in msg or "timeout" in msg:
        return "TIMEOUT"
    if "dns" in msg or "getaddrinfo" in msg or "name or service not known" in msg:
        return "DNS_ERROR"
    return "UNKNOWN_FAILURE"
RETRYABLE_HTTP_STATUSES: Set[int] = {
    429,  # Too Many Requests / Rate-limited
    500,  # Internal Server Error (often temporary)
    502,  # Bad Gateway
    503,  # Service Unavailable
    504,  # Gateway Timeout
}

PERMANENT_HTTP_STATUSES: Set[int] = {
    400,  # Bad Request
    401,  # Unauthorized
    403,  # Forbidden
    404,  # Not Found
    405,  # Method Not Allowed
    406,  # Not Acceptable (deterministic header/content mismatch)
    410,  # Gone
    414,  # URI Too Long
    451,  # Unavailable For Legal Reasons
}


def classify_http_status(status_code: int) -> ErrorClassification:
    """Classifies an HTTP response status code into RETRYABLE or PERMANENT."""
    if status_code in RETRYABLE_HTTP_STATUSES:
        return ErrorClassification.RETRYABLE
    if status_code in PERMANENT_HTTP_STATUSES:
        return ErrorClassification.PERMANENT
    if 500 <= status_code < 600:
        return ErrorClassification.RETRYABLE
    if 400 <= status_code < 500:
        return ErrorClassification.PERMANENT
    return ErrorClassification.PERMANENT


def classify_error(exc: Optional[BaseException] = None, error_code: Optional[str] = None) -> ErrorClassification:
    """
    Deterministically evaluates an exception instance or error code string.
    Returns ErrorClassification.RETRYABLE or ErrorClassification.PERMANENT.
    """
    if exc is not None:
        # 1. Check exact types and subclasses against permanent list
        for perm_type in PERMANENT_EXCEPTION_TYPES:
            if isinstance(exc, perm_type):
                return ErrorClassification.PERMANENT

        # 2. Check exact types and subclasses against retryable list
        for retry_type in RETRYABLE_EXCEPTION_TYPES:
            if isinstance(exc, retry_type):
                return ErrorClassification.RETRYABLE

        # 3. Check for psycopg transient errors by name or module
        type_name = type(exc).__name__
        if type_name in ("OperationalError", "DeadlockDetected", "SerializationFailure", "PoolTimeout"):
            return ErrorClassification.RETRYABLE

        # 4. Check error message keywords for transient network faults
        msg = str(exc).lower()
        if any(term in msg for term in ("timeout", "timed out", "connection reset", "connection refused", "broken pipe", "pooltimeout")):
            return ErrorClassification.RETRYABLE

    if error_code:
        code_upper = error_code.strip().upper()
        if code_upper in (
            "HTTPTIMEOUTERROR",
            "DNSRESOLUTIONERROR",
            "DATABASECONNECTIONERROR",
            "CONNECTIONRESETERROR",
            "POOLTIMEOUT",
            "HTTP_429",
            "HTTP_500",
            "HTTP_502",
            "HTTP_503",
            "HTTP_504",
            "TIMEOUT",
            "LEASE_TIMEOUT",
            "PIPELINE_FAILED",
        ):
            return ErrorClassification.RETRYABLE

        if code_upper in (
            "INVALID_OR_BLOCKED_DOMAIN",
            "EXHIBITORNOTFOUNDERROR",
            "MISSINGWEBSITEERROR",
            "INVALIDTARGETERROR",
            "SSRFERROR",
            "INVALIDURLERROR",
            "PERMISSIONVIOLATIONERROR",
            "SECURITYVIOLATIONERROR",
            "HTTP_400",
            "HTTP_401",
            "HTTP_403",
            "HTTP_404",
            "HTTP_406",
            "HTTP_410",
        ):
            return ErrorClassification.PERMANENT

    # Conservative default for unclassified errors: fail-closed / permanent to prevent endless loops
    return ErrorClassification.PERMANENT


def is_retryable(exc: Optional[BaseException] = None, error_code: Optional[str] = None) -> bool:
    """Convenience boolean check for retryability."""
    return classify_error(exc=exc, error_code=error_code) == ErrorClassification.RETRYABLE

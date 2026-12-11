"""
app/core/security/domain_canonicalizer.py
Milestone 4.4.5.1 Phase B: Domain canonicalization and origin boundary validation with secure TLS recovery.
Determines the authoritative company website landing origin while enforcing strict origin boundary policies
(permitting only exact-origin and controlled apex/WWW transitions, while rejecting unapproved subdomains and unrelated domains).
Implements safe apex/www recovery for legitimate certificate hostname mismatches with full TLS verification preserved.
"""

from enum import Enum
import logging
from typing import List, Optional, Set
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field

from app.core.security.exceptions import (
    BlockedRedirectError,
    SecurityError,
    UnapprovedOriginError,
)
from app.core.security.safe_session import SafeSession
from app.core.security.url_guardrails import (
    are_origins_interchangeable,
    extract_canonical_origin,
    normalize_url,
    validate_url,
)

logger = logging.getLogger(__name__)


class TLSFailureReason(str, Enum):
    """Accurate classification of TLS handshake and certificate failures."""
    HOSTNAME_MISMATCH = "HOSTNAME_MISMATCH"
    EXPIRED_CERTIFICATE = "EXPIRED_CERTIFICATE"
    UNTRUSTED_CA = "UNTRUSTED_CA"
    CHAIN_FAILURE = "CHAIN_FAILURE"
    HANDSHAKE_ERROR = "HANDSHAKE_ERROR"
    NONE = "NONE"


def classify_tls_error(exc: BaseException) -> TLSFailureReason:
    """
    Deterministically classifies TLS handshake and certificate verification errors.
    Recursively inspects wrapped causes (requests.exceptions.SSLError -> urllib3 -> ssl.SSLCertVerificationError).
    """
    chain: List[BaseException] = []
    curr: Optional[BaseException] = exc
    while curr and curr not in chain and len(chain) < 10:
        chain.append(curr)
        curr = getattr(curr, "__cause__", None) or getattr(curr, "__context__", None)

    for ex in chain:
        msg = str(ex).lower()
        type_name = type(ex).__name__.lower()
        verify_message = str(getattr(ex, "verify_message", "")).lower()
        combined_text = f"{msg} {verify_message} {type_name}"

        # 1. Hostname Mismatch
        if any(term in combined_text for term in (
            "hostname mismatch",
            "certificate is not valid for",
            "doesn't match",
            "hostname doesn't match",
            "certificate does not match",
            "certificateverifyfailed: hostname mismatch",
        )):
            return TLSFailureReason.HOSTNAME_MISMATCH

        # 2. Expired Certificate
        if any(term in combined_text for term in (
            "certificate has expired",
            "cert has expired",
            "certificate is not valid yet",
            "certificate expired",
        )):
            return TLSFailureReason.EXPIRED_CERTIFICATE

        # 3. Untrusted / Self-signed CA
        if any(term in combined_text for term in (
            "self-signed",
            "self signed",
            "unable to get local issuer certificate",
            "unknown ca",
            "certificate verify failed: ip address mismatch",
            "authority invalid",
            "cert authority not trusted",
        )):
            return TLSFailureReason.UNTRUSTED_CA

        # 4. Chain failure
        if any(term in combined_text for term in (
            "certificate chain",
            "unable to verify the first certificate",
            "chain of trust",
        )):
            return TLSFailureReason.CHAIN_FAILURE

    # 5. Exclude network/read timeouts from TLS handshake errors
    for ex in chain:
        msg = str(ex).lower()
        type_name = type(ex).__name__.lower()
        if "timed out" in msg or "readtimeout" in type_name or "connecttimeout" in type_name or isinstance(ex, TimeoutError):
            return TLSFailureReason.NONE

    # 6. General SSL / TLS handshake error
    for ex in chain:
        msg = str(ex).lower()
        type_name = type(ex).__name__.lower()
        if "ssl" in type_name or "tls" in type_name or "cert" in type_name or "handshake" in msg:
            return TLSFailureReason.HANDSHAKE_ERROR

    return TLSFailureReason.NONE


def is_apex_domain(hostname: str) -> bool:
    """Checks whether hostname is a registered apex domain rather than an arbitrary subdomain."""
    clean = hostname.lower().strip(".")
    if not clean:
        return False
    parts = clean.split(".")
    if len(parts) < 2:
        return False

    two_part_tlds = {
        "co.in", "com.in", "net.in", "org.in", "gov.in", "ac.in",
        "co.uk", "org.uk", "me.uk", "ltd.uk",
        "com.au", "net.au", "org.au",
        "co.nz", "org.nz",
        "co.za", "com.sg", "com.my", "co.jp",
    }
    if len(parts) >= 3:
        last_two = f"{parts[-2]}.{parts[-1]}"
        if last_two in two_part_tlds:
            return len(parts[:-2]) == 1

    return len(parts[:-1]) == 1


class CanonicalDomainResult(BaseModel):
    """Structured result returned by DomainCanonicalizer."""
    original_url: str
    final_url: str
    canonical_origin: str           # e.g. "https://www.example.com"
    registered_host: str            # Base host e.g. "example.com"
    is_https: bool = False
    redirect_chain: List[str] = Field(default_factory=list)
    status_code: int = 0
    is_valid: bool = False
    error_message: Optional[str] = None
    original_hostname: Optional[str] = None
    attempted_alternative: Optional[str] = None
    tls_failure_reason: TLSFailureReason = TLSFailureReason.NONE
    recovery_outcome: Optional[str] = None  # RECOVERED_APEX_WWW, RECOVERY_FAILED, RECOVERY_INELIGIBLE, NONE


class DomainCanonicalizer:
    """
    Validates company website candidates, resolves redirect chains safely,
    and establishes the canonical origin for crawling.
    Features secure apex/www TLS hostname mismatch recovery with zero TLS relaxation.
    """

    def __init__(
        self,
        session: Optional[SafeSession] = None,
        allow_www_apex: bool = True,
        max_redirects: int = 5,
        total_timeout: float = 10.0,
    ):
        self.session = session or SafeSession(
            max_redirects=max_redirects,
            total_timeout=total_timeout,
        )
        self.allow_www_apex = allow_www_apex
        self._owns_session = session is None

    def close(self) -> None:
        """Closes the underlying safe session if owned."""
        if self._owns_session and self.session:
            self.session.close()

    def _extract_base_host(self, hostname: str) -> str:
        """Extracts base host (stripping leading www. if present)."""
        clean = hostname.lower().strip(".")
        if clean.startswith("www."):
            return clean[4:]
        return clean

    def _get_apex_www_alternative(self, hostname: str) -> Optional[str]:
        """
        Derives the strictly equivalent apex or www hostname.
        Rejects arbitrary subdomains (e.g. portal.example.com, blog.test.co).
        - www.example.com -> example.com (if apex)
        - example.com -> www.example.com (if apex)
        """
        if not self.allow_www_apex or not hostname:
            return None

        clean = hostname.lower().strip(".")
        if clean.startswith("www."):
            apex = clean[4:]
            if is_apex_domain(apex):
                return apex
            return None

        if is_apex_domain(clean):
            return f"www.{clean}"

        return None

    def _validate_origin_transition(self, current_url: str, next_url: str) -> None:
        """
        Policy enforcement callback invoked during redirects:
        - Validates that redirect destination stays within permitted boundary.
        - Permits HTTP to HTTPS upgrade.
        - Permits apex <-> www interchange (if enabled).
        - Rejects HTTPS to HTTP downgrade.
        - Rejects unrelated domains and unapproved subdomains.
        """
        curr_parsed = urlsplit(current_url)
        next_parsed = urlsplit(next_url)

        curr_scheme = curr_parsed.scheme.lower()
        next_scheme = next_parsed.scheme.lower()

        # Reject downgrade from HTTPS to HTTP
        if curr_scheme == "https" and next_scheme == "http":
            raise BlockedRedirectError(
                f"Insecure downgrade: redirect from HTTPS ({current_url}) to HTTP ({next_url}) is prohibited."
            )

        curr_host = (curr_parsed.hostname or "").lower()
        next_host = (next_parsed.hostname or "").lower()

        curr_base = self._extract_base_host(curr_host)
        next_base = self._extract_base_host(next_host)

        # 1. Base host mismatch (unrelated domain)
        if curr_base != next_base:
            raise UnapprovedOriginError(
                f"Unrelated domain redirect rejected: from '{curr_host}' to '{next_host}'"
            )

        # 2. Subdomain boundary check
        allowed_hosts = {curr_base}
        if self.allow_www_apex:
            allowed_hosts.add(f"www.{curr_base}")

        if next_host not in allowed_hosts:
            raise UnapprovedOriginError(
                f"Unapproved subdomain redirect rejected: '{next_host}' is not in permitted origin set {allowed_hosts}"
            )

    def canonicalize(self, raw_url: str, total_timeout: Optional[float] = None) -> CanonicalDomainResult:
        """
        Evaluates a raw company website URL:
        1. Pre-normalizes syntax (e.g. 'example.com' -> 'https://example.com').
        2. Dispatches request through SafeSession with redirect verification hook and strict TLS verification.
        3. If TLS hostname mismatch occurs, safely evaluates eligible apex/www alternative.
        4. Extracts and verifies canonical origin and final URL.
        5. Returns structured CanonicalDomainResult.
        """
        if not raw_url or not isinstance(raw_url, str):
            return CanonicalDomainResult(
                original_url=str(raw_url),
                final_url="",
                canonical_origin="",
                registered_host="",
                is_valid=False,
                error_message="Website URL must be a non-empty string.",
                recovery_outcome="NONE",
            )

        # Ensure scheme is present
        candidate = raw_url.strip()
        if not candidate.startswith(("http://", "https://")):
            candidate = f"https://{candidate}"

        try:
            # 1. Pre-flight URL validation
            validated_input = validate_url(candidate)
        except SecurityError as sec_err:
            return CanonicalDomainResult(
                original_url=candidate,
                final_url="",
                canonical_origin="",
                registered_host="",
                is_valid=False,
                error_message=f"Pre-flight URL validation failed: {sec_err}",
                recovery_outcome="NONE",
            )

        parsed_initial = urlsplit(validated_input)
        initial_host = parsed_initial.hostname or ""
        initial_base_host = self._extract_base_host(initial_host)

        get_kwargs = {
            "allow_redirects": True,
            "redirect_validator": self._validate_origin_transition,
        }
        if total_timeout is not None:
            get_kwargs["total_timeout"] = total_timeout

        try:
            # 2. Execute safe request with custom redirect validation hook
            response = self.session.get(
                validated_input,
                verify=True,
                **get_kwargs,
            )

            final_url = response.url
            final_origin = extract_canonical_origin(final_url)
            final_parsed = urlsplit(final_url)
            final_base_host = self._extract_base_host(final_parsed.hostname or "")

            # Terminal safety check: origin must be permitted
            allowed_hosts = {initial_base_host}
            if self.allow_www_apex:
                allowed_hosts.add(f"www.{initial_base_host}")

            if (final_parsed.hostname or "").lower() not in allowed_hosts:
                return CanonicalDomainResult(
                    original_url=validated_input,
                    final_url=final_url,
                    canonical_origin=final_origin,
                    registered_host=final_base_host,
                    status_code=response.status_code,
                    is_valid=False,
                    error_message=f"Terminal host '{final_parsed.hostname}' is outside permitted origin boundary.",
                    original_hostname=initial_host,
                    recovery_outcome="NONE",
                )

            return CanonicalDomainResult(
                original_url=validated_input,
                final_url=final_url,
                canonical_origin=final_origin,
                registered_host=final_base_host,
                is_https=final_parsed.scheme.lower() == "https",
                redirect_chain=getattr(response, "redirect_chain", []),
                status_code=response.status_code,
                is_valid=True,
                original_hostname=initial_host,
                recovery_outcome="NONE",
            )

        except Exception as exc:
            tls_reason = classify_tls_error(exc)

            # Phase B: Safe recovery for eligible apex/www certificate hostname mismatches
            if tls_reason == TLSFailureReason.HOSTNAME_MISMATCH and self.allow_www_apex:
                alt_host = self._get_apex_www_alternative(initial_host)
                if alt_host:
                    alt_url = urlunsplit((
                        parsed_initial.scheme,
                        alt_host,
                        parsed_initial.path or "/",
                        parsed_initial.query,
                        parsed_initial.fragment,
                    ))
                    logger.info(
                        "Attempting secure apex/www TLS recovery: original host '%s' had mismatch; trying '%s'",
                        initial_host,
                        alt_host,
                    )
                    try:
                        validated_alt = validate_url(alt_url)
                        alt_response = self.session.get(
                            validated_alt,
                            verify=True,
                            **get_kwargs,
                        )

                        alt_final_url = alt_response.url
                        alt_final_origin = extract_canonical_origin(alt_final_url)
                        alt_final_parsed = urlsplit(alt_final_url)
                        alt_final_base = self._extract_base_host(alt_final_parsed.hostname or "")

                        allowed_hosts = {initial_base_host}
                        if self.allow_www_apex:
                            allowed_hosts.add(f"www.{initial_base_host}")

                        if (alt_final_parsed.hostname or "").lower() in allowed_hosts:
                            logger.info(
                                "Successfully recovered hostname via secure apex/www transition: '%s' -> '%s'",
                                initial_host,
                                alt_host,
                            )
                            return CanonicalDomainResult(
                                original_url=validated_input,
                                final_url=alt_final_url,
                                canonical_origin=alt_final_origin,
                                registered_host=alt_final_base,
                                is_https=alt_final_parsed.scheme.lower() == "https",
                                redirect_chain=getattr(alt_response, "redirect_chain", []),
                                status_code=alt_response.status_code,
                                is_valid=True,
                                original_hostname=initial_host,
                                attempted_alternative=alt_host,
                                tls_failure_reason=TLSFailureReason.HOSTNAME_MISMATCH,
                                recovery_outcome="RECOVERED_APEX_WWW",
                            )

                    except Exception as alt_exc:
                        logger.warning(
                            "Apex/www TLS recovery failed for '%s' alternative '%s': %s",
                            initial_host,
                            alt_host,
                            alt_exc,
                        )
                        return CanonicalDomainResult(
                            original_url=validated_input,
                            final_url="",
                            canonical_origin="",
                            registered_host=initial_base_host,
                            is_valid=False,
                            error_message=f"TLS recovery failed: original host '{initial_host}' had mismatch, and alternative '{alt_host}' failed: {alt_exc}",
                            original_hostname=initial_host,
                            attempted_alternative=alt_host,
                            tls_failure_reason=TLSFailureReason.HOSTNAME_MISMATCH,
                            recovery_outcome="RECOVERY_FAILED",
                        )

            # Ineligible or unrecoverable error
            logger.warning("Canonicalization failed for %s: %s (TLS reason: %s)", validated_input, exc, tls_reason.value)
            recovery_outcome = "RECOVERY_INELIGIBLE" if tls_reason != TLSFailureReason.NONE else "NONE"
            return CanonicalDomainResult(
                original_url=validated_input,
                final_url="",
                canonical_origin="",
                registered_host=initial_base_host,
                is_valid=False,
                error_message=str(exc),
                original_hostname=initial_host,
                tls_failure_reason=tls_reason,
                recovery_outcome=recovery_outcome,
            )

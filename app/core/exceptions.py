"""
app/core/exceptions.py
Domain exceptions for Agent 2 (Website Intelligence Agent).
"""


class WebsiteIntelError(Exception):
    """Base exception for all Agent 2 errors."""
    pass


class DatabaseConnectionError(WebsiteIntelError):
    """Raised when PostgreSQL connection fails or pool cannot be created."""
    pass


class DatabaseQueryError(WebsiteIntelError):
    """Raised when a PostgreSQL query fails to execute."""
    pass


class ExhibitorNotFoundError(WebsiteIntelError):
    """Raised when an exhibitor UUID is not found in exhibitor_scraper.exhibitors."""
    pass


class MissingWebsiteError(WebsiteIntelError):
    """Raised when an exhibitor lacks a website URL required for crawling."""
    pass


class PermissionViolationError(WebsiteIntelError):
    """Raised when an operation attempts to violate read-only isolation on exhibitor_scraper."""
    pass


class InvalidTargetError(WebsiteIntelError):
    """Raised when target parameters (UUID or Job ID) are malformed."""
    pass


class MigrationError(WebsiteIntelError):
    """Raised when a database migration fails to execute."""
    pass


# ---------------------------------------------------------------------------
# Milestone 4.4.4.2: Persistence Integration & Fencing Exceptions
# ---------------------------------------------------------------------------

class FencingError(WebsiteIntelError):
    """Raised when worker lease validation, token, or expiry check fails."""
    pass


class OwnershipViolationError(WebsiteIntelError):
    """Raised when an operation attempts to mutate records belonging to another exhibitor."""
    pass


class JobMismatchError(WebsiteIntelError):
    """Raised when a profile ID or child record is associated with a different job."""
    pass


class SequenceCollisionError(WebsiteIntelError):
    """Raised when an incoming request sequence collides with a sequence claimed by another job."""
    pass


class PersistenceIntegrityError(WebsiteIntelError):
    """Raised when set-based post-persistence or archive verification fails."""
    pass


class PayloadValidationError(WebsiteIntelError):
    """Raised when a persistence payload contains invalid, duplicate, or malformed data."""
    pass


class SecurityViolationError(WebsiteIntelError):
    """Raised when a URL crosses the strict canonical origin authority boundary."""
    pass

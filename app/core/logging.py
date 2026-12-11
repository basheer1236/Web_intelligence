"""
app/core/logging.py
Structured logging infrastructure for Agent 2 (Website Intelligence Agent).
Provides JSON formatting, correlation fields, consistent event names,
and rigorous credential/DSN/token redaction.
"""

from datetime import datetime, timezone
import json
import logging
import re
from typing import Any, Dict, Optional

# Regular expressions for scrubbing credentials and secrets from logs
RE_PASSWORD_PARAM = re.compile(r"(password\s*=\s*)(['\"]?)[^\s'\"]+\2", re.IGNORECASE)
RE_URI_CREDENTIALS = re.compile(r"://([^:]+):([^@]+)@", re.IGNORECASE)
RE_BEARER_TOKEN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
RE_API_KEY = re.compile(r"(['\"]?(?:api[_-]?key|token|secret)['\"]?\s*[:=]\s*['\"]?)[^\s'\",&]+", re.IGNORECASE)
RE_QUERY_CREDS = re.compile(r"([?&](?:token|key|secret|password|auth|api_key)=)[^&#\s]+", re.IGNORECASE)


def redact_sensitive_data(message: str) -> str:
    """
    Sanitizes log messages, URLs, DSNs, and stack traces by redacting passwords,
    API keys, bearer tokens, and embedded URI credentials.
    """
    if not message or not isinstance(message, str):
        return str(message or "")
    sanitized = RE_PASSWORD_PARAM.sub(r"\1***\2", message)
    sanitized = RE_URI_CREDENTIALS.sub(r"://\1:***@", sanitized)
    sanitized = RE_BEARER_TOKEN.sub(r"\1***", sanitized)
    sanitized = RE_API_KEY.sub(r"\1***", sanitized)
    sanitized = RE_QUERY_CREDS.sub(r"\1***", sanitized)
    return sanitized


class StructuredJsonFormatter(logging.Formatter):
    """
    Emits log records as single-line JSON objects with standard correlation fields.
    Automatically scrubs sensitive credentials and parameters.
    """

    def __init__(self, service_name: str = "website-intelligence-agent"):
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        # Standard correlation and operational fields
        now_utc = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        log_obj: Dict[str, Any] = {
            "timestamp": now_utc,
            "level": record.levelname,
            "service": self.service_name,
            "logger": record.name,
            "event": getattr(record, "event", "log_message"),
            "message": redact_sensitive_data(record.getMessage()),
        }

        # Optional correlation fields attached via `extra`
        for field in (
            "job_id",
            "exhibitor_id",
            "worker_id",
            "attempt",
            "duration_ms",
            "outcome",
            "error_type",
            "status",
            "canonical_origin",
        ):
            val = getattr(record, field, None)
            if val is not None:
                if isinstance(val, str):
                    val = redact_sensitive_data(val)
                log_obj[field] = val

        # Include exception information if present (sanitized)
        if record.exc_info and record.exc_info[1]:
            exc = record.exc_info[1]
            log_obj["error_type"] = type(exc).__name__
            log_obj["error_detail"] = redact_sensitive_data(str(exc))
            if record.exc_text:
                log_obj["exception"] = redact_sensitive_data(record.exc_text)

        return json.dumps(log_obj, ensure_ascii=False)


class StructuredLoggerAdapter(logging.LoggerAdapter):
    """
    Convenience wrapper that injects contextual correlation fields (job_id, exhibitor_id,
    worker_id, attempt) into every log call.
    """

    def process(self, msg: Any, kwargs: Any) -> tuple[Any, Any]:
        extra = kwargs.get("extra", {})
        merged = {**self.extra, **extra}
        kwargs["extra"] = merged
        return msg, kwargs

    def log_event(
        self,
        level: int,
        event: str,
        message: str,
        outcome: Optional[str] = None,
        duration_ms: Optional[float] = None,
        error_type: Optional[str] = None,
        **extra_fields: Any,
    ) -> None:
        """Emits a structured log event with standardized event name and correlation keys."""
        fields = {
            "event": event,
            **extra_fields,
        }
        if outcome is not None:
            fields["outcome"] = outcome
        if duration_ms is not None:
            fields["duration_ms"] = round(duration_ms, 2)
        if error_type is not None:
            fields["error_type"] = error_type
        self.log(level, message, extra=fields)


def get_structured_logger(
    name: str,
    job_id: Optional[str] = None,
    exhibitor_id: Optional[str] = None,
    worker_id: Optional[str] = None,
    attempt: Optional[int] = None,
) -> StructuredLoggerAdapter:
    """Returns a StructuredLoggerAdapter configured with the provided correlation keys."""
    raw_logger = logging.getLogger(name)
    extra: Dict[str, Any] = {}
    if job_id:
        extra["job_id"] = job_id
    if exhibitor_id:
        extra["exhibitor_id"] = exhibitor_id
    if worker_id:
        extra["worker_id"] = worker_id
    if attempt is not None:
        extra["attempt"] = attempt
    return StructuredLoggerAdapter(raw_logger, extra)

"""
app/crawler/parsers/factory.py
Parser configuration, routing factory, and deterministic fallback logic.
Controlled by WEBSITE_HTML_PARSER ('legacy' | 'scrapling', default 'legacy').
"""

import logging
import os
from typing import Any, Dict, Optional, Union

from app.crawler.parsers.base import BaseHTMLParserAdapter
from app.crawler.parsers.legacy_parser import LegacyHTMLParserAdapter
from app.crawler.parsers.scrapling_parser import ScraplingHTMLParserAdapter

logger = logging.getLogger(__name__)

VALID_PARSERS = ("legacy", "scrapling")
DEFAULT_PARSER = "legacy"


class ParserConfigError(ValueError):
    """Raised when WEBSITE_HTML_PARSER is set to an unsupported value."""
    pass


def get_configured_parser_name(override: Optional[str] = None) -> str:
    """
    Reads and validates WEBSITE_HTML_PARSER (default: 'legacy').
    Raises ParserConfigError if configured to an unsupported value.
    """
    raw = override if override is not None else os.getenv("WEBSITE_HTML_PARSER", DEFAULT_PARSER)
    normalized = str(raw).strip().lower()
    if not normalized:
        return DEFAULT_PARSER
    if normalized not in VALID_PARSERS:
        raise ParserConfigError(
            f"Invalid WEBSITE_HTML_PARSER configuration: '{raw}'. "
            f"Supported values are: {', '.join(VALID_PARSERS)}."
        )
    return normalized


class HTMLParserFactory:
    """
    Routes in-memory HTML extraction to the configured parser adapter
    with automatic fallback from Scrapling to Legacy HTMLParser on failure.
    """

    _legacy_adapter = LegacyHTMLParserAdapter()
    _scrapling_adapter = ScraplingHTMLParserAdapter()

    @classmethod
    def get_adapter(cls, parser_name: Optional[str] = None) -> BaseHTMLParserAdapter:
        name = get_configured_parser_name(parser_name)
        if name == "scrapling":
            return cls._scrapling_adapter
        return cls._legacy_adapter

    @classmethod
    def parse(
        cls,
        html_input: Union[str, bytes],
        base_url: str,
        max_snippet_length: int = 1000,
        parser_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        requested = get_configured_parser_name(parser_override)
        effective = requested
        fallback_triggered = False
        fallback_reason: Optional[str] = None

        if requested == "scrapling":
            try:
                result = cls._scrapling_adapter.parse(
                    html_input,
                    base_url=base_url,
                    max_snippet_length=max_snippet_length,
                )
            except Exception as exc:
                fallback_triggered = True
                fallback_reason = f"{type(exc).__name__}: {exc}"
                effective = "legacy"
                logger.warning(
                    "Scrapling parser failed for %s (%s); falling back to legacy HTMLParser.",
                    base_url,
                    fallback_reason,
                )
                result = cls._legacy_adapter.parse(
                    html_input,
                    base_url=base_url,
                    max_snippet_length=max_snippet_length,
                )
        else:
            result = cls._legacy_adapter.parse(
                html_input,
                base_url=base_url,
                max_snippet_length=max_snippet_length,
            )

        result["parser_diagnostics"] = {
            "requested_parser": requested,
            "effective_parser": effective,
            "fallback_triggered": fallback_triggered,
            "fallback_reason": fallback_reason,
        }
        return result

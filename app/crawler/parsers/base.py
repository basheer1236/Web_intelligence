"""
app/crawler/parsers/base.py
Base contract and input normalization for Agent 2 HTML parser adapters.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, Union


def normalize_html_input(html_input: Union[str, bytes, None]) -> str:
    """
    Safely normalizes in-memory HTML input (str, bytes, or None) to a Python str.
    Never performs network I/O.
    """
    if html_input is None:
        return ""
    if isinstance(html_input, str):
        return html_input
    if isinstance(html_input, (bytes, bytearray)):
        try:
            return bytes(html_input).decode("utf-8")
        except UnicodeDecodeError:
            return bytes(html_input).decode("latin-1", errors="replace")
    return ""


class BaseHTMLParserAdapter(ABC):
    """Abstract contract for in-memory HTML parsing adapters."""

    parser_name: str = "base"

    @abstractmethod
    def parse(
        self,
        html_input: Union[str, bytes],
        base_url: str,
        max_snippet_length: int = 1000,
    ) -> Dict[str, Any]:
        """
        Parses already-fetched HTML into a standardized dictionary matching
        DeterministicHTMLExtractor.extract() output contracts.
        """
        raise NotImplementedError

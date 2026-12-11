"""
app/crawler/parsers/__init__.py
Modular HTML parser adapters for Agent 2 (legacy HTMLParser and Scrapling Selector).
"""

from app.crawler.parsers.base import BaseHTMLParserAdapter, normalize_html_input
from app.crawler.parsers.factory import HTMLParserFactory, ParserConfigError, get_configured_parser_name
from app.crawler.parsers.legacy_parser import LegacyHTMLParserAdapter
from app.crawler.parsers.scrapling_parser import ScraplingHTMLParserAdapter

__all__ = [
    "BaseHTMLParserAdapter",
    "HTMLParserFactory",
    "LegacyHTMLParserAdapter",
    "ParserConfigError",
    "ScraplingHTMLParserAdapter",
    "get_configured_parser_name",
    "normalize_html_input",
]

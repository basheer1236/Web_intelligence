"""
app/crawler/__init__.py
Bounded website crawler and deterministic page classification package.
"""

from app.crawler.classifier import (
    CATEGORIES,
    DeterministicPageClassifier,
)
from app.crawler.config import CrawlLimits
from app.crawler.crawler import BoundedWebsiteCrawler
from app.crawler.html_extractor import DeterministicHTMLExtractor
from app.crawler.models import (
    CrawledPageResult,
    CrawlJobSummary,
    PageClassification,
)
from app.crawler.rate_limiter import OriginRateLimiter, normalize_origin_key
from app.crawler.robots import RobotsTxtManager
from app.crawler.url_frontier import URLFrontier

__all__ = [
    "CrawlLimits",
    "PageClassification",
    "CrawledPageResult",
    "CrawlJobSummary",
    "URLFrontier",
    "RobotsTxtManager",
    "DeterministicHTMLExtractor",
    "DeterministicPageClassifier",
    "BoundedWebsiteCrawler",
    "OriginRateLimiter",
    "normalize_origin_key",
    "CATEGORIES",
]

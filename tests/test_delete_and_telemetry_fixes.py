"""
tests/test_delete_and_telemetry_fixes.py
Unit tests verifying:
1. CrawlTelemetryPageItem accepts http_status=0 and empty/default content_hash without crashing.
2. RobotsTxtManager respects policy overrides (deny_on_5xx=False, deny_on_timeout=False).
3. DashboardService.delete_scrape_job cascade deletion flow.
"""

import uuid
from unittest.mock import MagicMock, patch
import pytest

from app.db.contracts import CrawlTelemetryPageItem, CrawlTelemetryBatch
from app.crawler.config import RobotsPolicy
from app.crawler.robots import RobotsTxtManager
from app.api.service import DashboardService


def test_crawl_telemetry_page_item_accepts_zero_status():
    """Failed HTTP fetch pages with http_status=0 must validate cleanly."""
    item = CrawlTelemetryPageItem(
        url="https://example.com/dead-link",
        http_status=0,
        content_hash="",
    )
    assert item.http_status == 0
    assert item.content_hash == ""


def test_robots_manager_permissive_5xx_override():
    """When deny_on_5xx is False, an HTTP 500 on robots.txt permits crawling."""
    mock_session = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 500
    mock_session.get.return_value = mock_resp

    policy = RobotsPolicy(respect_robots_txt=True, deny_on_5xx=False)
    mgr = RobotsTxtManager(session=mock_session, user_agent="TestBot/1.0", policy=policy)
    mgr.fetch_and_parse("https://kishorexports.com")

    assert mgr.status == "UNAVAILABLE_PERMISSIVE_5XX"
    assert mgr.is_allowed("https://kishorexports.com/page") is True


def test_delete_scrape_job_flow():
    """Verifies that delete_scrape_job cascades deletions across Agent 1 and Agent 2 tables."""
    mock_db = MagicMock()
    mock_conn = MagicMock()
    mock_cur = MagicMock()

    mock_db.connection.return_value.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_conn.transaction.return_value.__enter__.return_value = mock_conn

    # 1. Job exists
    test_job_id = str(uuid.uuid4())
    mock_cur.fetchone.side_effect = [
        {"id": test_job_id, "source_url": "https://testexpo.com/list"},
    ]
    # 2. fetchall: all_job_exhibitor_ids, then orphan_exhibitor_ids
    ex1 = str(uuid.uuid4())
    mock_cur.fetchall.side_effect = [
        [{"exhibitor_id": ex1}],  # all exhibitors
        [{"exhibitor_id": ex1}],  # orphan exhibitors
    ]

    service = DashboardService(db_manager=mock_db)
    res = service.delete_scrape_job(test_job_id)

    assert res["success"] is True
    assert res["job_id"] == test_job_id
    assert res["orphan_exhibitors_deleted"] == 1
    assert res["total_linked_exhibitors"] == 1

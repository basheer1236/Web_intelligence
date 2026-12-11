"""
tests/test_phase1_reliability.py
Phase 1 verification tests:
- Thread-local SafeSession isolation & cleanup
- Stale RUNNING job recovery & lease-aware metrics
- Env-based worker configuration (3, 5, 8)
- Bounded retry & exponential backoff for transient errors only
- Robots cache hit skipping rate-limiter + concurrent miss coalescing
"""

from contextlib import contextmanager
import threading
import time
from unittest.mock import MagicMock, patch

from app.agent import WebsiteIntelligenceAgent
from app.api.service import DashboardService
from app.config import DatabaseSettings
from app.core.security.exceptions import HTTPTimeoutError, SSRFError
from app.core.security.safe_session import SafeSession
from app.crawler.config import CrawlLimits
from app.crawler.crawler import BoundedWebsiteCrawler
from app.crawler.rate_limiter import OriginRateLimiter
from app.crawler.robots import RobotsDecisionCache
from app.db.repository_writer import IntelRepositoryWriter


def test_safe_session_thread_local_isolation_and_close():
    """Each worker thread receives a distinct requests.Session; close() closes all."""
    ss = SafeSession()
    main_sess = ss.session
    seen_ids = {}
    barrier = threading.Barrier(4)

    def _worker(idx: int):
        barrier.wait()
        s1 = ss.session
        s2 = ss.session
        assert s1 is s2  # Reused within same thread
        seen_ids[idx] = id(s1)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(set(seen_ids.values())) == 4
    assert id(main_sess) not in seen_ids.values()
    assert len(ss._all_sessions) == 5

    ss.close()
    assert len(ss._all_sessions) == 0


def test_stale_running_job_recovery_idempotent():
    """recover_expired_running_jobs transitions expired RUNNING rows to FAILED safely."""
    fake_cur = MagicMock()
    fake_cur.fetchall.return_value = [{"job_id": "job-expired-1"}]
    fake_conn = MagicMock()
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur

    @contextmanager
    def _conn_ctx(_role):
        yield fake_conn

    fake_db = MagicMock()
    fake_db.connection.side_effect = _conn_ctx

    writer = IntelRepositoryWriter(db_manager=fake_db, settings=DatabaseSettings(enabled=True))
    recovered = writer.recover_expired_running_jobs(grace_seconds=10)
    assert recovered == 1
    sql = fake_cur.execute.call_args[0][0]
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "status = 'RUNNING'" in sql
    assert "lease_expires_at <" in sql
    fake_conn.commit.assert_called_once()


def test_worker_configuration_from_env(monkeypatch):
    """AGENT2_BATCH_WORKERS and AGENT2_DASHBOARD_WORKERS control worker pools."""
    for workers_val in ("3", "5", "8"):
        monkeypatch.setenv("AGENT2_BATCH_WORKERS", workers_val)
        monkeypatch.setenv("POSTGRES_MAX_CONN", "16")
        agent = WebsiteIntelligenceAgent(
            retriever=MagicMock(),
            canonicalizer=MagicMock(),
            crawler=MagicMock(),
            repository_writer=MagicMock(),
            repository_reader=MagicMock(),
            coordinator=MagicMock(),
        )
        assert agent.max_workers == int(workers_val)

    monkeypatch.setenv("AGENT2_DASHBOARD_WORKERS", "6")
    svc = DashboardService(db_manager=MagicMock())
    assert svc.executor._max_workers == 6


def test_bounded_retry_only_on_transient_errors():
    """Transient HTTP 503 / HTTPTimeoutError retry up to max; 404 and SSRFError do not."""
    crawler = BoundedWebsiteCrawler(
        session=MagicMock(),
        canonicalizer=MagicMock(),
        max_request_retries=2,
        retry_backoff_base_seconds=0.0,
    )

    resp_503 = MagicMock(status_code=503)
    resp_200 = MagicMock(status_code=200)
    crawler.session.get.side_effect = [resp_503, resp_200]
    out = crawler._fetch_page_with_retry("https://example.com", lambda: 20.0)
    assert out.status_code == 200
    assert crawler.session.get.call_count == 2

    # Permanent HTTP 404 should not retry
    crawler.session.get.reset_mock()
    crawler.session.get.side_effect = [MagicMock(status_code=404)]
    out_404 = crawler._fetch_page_with_retry("https://example.com/missing", lambda: 20.0)
    assert out_404.status_code == 404
    assert crawler.session.get.call_count == 1

    # SSRFError must never retry
    crawler.session.get.reset_mock()
    crawler.session.get.side_effect = SSRFError("Blocked private IP")
    try:
        crawler._fetch_page_with_retry("http://127.0.0.1", lambda: 20.0)
        assert False, "Expected SSRFError"
    except SSRFError:
        assert crawler.session.get.call_count == 1

    # HTTPTimeoutError retries max_request_retries + 1 attempts total
    crawler.session.get.reset_mock()
    crawler.session.get.side_effect = HTTPTimeoutError("timeout")
    try:
        crawler._fetch_page_with_retry("https://slow.example.com", lambda: 20.0)
        assert False, "Expected HTTPTimeoutError"
    except HTTPTimeoutError:
        assert crawler.session.get.call_count == 3


def test_robots_cache_hit_skips_rate_limiter_and_coalesces_misses():
    """Cache hit skips rate_limiter.acquire; concurrent misses coalesce to 1 fetch."""
    cache = RobotsDecisionCache()
    cache.set("https://cached.example.com", "PARSED", None, "cached")

    rate_limiter = MagicMock(spec=OriginRateLimiter)
    rate_limiter.acquire.return_value = 0.0

    canon = MagicMock()
    canon.canonicalize.return_value = MagicMock(
        is_valid=True,
        canonical_origin="https://cached.example.com",
        final_url="https://cached.example.com/",
    )

    session = MagicMock(spec=SafeSession)
    session.get.return_value = MagicMock(
        status_code=200,
        url="https://cached.example.com/",
        headers={"Content-Type": "text/html"},
        content=b"<html><title>Hi</title></html>",
        text="<html><title>Hi</title></html>",
    )

    crawler = BoundedWebsiteCrawler(
        session=session,
        canonicalizer=canon,
        limits=CrawlLimits(max_pages=1, polite_delay_seconds=0.5),
        rate_limiter=rate_limiter,
    )
    crawler.robots_cache = cache

    with patch("app.crawler.robots.RobotsTxtManager.is_allowed", return_value=True):
        crawler.crawl_company("https://cached.example.com")

    # Rate limiter called ONLY once (for the page), NOT for cached robots.txt
    assert rate_limiter.acquire.call_count == 1

    # Concurrent cache miss coalescing test
    miss_cache = RobotsDecisionCache()
    fetch_count = 0
    fetch_lock = threading.Lock()
    barrier = threading.Barrier(3)

    def _concurrent_miss():
        nonlocal fetch_count
        barrier.wait()
        if miss_cache.get("https://new.example.com") is not None:
            return
        is_leader, evt = miss_cache.acquire_inflight("https://new.example.com")
        if is_leader:
            try:
                time.sleep(0.05)
                with fetch_lock:
                    fetch_count += 1
                miss_cache.set("https://new.example.com", "PARSED", None, "fetched")
            finally:
                miss_cache.release_inflight("https://new.example.com")
        else:
            evt.wait(timeout=2.0)

    threads = [threading.Thread(target=_concurrent_miss) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert fetch_count == 1
    assert miss_cache.get("https://new.example.com") is not None

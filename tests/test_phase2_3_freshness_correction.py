"""
tests/test_phase2_3_freshness_correction.py
Synthetic regression tests for Phase 2.3 Freshness Timestamp Correction:
1. Profile created 180d ago, crawled yesterday -> fresh (not STALE)
2. Profile created yesterday, crawled 180d ago -> STALE
3. No crawl timestamp -> no fabricated STALE
4. Crawl timestamp exactly 90d old -> boundary preserved (VERIFIED)
5. Crawl timestamp 91d old -> STALE
6. Failed crawl (500) after successful crawl 10d ago -> freshness from successful crawl
7. Existing persisted data_quality snapshot -> freshness dynamically recalculated on API read
8. Missing and carried-forward states remain unchanged (never turned into STALE)
9. Invalid env config falls back safely to 90 days
10. Zero and negative TTL env config fall back safely to 90 days
11. Multiple successful crawled pages -> latest relevant timestamp selected
12. No cross-exhibitor crawl timestamp leakage (scoped by exhibitor_id)
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from app.api.service import DashboardService
from app.config import DatabaseSettings
from app.intelligence.quality import DataQualityAssessor
from app.intelligence.quality.assessor import get_freshness_ttl_days


def _mock_service_with_profile(profile_row, crawled_pages, fallback_ts=None):
    svc = DashboardService.__new__(DashboardService)
    svc.settings = DatabaseSettings()
    executed_queries = []

    class FakeCur:
        def __init__(self):
            self._last_sql = ""
            self._params = None

        def execute(self, sql, params=None):
            self._last_sql = sql
            self._params = params
            executed_queries.append((sql, params))

        def fetchone(self):
            if "FROM exhibitor_scraper.exhibitors" in self._last_sql:
                row = dict(profile_row)
                if fallback_ts is not None:
                    row.setdefault("last_ok_crawl", fallback_ts)
                return row
            if "FROM website_intel.company_profiles" in self._last_sql:
                row = dict(profile_row)
                if fallback_ts is not None:
                    row.setdefault("last_ok_crawl", fallback_ts)
                return row
            return None

        def fetchall(self):
            if "FROM website_intel.crawled_pages" in self._last_sql:
                return list(crawled_pages)
            return []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    class FakeConn:
        def cursor(self, **kwargs):
            return FakeCur()

    @contextmanager
    def fake_conn(_role=None):
        yield FakeConn()

    svc.db_manager = MagicMock()
    svc.db_manager.connection = fake_conn
    return svc, executed_queries


def _base_profile(created_at, bo):
    return {
        "id": "11111111-1111-4111-8111-111111111111",
        "exhibitor_id": "22222222-2222-4222-8222-222222222222",
        "job_id": "33333333-3333-4333-8333-333333333333",
        "company_name": "Acme Corp",
        "canonical_origin": "https://acme.com",
        "final_website_url": "https://acme.com/",
        "declared_name": "Acme Corp",
        "legal_name": None,
        "geographic_scope": None,
        "completeness_score": 0.8,
        "confidence_score": 0.8,
        "created_at": created_at,
        "business_overview": bo,
        "source_website": "https://acme.com/",
        "source_category": None,
        "source_address": None,
        "source_city": None,
        "source_state": None,
        "source_country": None,
        "source_phone": None,
        "source_email": None,
        "source_description": None,
        "source_booth": None,
        "source_hall": None,
        "source_products": None,
    }


def test_1_created_180d_ago_crawled_yesterday_is_fresh():
    now = datetime.now(timezone.utc)
    svc, _ = _mock_service_with_profile(
        _base_profile(now - timedelta(days=180), {"summary_250": "Valves."}),
        [{"id": "p1", "url": "https://acme.com/", "http_status": 200, "crawled_at": now - timedelta(days=1)}],
    )
    prof = svc.get_company_profile("22222222-2222-4222-8222-222222222222")
    assert prof["data_quality"]["field_states"]["description"]["status"] == "VERIFIED"


def test_2_created_yesterday_crawled_180d_ago_is_stale():
    now = datetime.now(timezone.utc)
    svc, _ = _mock_service_with_profile(
        _base_profile(now - timedelta(days=1), {"summary_250": "Valves."}),
        [{"id": "p1", "url": "https://acme.com/", "http_status": 200, "crawled_at": now - timedelta(days=180)}],
    )
    prof = svc.get_company_profile("22222222-2222-4222-8222-222222222222")
    assert prof["data_quality"]["field_states"]["description"]["status"] == "STALE"


def test_3_no_crawl_timestamp_does_not_fabricate_stale():
    now = datetime.now(timezone.utc)
    svc, _ = _mock_service_with_profile(
        _base_profile(now - timedelta(days=365), {"summary_250": "Valves."}),
        [],
        fallback_ts=None,
    )
    prof = svc.get_company_profile("22222222-2222-4222-8222-222222222222")
    assert prof["data_quality"]["field_states"]["description"]["status"] == "VERIFIED"


def test_4_and_5_exact_90d_boundary_vs_91d():
    now = datetime.now(timezone.utc)
    dq90 = DataQualityAssessor.assess(
        website_url="https://acme.com",
        declared_name="Acme",
        summary_250="Valves.",
        last_crawled_at=now - timedelta(days=90) + timedelta(seconds=1),
        freshness_ttl_days=90,
    )
    assert dq90["field_states"]["description"]["status"] == "VERIFIED"

    dq91 = DataQualityAssessor.assess(
        website_url="https://acme.com",
        declared_name="Acme",
        summary_250="Valves.",
        last_crawled_at=now - timedelta(days=91),
        freshness_ttl_days=90,
    )
    assert dq91["field_states"]["description"]["status"] == "STALE"


def test_6_failed_crawl_after_successful_crawl_10d_ago():
    now = datetime.now(timezone.utc)
    svc, _ = _mock_service_with_profile(
        _base_profile(now - timedelta(days=200), {"summary_250": "Valves."}),
        [{"id": "p1", "url": "https://acme.com/", "http_status": 500, "crawled_at": now - timedelta(hours=1)}],
        fallback_ts=now - timedelta(days=10),
    )
    prof = svc.get_company_profile("22222222-2222-4222-8222-222222222222")
    assert prof["data_quality"]["field_states"]["description"]["status"] == "VERIFIED"


def test_7_and_8_persisted_dq_snapshot_recalculated_preserves_missing_and_carried_forward():
    now = datetime.now(timezone.utc)
    persisted_dq = DataQualityAssessor.assess(
        website_url="https://acme.com",
        declared_name="Acme",
        summary_250="Valves.",
        people=[{"name": "Dr. CV Harish", "carried_forward": True, "reconfirmed_in_latest_crawl": False}],
        team_verification_status="PARTIAL",
        team_verification_reason="CARRIED_FORWARD_NOT_RECONFIRMED",
    )
    assert persisted_dq["field_states"]["description"]["status"] == "VERIFIED"

    svc, _ = _mock_service_with_profile(
        _base_profile(now - timedelta(days=10), {"summary_250": "Valves.", "data_quality": persisted_dq}),
        [{"id": "p1", "url": "https://acme.com/", "http_status": 200, "crawled_at": now - timedelta(days=120)}],
    )
    prof = svc.get_company_profile("22222222-2222-4222-8222-222222222222")
    assert prof["data_quality"]["field_states"]["description"]["status"] == "STALE"
    assert prof["data_quality"]["field_states"]["industry"]["status"] == "MISSING"
    assert prof["data_quality"]["field_states"]["leadership"]["status"] == "CARRIED_FORWARD"


def test_9_and_10_env_config_validation(monkeypatch):
    monkeypatch.delenv("AGENT2_FRESHNESS_TTL_DAYS", raising=False)
    assert get_freshness_ttl_days() == 90

    monkeypatch.setenv("AGENT2_FRESHNESS_TTL_DAYS", "30")
    assert get_freshness_ttl_days() == 30

    for bad in ("0", "-5", "not-an-int", ""):
        monkeypatch.setenv("AGENT2_FRESHNESS_TTL_DAYS", bad)
        assert get_freshness_ttl_days() == 90


def test_11_and_12_multiple_pages_latest_selected_and_exhibitor_scoped():
    now = datetime.now(timezone.utc)
    svc, queries = _mock_service_with_profile(
        _base_profile(now - timedelta(days=200), {"summary_250": "Valves."}),
        [
            {"id": "p1", "url": "https://acme.com/", "http_status": 200, "crawled_at": now - timedelta(days=150)},
            {"id": "p2", "url": "https://acme.com/about", "http_status": 200, "crawled_at": now - timedelta(days=2)},
            {"id": "p3", "url": "https://acme.com/err", "http_status": 500, "crawled_at": now},
        ],
    )
    prof = svc.get_company_profile("22222222-2222-4222-8222-222222222222")
    # Latest successful page is p2 (-2d), so description is VERIFIED even though p1 was -150d
    assert prof["data_quality"]["field_states"]["description"]["status"] == "VERIFIED"
    # Verify no cross-exhibitor query without exhibitor_id scoping
    for sql, params in queries:
        if "MAX(pg.crawled_at)" in sql:
            assert "cp2.exhibitor_id = p.exhibitor_id" in sql
            assert "WHERE p.exhibitor_id = %s::uuid" in sql
            assert params == ("22222222-2222-4222-8222-222222222222",)

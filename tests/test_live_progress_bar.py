"""
Tests for live enrichment progress bar telemetry and dashboard UI hooks.
"""

import pathlib
import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from starlette.testclient import TestClient

from app.api.app import app
from app.api.routes import get_dashboard_service
from app.api.service import DashboardService

client = TestClient(app)
REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_dashboard_metrics_api_returns_active_enrichments():
    """Verify /api/dashboard/metrics passes through active_enrichments for the live bar."""
    job_id = str(uuid.uuid4())
    exhibitor_id = str(uuid.uuid4())
    mock_svc = MagicMock()
    mock_svc.get_dashboard_metrics.return_value = {
        "total_agent1_exhibitors": 354,
        "total_with_websites": 339,
        "total_enriched_profiles": 189,
        "pending_enrichments": 2,
        "running_enrichments": 1,
        "failed_enrichments": 10,
        "completed_enrichments": 189,
        "recent_activity": [],
        "active_enrichments": [
            {
                "job_id": job_id,
                "exhibitor_id": exhibitor_id,
                "company_name": "MedTech India Pvt Ltd",
                "target_url": "https://medtechindia.example.com",
                "status": "RUNNING",
                "worker_id": "worker-batch",
                "elapsed_seconds": 14,
            }
        ],
    }
    app.dependency_overrides[get_dashboard_service] = lambda: mock_svc
    try:
        res = client.get("/api/dashboard/metrics")
        assert res.status_code == 200
        data = res.json()
        assert data["running_enrichments"] == 1
        assert len(data["active_enrichments"]) == 1
        assert data["active_enrichments"][0]["company_name"] == "MedTech India Pvt Ltd"
        assert data["active_enrichments"][0]["elapsed_seconds"] == 14
    finally:
        app.dependency_overrides.clear()


def test_dashboard_service_get_metrics_includes_active_enrichments():
    """Verify DashboardService.get_dashboard_metrics queries active RUNNING/PENDING jobs."""
    fake_cur = MagicMock()
    # Sequence of fetchone/fetchall calls in global get_dashboard_metrics:
    # 1. e_row (fetchone), 2. p_row (fetchone), 3. j_row (fetchone),
    # 4. recent_jobs (fetchall), 5. active_jobs (fetchall)
    fake_cur.fetchone.side_effect = [
        {"total_exhibitors": 10, "with_websites": 8},
        {"total_profiles": 3},
        {"pending": 1, "running": 2, "failed": 1, "completed": 3},
    ]
    fake_cur.fetchall.side_effect = [
        [],
        [
            {
                "job_id": str(uuid.uuid4()),
                "exhibitor_id": str(uuid.uuid4()),
                "company_name": "Active Corp",
                "target_url": "https://active.example.com",
                "status": "RUNNING",
                "worker_id": "worker-batch",
                "crawl_started_at": None,
                "created_at": None,
                "elapsed_seconds": 9,
            }
        ],
    ]

    fake_conn = MagicMock()
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur

    fake_db_manager = MagicMock()

    @contextmanager
    def _conn_ctx(_role):
        yield fake_conn

    fake_db_manager.connection.side_effect = _conn_ctx

    svc = DashboardService(db_manager=fake_db_manager)
    metrics = svc.get_dashboard_metrics()

    assert metrics["running_enrichments"] == 2
    assert metrics["pending_enrichments"] == 1
    assert len(metrics["active_enrichments"]) == 1
    assert metrics["active_enrichments"][0]["company_name"] == "Active Corp"


def test_dashboard_ui_contains_live_enrichment_progress_bar():
    """Verify index.html and app.js include the live enrichment progress bar and polling."""
    html = (REPO_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")

    assert 'id="live-enrichment-bar"' in html
    assert 'id="live-enrichment-progress-fill"' in html
    assert 'id="live-enrichment-targets"' in html
    assert "Currently Enriching" in html

    assert "function renderLiveEnrichmentBar(" in js
    assert "function syncMetricsAutoPolling(" in js
    assert "data.active_enrichments" in js

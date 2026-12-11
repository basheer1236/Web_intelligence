"""
tests/test_phase12_batch_progress.py
Tests for Phase 12 bulk scraping progress visibility, per-exhibitor status tracking,
failure isolation, concurrent callbacks, and responsive dashboard polling.
"""

from contextlib import contextmanager
import pathlib
import threading
import time
from unittest.mock import MagicMock, patch
import uuid

from starlette.testclient import TestClient

from app.agent import WebsiteIntelligenceAgent
from app.api.app import app
from app.api.routes import get_dashboard_service
from app.api.service import DashboardService

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
client = TestClient(app)


def _mock_db_for_batch(exhibitor_rows):
    fake_cur = MagicMock()
    fake_cur.fetchall.return_value = exhibitor_rows
    fake_conn = MagicMock()
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur

    @contextmanager
    def _conn_ctx(_role):
        yield fake_conn

    fake_db = MagicMock()
    fake_db.connection.side_effect = _conn_ctx
    return fake_db


def test_start_batch_enrichment_tracks_pending_running_completed_and_failed_isolated():
    e1, e2, e3 = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    db = _mock_db_for_batch([
        {"id": e1, "company_name": "Alpha Med", "website": "https://alpha.example.com"},
        {"id": e2, "company_name": "Beta Surg", "website": "https://beta.example.com"},
        {"id": e3, "company_name": "Gamma Fail", "website": "https://gamma.example.com"},
    ])
    svc = DashboardService(db_manager=db)

    gate = threading.Event()

    class FakeAgent:
        def __init__(self, max_workers=3):
            self.max_workers = max_workers

        def enrich_batch(self, eids, on_item_start=None, on_item_complete=None):
            gate.wait(timeout=3.0)
            for idx, eid in enumerate(eids):
                if on_item_start:
                    on_item_start(eid)
                if eid == e3:
                    res = {"exhibitor_id": eid, "status": "FAILED", "error": "DNS lookup failed"}
                else:
                    res = {"exhibitor_id": eid, "status": "COMPLETED", "job_id": str(uuid.uuid4())}
                if on_item_complete:
                    on_item_complete(eid, res)

        def close(self):
            pass

    with patch("app.api.service.WebsiteIntelligenceAgent", FakeAgent):
        dispatch = svc.start_batch_enrichment(exhibitor_ids=[e1, e2, e3])
        bid = dispatch["batch_id"]
        assert bid is not None
        assert dispatch["dispatched_count"] == 3

        # Immediately at t=0ms, all 3 exhibitors are PENDING
        snap0 = svc.get_batch_progress(bid)
        assert snap0["total"] == 3
        assert snap0["pending"] == 3
        assert snap0["running"] == 0
        assert snap0["is_active"] is True
        assert all(it["status"] == "PENDING" for it in snap0["items"])

        # Release worker and wait for terminal state
        gate.set()
        for _ in range(50):
            snap = svc.get_batch_progress(bid)
            if not snap["is_active"]:
                break
            time.sleep(0.02)

        assert snap["is_active"] is False
        assert snap["batch_status"] == "COMPLETED_WITH_ERRORS"
        assert snap["completed"] == 2
        assert snap["failed"] == 1
        assert snap["pending"] == 0
        assert snap["running"] == 0
        assert snap["progress_percent"] == 100
        failed_items = [it for it in snap["items"] if it["status"] == "FAILED"]
        assert len(failed_items) == 1
        assert "DNS lookup failed" in failed_items[0]["error_summary"]
        assert svc.get_latest_batch_progress()["batch_id"] == bid


def test_agent_enrich_batch_invokes_start_and_complete_callbacks_concurrently():
    agent = WebsiteIntelligenceAgent.__new__(WebsiteIntelligenceAgent)
    agent.max_workers = 3

    started = []
    completed = []
    lock = threading.Lock()

    def _fake_enrich(exhibitor_id, **_kwargs):
        time.sleep(0.01)
        if exhibitor_id == "bad":
            raise RuntimeError("Boom")
        return {"exhibitor_id": exhibitor_id, "status": "COMPLETED", "job_id": "j1"}

    agent.enrich_exhibitor = _fake_enrich

    def _on_start(eid):
        with lock:
            started.append(eid)

    def _on_complete(eid, res):
        with lock:
            completed.append((eid, res["status"]))

    summary = agent.enrich_batch(
        ["ok1", "ok2", "bad"],
        on_item_start=_on_start,
        on_item_complete=_on_complete,
    )
    assert summary.total_processed == 3
    assert set(started) == {"ok1", "ok2", "bad"}
    assert dict(completed) == {"ok1": "COMPLETED", "ok2": "COMPLETED", "bad": "FAILED"}


def test_batch_progress_api_endpoints_and_validation():
    bid = str(uuid.uuid4())
    mock_svc = MagicMock(spec=DashboardService)
    payload = {
        "batch_id": bid,
        "scrape_job_id": None,
        "batch_status": "RUNNING",
        "is_active": True,
        "total": 2,
        "pending": 1,
        "running": 1,
        "completed": 0,
        "failed": 0,
        "progress_percent": 0,
        "started_at": "2026-12-09T10:00:00Z",
        "completed_at": None,
        "latest_processed": None,
        "items": [
            {"exhibitor_id": str(uuid.uuid4()), "company_name": "Co A", "website_url": "https://a.com", "status": "RUNNING"},
            {"exhibitor_id": str(uuid.uuid4()), "company_name": "Co B", "website_url": "https://b.com", "status": "PENDING"},
        ],
    }
    mock_svc.get_batch_progress.return_value = payload
    mock_svc.get_latest_batch_progress.return_value = payload

    app.dependency_overrides[get_dashboard_service] = lambda: mock_svc
    try:
        r_latest = client.get("/api/enrichments/batches/latest")
        assert r_latest.status_code == 200
        assert r_latest.json()["batch_id"] == bid

        r_id = client.get(f"/api/enrichments/batches/{bid}")
        assert r_id.status_code == 200
        assert r_id.json()["running"] == 1

        assert client.get("/api/enrichments/batches/not-a-uuid").status_code == 400

        mock_svc.get_batch_progress.return_value = None
        assert client.get(f"/api/enrichments/batches/{uuid.uuid4()}").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_frontend_overview_has_bulk_progress_table_and_in_flight_poll_guard():
    html = (REPO_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")

    assert "bulk-batch-progress-card" in html
    assert "bulk-batch-items-tbody" in html
    assert "bulk-count-pending" in html
    assert "bulk-count-running" in html
    assert "bulk-count-completed" in html
    assert "bulk-count-failed" in html

    assert "startBatchProgressPolling" in js
    assert "batchPollInFlight" in js
    assert "metricsPollInFlight" in js
    assert "/api/enrichments/batches/" in js
    assert "clearInterval(batchPollTimer)" in js

"""
tests/test_local_only_mode.py
Verifies Agent 2's local-only architecture after removing Phase 9 authentication:
- Starts without authentication credentials.
- Dashboard and all read/discovery/enrichment/export endpoints work without login.
- Input validation, Agent 1 read-only guards, and 127.0.0.1 binding remain intact.
- No auth middleware, route dependencies, or login UI/JS remain.
"""

import pathlib
from unittest.mock import MagicMock
import uuid

import pytest
from starlette.testclient import TestClient

from app.api.app import create_app
from app.api.routes import get_dashboard_service
from app.api.service import DashboardService
from app.core.exceptions import PermissionViolationError
from app.db.repository_reader import ExhibitorReaderRepository
from app.main import EXIT_INVALID_ARGUMENTS, build_parser, handle_dashboard

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _build_local_client():
    local_app = create_app()
    mock_svc = MagicMock(spec=DashboardService)
    mock_svc.get_dashboard_metrics.return_value = {
        "total_agent1_exhibitors": 10,
        "total_with_websites": 8,
        "total_enriched_profiles": 5,
        "pending_enrichments": 0,
        "running_enrichments": 0,
        "failed_enrichments": 0,
        "completed_enrichments": 5,
        "recent_activity": [],
        "active_enrichments": [],
    }
    mock_svc.get_exhibitors_paginated.return_value = ([], 0)
    mock_svc.list_discoveries.return_value = {"items": [], "total": 0, "page": 1, "page_size": 20}
    mock_svc.run_discovery.return_value = {"processed": 0, "candidates_found": 0, "records": []}
    mock_svc.approve_discovery.return_value = {"discovery": {"id": "d1", "discovery_status": "APPROVED"}}
    mock_svc.start_batch_enrichment.return_value = {
        "batch_id": str(uuid.uuid4()),
        "total_requested": 1,
        "dispatched_count": 1,
        "skipped": 0,
        "message": "Dispatched",
        "jobs": [],
    }
    mock_svc.stream_export.return_value = iter(['{"records":[],"total_records":0}'])

    local_app.dependency_overrides[get_dashboard_service] = lambda: mock_svc
    return local_app, TestClient(local_app), mock_svc


def test_app_starts_and_dashboard_loads_without_credentials(monkeypatch):
    for key in (
        "AGENT2_ENV",
        "AGENT2_AUTH_ENABLED",
        "AGENT2_ADMIN_API_KEY",
        "AGENT2_OPERATOR_API_KEY",
        "AGENT2_VIEWER_API_KEY",
        "AGENT2_SESSION_SECRET",
        "AGENT2_CORS_ORIGINS",
    ):
        monkeypatch.delenv(key, raising=False)

    _, client, _ = _build_local_client()
    res = client.get("/")
    assert res.status_code == 200
    assert "Agent 2" in res.text
    assert client.get("/health").status_code in (200, 503)


def test_read_discovery_enrichment_and_export_work_without_auth():
    _, client, _ = _build_local_client()
    eid = str(uuid.uuid4())

    assert client.get("/api/dashboard/metrics").status_code == 200
    assert client.get("/api/exhibitors").status_code == 200
    assert client.get("/api/discoveries").status_code == 200
    assert client.post("/api/discoveries/run", json={}).status_code == 200
    assert client.post("/api/discoveries/d1/approve", json={}).status_code == 200
    assert client.post("/api/enrichments/batch", json={"exhibitor_ids": [eid]}).status_code == 202
    assert client.get("/api/exports?format=json").status_code == 200


def test_input_validation_and_readonly_guards_remain_intact():
    _, client, _ = _build_local_client()

    # Invalid UUID & invalid export format still return 400
    assert client.get("/api/exhibitors?scrape_job_id=not-a-uuid").status_code == 400
    assert client.get("/api/exports?format=xml").status_code == 400

    # Agent 1 read-only SQL guard still blocks mutating SQL
    repo = ExhibitorReaderRepository(MagicMock())
    with pytest.raises(PermissionViolationError):
        repo._assert_read_only("DELETE FROM exhibitor_scraper.exhibitors")


def test_server_defaults_to_loopback_and_blocks_wildcard_bind():
    parser = build_parser()
    args_default = parser.parse_args(["dashboard"])
    assert args_default.host == "127.0.0.1"

    args_bad = parser.parse_args(["dashboard", "--host", "0.0.0.0"])
    assert handle_dashboard(args_bad) == EXIT_INVALID_ARGUMENTS


def test_no_auth_middleware_routes_or_login_ui_remain():
    local_app, _, _ = _build_local_client()
    middleware_names = [m.cls.__name__ for m in local_app.user_middleware]
    assert "CORSMiddleware" not in middleware_names

    route_paths = {getattr(r, "path", "") for r in local_app.routes}
    assert "/api/auth/login" not in route_paths
    assert "/api/auth/logout" not in route_paths
    assert "/api/auth/session" not in route_paths
    assert not (REPO_ROOT / "app" / "api" / "auth.py").exists()

    html = (REPO_ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "auth-login-modal" not in html
    assert "auth-api-key-input" not in html
    assert "/api/auth/" not in js

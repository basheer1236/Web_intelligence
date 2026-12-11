"""
tests/test_phase5_6_export_ops.py
Phase 5 & 6 verification tests:
- Backend streaming full-dataset CSV and JSON export (/api/exports)
- /health database connectivity verification (200 healthy vs 503 degraded)
- Frontend export wiring and job status badge distinction
"""

import csv
import io
import json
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


def test_export_endpoint_streams_csv_and_json():
    """Verify /api/exports streams full CSV and JSON datasets."""
    mock_svc = MagicMock()
    mock_svc.stream_export.return_value = iter([
        "ID,Company Name,Website\n",
        "1,Alpha Corp,https://alpha.example.com\n",
        "2,Beta Corp,https://beta.example.com\n",
    ])
    app.dependency_overrides[get_dashboard_service] = lambda: mock_svc
    try:
        res_csv = client.get("/api/exports?format=csv&dataset=all")
        assert res_csv.status_code == 200
        assert "text/csv" in res_csv.headers["content-type"]
        assert "Alpha Corp" in res_csv.text
        assert "Beta Corp" in res_csv.text

        mock_svc.stream_export.return_value = iter([
            '{"records":[',
            json.dumps({"id": "1", "company_name": "Alpha Corp"}),
            '],"total_records":1}',
        ])
        res_json = client.get("/api/exports?format=json&dataset=enriched")
        assert res_json.status_code == 200
        parsed = res_json.json()
        assert parsed["total_records"] == 1
        assert parsed["records"][0]["company_name"] == "Alpha Corp"

        res_bad = client.get("/api/exports?format=xml")
        assert res_bad.status_code == 400
    finally:
        app.dependency_overrides.clear()


def test_health_endpoint_checks_database_connectivity():
    """Verify /health returns 200 when DB ping succeeds and 503 when DB is unreachable."""
    mock_db = MagicMock()
    mock_db.ping.return_value = (True, "Connected")
    with patch("app.api.app.get_db_manager", return_value=mock_db):
        res_ok = client.get("/health")
        assert res_ok.status_code == 200
        assert res_ok.json()["status"] == "healthy"
        assert res_ok.json()["database"] == "connected"

    mock_db.ping.return_value = (False, "connection refused")
    with patch("app.api.app.get_db_manager", return_value=mock_db):
        res_fail = client.get("/health")
        assert res_fail.status_code == 503
        assert res_fail.json()["status"] == "degraded"
        assert res_fail.json()["database"] == "disconnected"


def test_frontend_export_uses_backend_and_distinguishes_statuses():
    """Verify app.js triggers /api/exports and renders Partial/Skipped/Queued badges."""
    js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "/api/exports?" in js
    assert "PARTIAL_SUCCESS" in js
    assert "SKIPPED" in js
    assert "QUEUED_FORCED" in js


def _make_keyset_dataset(count: int):
    """Generates >1,000 synthetic rows including duplicate and NULL company names."""
    rows = []
    for i in range(count):
        uid = str(uuid.UUID(int=i + 1))
        if i < 5:
            cname = None
        elif 495 <= i <= 505:
            cname = "Acme Duplicate Corp"
        else:
            cname = f"Company {i:04d}"
        rows.append({
            "id": uid,
            "company_name": cname,
            "website": f"https://company{i}.example.com",
            "country": "India",
            "city": "Mumbai",
            "booth": f"B-{i}",
            "hall": "Hall 1",
            "enrichment_status": "COMPLETED" if i % 2 == 0 else "UNPROCESSED",
            "profile_id": str(uuid.UUID(int=100000 + i)) if i % 2 == 0 else None,
            "final_website_url": f"https://company{i}.example.com/" if i % 2 == 0 else None,
            "completeness_score": 0.9 if i % 2 == 0 else None,
            "confidence_score": 0.95 if i % 2 == 0 else None,
            "enriched_at": None,
        })
    rows.sort(key=lambda r: (r["company_name"] or "", r["id"]))
    return rows


def test_keyset_export_over_1000_records_duplicates_nulls_and_filters():
    """Verify keyset pagination across >1,000 rows, duplicate/NULL names, filters, and zero mutations."""
    dataset = _make_keyset_dataset(1250)
    executed_queries = []

    class _FakeCursor:
        def __init__(self):
            self._rows = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params):
            executed_queries.append((sql, params))
            assert "INSERT " not in sql.upper()
            assert "UPDATE " not in sql.upper()
            assert "DELETE " not in sql.upper()

            filtered = dataset
            # Apply status filter if present in params
            if "COMPLETED" in params:
                filtered = [r for r in filtered if r["enrichment_status"] == "COMPLETED"]

            limit = params[-1]
            if "(COALESCE(e.company_name, ''), e.id) >" in sql:
                last_name, last_id = params[-3], params[-2]
                filtered = [
                    r for r in filtered
                    if ((r["company_name"] or ""), r["id"]) > (last_name, last_id)
                ]
            self._rows = filtered[:limit]

        def fetchall(self):
            return list(self._rows)

    fake_conn = MagicMock()
    fake_conn.cursor.return_value = _FakeCursor()

    @contextmanager
    def _conn_ctx(_role):
        yield fake_conn

    fake_db = MagicMock()
    fake_db.connection.side_effect = _conn_ctx
    svc = DashboardService(db_manager=fake_db)

    # 1. JSON export across 2 batches (1000 + 250)
    json_payload = "".join(svc.stream_export(export_format="json", dataset="all"))
    parsed = json.loads(json_payload)
    assert parsed["total_records"] == 1250
    exported_ids = [r["id"] for r in parsed["records"]]
    assert len(exported_ids) == 1250
    assert len(set(exported_ids)) == 1250
    assert len(executed_queries) == 2
    assert "OFFSET" not in executed_queries[0][0]
    assert "(COALESCE(e.company_name, ''), e.id) >" in executed_queries[1][0]
    fake_conn.commit.assert_not_called()

    # 2. CSV export completeness across 2 batches
    executed_queries.clear()
    csv_text = "".join(svc.stream_export(export_format="csv", dataset="all"))
    csv_rows = list(csv.reader(io.StringIO(csv_text)))
    assert len(csv_rows) == 1251  # 1 header + 1250 records
    assert len(executed_queries) == 2

    # 3. Filtered export across batches (625 COMPLETED rows, batch_size=300 -> 3 batches)
    executed_queries.clear()
    filtered_batches = list(svc._iter_export_batches(status_filter="COMPLETED", batch_size=300))
    assert [len(b) for b in filtered_batches] == [300, 300, 25]
    filtered_ids = [r["id"] for b in filtered_batches for r in b]
    assert len(set(filtered_ids)) == 625


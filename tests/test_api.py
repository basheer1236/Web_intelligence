"""
tests/test_api.py
Comprehensive unit and integration tests for Agent 2 Control Dashboard API.
Tests endpoints, schemas, pagination, UUID validation, error handlers,
duplicate active job guards, and service boundaries.
"""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
import uuid
import pytest
from starlette.testclient import TestClient

from app.api.app import app
from app.api.routes import get_dashboard_service
from app.api.service import DashboardService
from app.core.exceptions import ExhibitorNotFoundError

client = TestClient(app)


# ============================================================================
# Fixtures & Mocks
# ============================================================================

@pytest.fixture
def mock_service():
    """Mock DashboardService instance injected into FastAPI routes."""
    mock = MagicMock(spec=DashboardService)
    app.dependency_overrides[get_dashboard_service] = lambda: mock
    yield mock
    app.dependency_overrides.clear()


# ============================================================================
# Basic Health & Static UI Tests
# ============================================================================

def test_health_check():
    """Verify system health check endpoint."""
    res = client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "healthy"
    assert data["service"] == "agent2-dashboard-api"
    assert data["version"] == "4.4.5.0"


def test_root_serves_html_dashboard():
    """Verify root / serves the static SaaS dashboard HTML."""
    res = client.get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "Agent 2" in res.text
    assert "Exhibitor Explorer" in res.text


# ============================================================================
# Metrics & Scrape Jobs Tests
# ============================================================================

def test_get_dashboard_metrics(mock_service):
    """Verify /api/dashboard/metrics returns structured aggregate counts."""
    mock_service.get_dashboard_metrics.return_value = {
        "total_agent1_exhibitors": 454,
        "total_with_websites": 401,
        "total_enriched_profiles": 18,
        "pending_enrichments": 2,
        "running_enrichments": 0,
        "failed_enrichments": 18,
        "completed_enrichments": 18,
        "recent_activity": [
            {
                "job_id": str(uuid.uuid4()),
                "exhibitor_id": str(uuid.uuid4()),
                "company_name": "Acme Pharma",
                "status": "COMPLETED",
                "duration_seconds": 12.4,
                "error_summary": None,
                "created_at": "2026-11-12T05:00:00Z",
                "finished_at": "2026-11-12T05:00:12Z",
            }
        ],
    }

    res = client.get("/api/dashboard/metrics")
    assert res.status_code == 200
    data = res.json()
    assert data["total_agent1_exhibitors"] == 454
    assert data["total_with_websites"] == 401
    assert data["total_enriched_profiles"] == 18
    assert len(data["recent_activity"]) == 1
    assert data["recent_activity"][0]["company_name"] == "Acme Pharma"


def test_get_scrape_jobs(mock_service):
    """Verify /api/scrape-jobs returns list of Agent 1 source scrape jobs."""
    job_id = str(uuid.uuid4())
    mock_service.get_scrape_jobs.return_value = [
        {
            "id": job_id,
            "source_url": "https://pharmatechexpo.com/ExhibitorsList",
            "records_saved": 454,
            "created_at": "2026-11-11T07:59:20Z",
        }
    ]

    res = client.get("/api/scrape-jobs")
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    assert data[0]["id"] == job_id
    assert data[0]["records_saved"] == 454


# ============================================================================
# Exhibitors Explorer & Pagination Tests
# ============================================================================

def test_list_exhibitors_paginated(mock_service):
    """Verify /api/exhibitors returns paginated list with total count."""
    ex_id = str(uuid.uuid4())
    mock_service.get_exhibitors_paginated.return_value = (
        [
            {
                "id": ex_id,
                "company_name": "Arbes Tools Pvt Ltd",
                "website": "https://softgelencapsulation.com",
                "category": None,
                "country": "India",
                "city": "Ahmedabad",
                "source_job_id": str(uuid.uuid4()),
                "enrichment_status": "COMPLETED",
                "last_enrichment_at": "2026-11-12T05:33:29Z",
                "latest_job_id": str(uuid.uuid4()),
                "profile_id": str(uuid.uuid4()),
            }
        ],
        454,
    )

    res = client.get("/api/exhibitors?page=1&page_size=15")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 454
    assert data["page"] == 1
    assert data["page_size"] == 15
    assert data["total_pages"] == 31
    assert len(data["items"]) == 1
    assert data["items"][0]["company_name"] == "Arbes Tools Pvt Ltd"


def test_list_exhibitors_filtering(mock_service):
    """Verify query parameters pass correctly to service."""
    mock_service.get_exhibitors_paginated.return_value = ([], 0)

    scrape_id = str(uuid.uuid4())
    res = client.get(
        f"/api/exhibitors?page=2&page_size=10&search=arbes&status=COMPLETED&scrape_job_id={scrape_id}&sort_by=company_name&sort_dir=desc"
    )
    assert res.status_code == 200
    mock_service.get_exhibitors_paginated.assert_called_once_with(
        page=2,
        page_size=10,
        search="arbes",
        scrape_job_id=scrape_id,
        status="COMPLETED",
        sort_by="company_name",
        sort_dir="desc",
    )


def test_list_exhibitors_invalid_scrape_job_uuid():
    """Verify invalid scrape_job_id returns 400 Bad Request."""
    res = client.get("/api/exhibitors?scrape_job_id=not-a-valid-uuid")
    assert res.status_code == 400
    assert "must be a valid RFC 4122 UUID" in res.json()["detail"]


# ============================================================================
# Exhibitor Detail & Validation Tests
# ============================================================================

def test_get_exhibitor_detail_success(mock_service):
    """Verify /api/exhibitors/{id} returns single exhibitor detail."""
    ex_id = str(uuid.uuid4())
    mock_service.get_exhibitor_detail.return_value = {
        "id": ex_id,
        "company_name": "Arbes Tools Pvt Ltd",
        "normalized_company_name": "arbes tools pvt ltd",
        "website": "https://softgelencapsulation.com",
        "description": "Manufacturer of pharma equipment",
        "email": "info@softgel.com",
        "emails": ["info@softgel.com"],
        "phone": "+91-9876543210",
        "phones": ["+91-9876543210"],
        "address": "GIDC Estate",
        "country": "India",
        "city": "Ahmedabad",
        "state": "Gujarat",
        "booth": "B-12",
        "hall": "2",
        "category": ["Pharma Machinery"],
        "products": ["Softgel Machine"],
        "detail_url": "https://pharmatechexpo.com/exhibitor/123",
        "first_seen_job_id": str(uuid.uuid4()),
        "last_seen_job_id": str(uuid.uuid4()),
        "source_job_ids": [str(uuid.uuid4())],
        "has_profile": True,
        "latest_job_id": str(uuid.uuid4()),
        "latest_status": "COMPLETED",
    }

    res = client.get(f"/api/exhibitors/{ex_id}")
    assert res.status_code == 200
    data = res.json()
    assert data["id"] == ex_id
    assert data["company_name"] == "Arbes Tools Pvt Ltd"
    assert data["has_profile"] is True


def test_get_exhibitor_detail_not_found(mock_service):
    """Verify 404 when exhibitor does not exist."""
    ex_id = str(uuid.uuid4())
    mock_service.get_exhibitor_detail.return_value = None

    res = client.get(f"/api/exhibitors/{ex_id}")
    assert res.status_code == 404
    assert f"Exhibitor '{ex_id}' not found" in res.json()["detail"]


def test_get_exhibitor_detail_invalid_uuid():
    """Verify 400 when invalid UUID format is provided."""
    res = client.get("/api/exhibitors/invalid-uuid-string")
    assert res.status_code == 400
    assert "must be a valid RFC 4122 UUID" in res.json()["detail"]


# ============================================================================
# Enrichment History & Profile Tests
# ============================================================================

def test_get_enrichment_history(mock_service):
    """Verify /api/exhibitors/{id}/enrichment-history returns execution history."""
    ex_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    mock_service.get_enrichment_history.return_value = [
        {
            "id": job_id,
            "exhibitor_id": ex_id,
            "company_name": "Arbes Tools Pvt Ltd",
            "status": "COMPLETED",
            "target_url": "https://softgelencapsulation.com",
            "canonical_origin": "https://softgelencapsulation.com",
            "duration_seconds": 14.2,
            "error_summary": None,
            "pages_crawled": 10,
            "created_at": "2026-11-12T05:33:00Z",
            "finished_at": "2026-11-12T05:33:14Z",
        }
    ]

    res = client.get(f"/api/exhibitors/{ex_id}/enrichment-history")
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    assert data[0]["id"] == job_id
    assert data[0]["status"] == "COMPLETED"
    assert data[0]["pages_crawled"] == 10


def test_get_company_profile(mock_service):
    """Verify /api/exhibitors/{id}/profile returns full persisted profile with child entities."""
    ex_id = str(uuid.uuid4())
    prof_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    mock_service.get_company_profile.return_value = {
        "id": prof_id,
        "exhibitor_id": ex_id,
        "job_id": job_id,
        "company_name": "Arbes Tools Pvt Ltd",
        "canonical_origin": "https://softgelencapsulation.com",
        "final_website_url": "https://softgelencapsulation.com",
        "declared_name": "Arbes Tools",
        "legal_name": "Arbes Tools Private Limited",
        "geographic_scope": "National",
        "completeness_score": 0.85,
        "confidence_score": 0.91,
        "business_overview": {
          "summary_250": "Premier manufacturer of encapsulation equipment.",
          "company_type": "Corporation",
        },
        "technologies": [
            {"category": "CMS", "name": "WordPress", "version": "6.2", "confidence_score": 0.9, "evidence_source_url": "https://softgelencapsulation.com"}
        ],
        "contacts": [
            {"contact_type": "email", "raw_value": "sales@softgel.com", "confidence_score": 0.95, "is_verified": True, "evidence_source_url": "https://softgelencapsulation.com/contact"}
        ],
        "locations": [],
        "products": [
            {"product_name": "Softgel Encapsulator", "category": "Machinery", "description": "High-speed machine", "evidence_source_url": "https://softgelencapsulation.com"}
        ],
        "crawled_pages": [
            {"url": "https://softgelencapsulation.com", "http_status": 200, "content_type": "text/html", "response_time_ms": 120, "page_title": "Home"}
        ],
        "created_at": "2026-11-12T05:33:29Z",
    }

    res = client.get(f"/api/exhibitors/{ex_id}/profile")
    assert res.status_code == 200
    data = res.json()
    assert data["id"] == prof_id
    assert data["completeness_score"] == 0.85
    assert len(data["technologies"]) == 1
    assert data["technologies"][0]["name"] == "WordPress"
    assert len(data["contacts"]) == 1
    assert data["contacts"][0]["raw_value"] == "sales@softgel.com"


# ============================================================================
# Single-Exhibitor Dispatch & Concurrency Guards Tests
# ============================================================================

def test_start_enrichment_dispatch_success(mock_service):
    """Verify POST /api/enrichments accepts single exhibitor and returns 202."""
    ex_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    mock_service.start_single_enrichment.return_value = {
        "job_id": job_id,
        "exhibitor_id": ex_id,
        "company_name": "Arbes Tools Pvt Ltd",
        "status": "PENDING",
        "message": "Enrichment dispatched successfully to background execution pool.",
    }

    res = client.post("/api/enrichments", json={"exhibitor_id": ex_id})
    assert res.status_code == 202
    data = res.json()
    assert data["job_id"] == job_id
    assert data["status"] == "PENDING"
    mock_service.start_single_enrichment.assert_called_once_with(ex_id)


def test_start_batch_enrichment_dispatch_success(mock_service):
    """Verify POST /api/enrichments/batch accepts scrape_job_id and dispatches batch."""
    job_id = str(uuid.uuid4())
    mock_service.start_batch_enrichment.return_value = {
        "dispatched_count": 50,
        "scrape_job_id": job_id,
        "message": "Successfully queued 50 exhibitors from this URL for crawling & enrichment.",
        "target_exhibitor_ids": [str(uuid.uuid4()) for _ in range(50)],
    }

    res = client.post("/api/enrichments/batch", json={"scrape_job_id": job_id, "status_filter": "UNPROCESSED"})
    assert res.status_code == 202
    data = res.json()
    assert data["dispatched_count"] == 50
    assert data["scrape_job_id"] == job_id
    mock_service.start_batch_enrichment.assert_called_once_with(
        scrape_job_id=job_id,
        exhibitor_ids=None,
        status_filter="UNPROCESSED",
        limit=500,
    )



def test_start_enrichment_duplicate_active_guard(mock_service):
    """Verify duplicate active job prevention returns existing job with status message."""
    ex_id = str(uuid.uuid4())
    existing_job_id = str(uuid.uuid4())
    mock_service.start_single_enrichment.return_value = {
        "job_id": existing_job_id,
        "exhibitor_id": ex_id,
        "company_name": "Arbes Tools Pvt Ltd",
        "status": "RUNNING",
        "message": "Enrichment already actively running or pending for this exhibitor.",
    }

    res = client.post("/api/enrichments", json={"exhibitor_id": ex_id})
    assert res.status_code == 202
    data = res.json()
    assert data["job_id"] == existing_job_id
    assert data["status"] == "RUNNING"
    assert "already actively running" in data["message"]


def test_start_enrichment_not_found(mock_service):
    """Verify 404 when dispatching against unknown exhibitor."""
    ex_id = str(uuid.uuid4())
    mock_service.start_single_enrichment.side_effect = ExhibitorNotFoundError(f"Exhibitor '{ex_id}' not found")

    res = client.post("/api/enrichments", json={"exhibitor_id": ex_id})
    assert res.status_code == 404
    assert f"Exhibitor '{ex_id}' not found" in res.json()["detail"]


def test_start_enrichment_missing_website(mock_service):
    """Verify 400 when exhibitor has no corporate website."""
    ex_id = str(uuid.uuid4())
    mock_service.start_single_enrichment.side_effect = ValueError("Exhibitor has no corporate website.")

    res = client.post("/api/enrichments", json={"exhibitor_id": ex_id})
    assert res.status_code == 400
    assert "no corporate website" in res.json()["detail"]


def test_get_enrichment_job_status(mock_service):
    """Verify GET /api/enrichments/{job_id} retrieves telemetry status."""
    job_id = str(uuid.uuid4())
    ex_id = str(uuid.uuid4())
    mock_service.get_enrichment_job.return_value = {
        "id": job_id,
        "exhibitor_id": ex_id,
        "company_name": "Arbes Tools Pvt Ltd",
        "status": "RUNNING",
        "target_url": "https://softgelencapsulation.com",
        "canonical_origin": "https://softgelencapsulation.com",
        "duration_seconds": 4.1,
        "error_summary": None,
        "pages_crawled": 3,
        "created_at": "2026-11-12T05:33:00Z",
        "finished_at": None,
    }

    res = client.get(f"/api/enrichments/{job_id}")
    assert res.status_code == 200
    data = res.json()
    assert data["id"] == job_id
    assert data["status"] == "RUNNING"
    assert data["pages_crawled"] == 3


def test_list_enrichment_jobs(mock_service):
    """Verify GET /api/enrichments returns paginated list of enrichment jobs."""
    job_id = str(uuid.uuid4())
    mock_service.get_enrichment_jobs_paginated.return_value = (
        [
            {
                "id": job_id,
                "exhibitor_id": str(uuid.uuid4()),
                "company_name": "Abhay Boilers & Projects Pvt Ltd",
                "status": "COMPLETED",
                "target_url": "https://abhayboilers.com",
                "canonical_origin": "https://abhayboilers.com",
                "duration_seconds": 34.36,
                "error_summary": None,
                "pages_crawled": 5,
                "created_at": "2026-11-25T10:00:00Z",
                "finished_at": "2026-11-25T10:00:34Z",
            }
        ],
        1,
    )

    res = client.get("/api/enrichments?page=1&page_size=20")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    assert data["items"][0]["id"] == job_id
    assert data["items"][0]["status"] == "COMPLETED"


def test_get_technology_catalog(mock_service):
    """Verify GET /api/technologies/catalog returns categories."""
    mock_service.get_technology_catalog.return_value = [
        {
            "category": "CMS & Web Frameworks",
            "count": 2,
            "technologies": [
                {"name": "WordPress", "category": "CMS & Web Frameworks", "sites_count": 10, "confidence": 0.95},
                {"name": "React", "category": "CMS & Web Frameworks", "sites_count": 8, "confidence": 0.92},
            ],
        }
    ]

    res = client.get("/api/technologies/catalog")
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    assert data[0]["category"] == "CMS & Web Frameworks"
    assert len(data[0]["technologies"]) == 2


def test_get_recipes(mock_service):
    """Verify GET /api/recipes returns pre-configured templates."""
    mock_service.get_recipes.return_value = [
        {
            "id": "recipe-exhibitor-directory",
            "name": "Exhibitor & Booth Directory Scraper",
            "category": "Exhibitions & Events",
            "description": "Extracts company names, booth numbers, etc.",
            "icon": "building",
            "sample_url": "https://example.com",
            "selectors": [],
        }
    ]

    res = client.get("/api/recipes")
    assert res.status_code == 200
    data = res.json()
    assert len(data) >= 1
    assert data[0]["id"] == "recipe-exhibitor-directory"


def test_analyze_url_success(mock_service):
    """Verify POST /api/analyze-url executes ad-hoc analysis."""
    mock_service.analyze_url.return_value = {
        "target_url": "https://example.com",
        "canonical_origin": "https://example.com",
        "company_name": "Example Corp",
        "status": "COMPLETED",
        "parser_used": "scrapling",
        "execution_time_seconds": 1.25,
        "completeness_score": 0.85,
        "confidence_score": 0.90,
        "metadata": {"declared_name": "Example Corp"},
        "technologies": [{"name": "Nginx", "category": "Web Servers", "confidence_score": 0.95}],
        "contacts": [{"contact_type": "EMAIL", "raw_value": "info@example.com", "confidence_score": 0.95}],
        "locations": [{"raw_address": "123 Main St", "city": "Springfield", "confidence_score": 0.85}],
        "products": [{"product_name": "Widget A", "offering_type": "PRODUCT", "confidence_score": 0.90}],
        "message": "Extracted in 1.25s",
        "error": None,
    }

    res = client.post("/api/analyze-url", json={"target_url": "https://example.com", "parser": "scrapling"})
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "COMPLETED"
    assert data["parser_used"] == "scrapling"
    assert len(data["technologies"]) == 1
    assert len(data["contacts"]) == 1


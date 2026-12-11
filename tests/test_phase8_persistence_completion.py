"""
tests/test_phase8_persistence_completion.py
Phase 8 verification tests:
- email_category -> ContactItem.sub_type mapping & persistence
- extracted people deduplication, missing-field safety, & business_overview persistence
- js_rendering_suspected & js_shell_indicators persistence & backward compatibility
- DashboardService & Dossier API/UI exposure
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import pathlib
import uuid
from unittest.mock import MagicMock

from starlette.testclient import TestClient

from app.api.app import app
from app.api.service import DashboardService
from app.config import DatabaseSettings
from app.db.contracts import JobFencingToken
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.models import (
    EvidenceTuple,
    ExtractedContactPerson,
    ExtractionMethod,
    PageArtifact,
)
from app.intelligence.orchestrator import IntelPersistenceCoordinator
from app.intelligence.pipeline import BusinessProfilePipeline

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_orchestrator_maps_email_category_people_and_js_flag():
    """Verify _build_finalization_request maps email_category, deduplicated people, and js_rendering_suspected."""
    art = PageArtifact(
        requested_url="https://acme.example.com/contact",
        final_url="https://acme.example.com/contact",
        http_status=200,
        crawl_depth=0,
        page_type="contact",
        content_hash="h1",
        title="Acme Corp | Contact",
        clean_body_text="Acme Corp manufactures surgical equipment in Mumbai India.",
        anchor_links=[
            ("mailto:sales@acme.example.com", "Sales"),
            ("mailto:support@acme.example.com", "Support"),
            ("mailto:info@acme.example.com", "General"),
        ],
        json_ld_blocks=[
            {"@type": "Person", "name": "Priya Nair", "jobTitle": "VP Sales", "email": "priya@acme.example.com"},
            {"@type": "Person", "name": "Priya Nair", "jobTitle": "VP Sales", "email": "priya@acme.example.com"},
            {"@type": "Person", "name": "Rohan Mehta"},  # missing jobTitle & email -> still preserved
        ],
    )
    result = BusinessProfilePipeline.run_from_artifacts([art], "Acme Corp", "https://acme.example.com")
    # Inject an incomplete person record to ensure orchestrator skips empty names safely
    result.contacts.people.append(
        ExtractedContactPerson(name="  ", evidence=[EvidenceTuple(source_url="https://acme.example.com", supporting_text="x", extraction_method=ExtractionMethod.STRUCTURED_JSON_LD, heuristic_score=0.5, is_directly_observed=True)])
    )

    coord = IntelPersistenceCoordinator(repository_writer=MagicMock())
    token = JobFencingToken(
        job_id=str(uuid.uuid4()),
        exhibitor_id=str(uuid.uuid4()),
        worker_id="w1",
        lease_token="lt1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        request_sequence=1,
        canonical_origin="https://acme.example.com",
    )
    fin_req = coord._build_finalization_request(
        job_token=token,
        result=result,
        final_website_url="https://acme.example.com/contact",
        artifacts=[art],
        js_rendering_suspected=True,
        js_shell_indicators=["empty_spa_root_container"],
    )

    email_subtypes = {c.contact_value: c.sub_type for c in (fin_req.contacts or []) if c.contact_type == "EMAIL"}
    assert email_subtypes["sales@acme.example.com"] == "sales"
    assert email_subtypes["support@acme.example.com"] == "support"
    assert email_subtypes["info@acme.example.com"] == "general"

    assert len(fin_req.people) == 2
    assert fin_req.people[0]["name"] == "Priya Nair"
    assert fin_req.people[0]["job_title"] == "VP Sales"
    assert fin_req.people[1]["name"] == "Rohan Mehta"
    assert fin_req.people[1]["job_title"] is None

    assert fin_req.js_rendering_suspected is True
    assert fin_req.js_shell_indicators == ["empty_spa_root_container"]


def test_repository_read_backward_compatible_with_older_profiles():
    """Verify get_company_profile returns safe defaults when older profiles lack Phase 8 keys."""
    fake_cur = MagicMock()
    fake_cur.fetchone.return_value = {
        "id": str(uuid.uuid4()),
        "exhibitor_id": str(uuid.uuid4()),
        "job_id": str(uuid.uuid4()),
        "company_name": "Legacy Corp",
        "version_number": 1,
        "is_latest": True,
        "canonical_origin": "https://legacy.example.com",
        "final_website_url": "https://legacy.example.com",
        "request_sequence": 1,
        "declared_name": "Legacy Corp",
        "legal_name": None,
        "geographic_scope": "India",
        "completeness_score": 0.8,
        "confidence_score": 0.9,
        "created_at": datetime.now(timezone.utc),
        "business_overview": {"summary_250": "Old overview"},
    }
    fake_cur.fetchall.return_value = []
    fake_conn = MagicMock()
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur

    @contextmanager
    def _conn_ctx(_role):
        yield fake_conn

    fake_db = MagicMock()
    fake_db.connection.side_effect = _conn_ctx
    writer = IntelRepositoryWriter(db_manager=fake_db, settings=DatabaseSettings(enabled=True))
    prof = writer.get_company_profile(str(uuid.uuid4()))

    assert prof["people"] == []
    assert prof["js_rendering_suspected"] is False
    assert prof["js_shell_indicators"] == []
    assert prof["summary_250"] == "Old overview"


def test_dashboard_service_and_ui_expose_phase8_fields():
    """Verify DashboardService.get_company_profile and app.js expose sub_type, people, and js_rendering_suspected."""
    eid = str(uuid.uuid4())
    pid = str(uuid.uuid4())
    jid = str(uuid.uuid4())
    fake_cur = MagicMock()
    fake_cur.fetchone.side_effect = [
        # 1. Agent 1 exhibitor
        {
            "exhibitor_id": eid,
            "company_name": "Acme Corp",
            "source_website": "https://acme.example.com",
            "source_category": None,
            "source_address": None,
            "source_city": "Mumbai",
            "source_state": "MH",
            "source_country": "India",
            "source_phone": None,
            "source_email": None,
            "source_description": None,
            "source_booth": None,
            "source_hall": None,
            "source_products": None,
        },
        # 2. company_profiles row
        {
            "id": pid,
            "exhibitor_id": eid,
            "job_id": jid,
            "company_name": "Acme Corp",
            "canonical_origin": "https://acme.example.com",
            "final_website_url": "https://acme.example.com",
            "declared_name": "Acme Corp",
            "legal_name": "Acme Corp",
            "geographic_scope": "India",
            "completeness_score": 0.85,
            "confidence_score": 0.9,
            "business_overview": json.dumps({
                "summary_250": "Overview",
                "people": [{"name": "Priya Nair", "job_title": "VP Sales", "email": "priya@acme.example.com"}],
                "js_rendering_suspected": True,
                "js_shell_indicators": ["empty_spa_root_container"],
            }),
            "created_at": datetime.now(timezone.utc),
        },
    ]
    fake_cur.fetchall.side_effect = [
        [],  # technologies
        [{"id": "1", "contact_type": "EMAIL", "raw_value": "sales@acme.example.com", "sub_type": "sales", "confidence_score": 0.9, "is_verified": True}],  # contacts
        [],  # locations
        [],  # products
        [],  # industries
        [],  # crawled_pages
    ]
    fake_conn = MagicMock()
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur

    @contextmanager
    def _conn_ctx(_role):
        yield fake_conn

    fake_db = MagicMock()
    fake_db.connection.side_effect = _conn_ctx
    svc = DashboardService(db_manager=fake_db)
    prof = svc.get_company_profile(eid)

    assert prof["js_rendering_suspected"] is True
    assert prof["js_shell_indicators"] == ["empty_spa_root_container"]
    assert len(prof["people"]) == 1
    assert prof["people"][0]["name"] == "Priya Nair"
    assert prof["contacts"][0]["sub_type"] == "sales"

    js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "c.sub_type" in js
    assert "profile.people" in js
    assert "profile.js_rendering_suspected" in js

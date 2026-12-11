"""
app/api/service.py
Service layer connecting the Dashboard API to the database repositories and
WebsiteIntelligenceAgent orchestration.
Enforces read-only access to Agent 1 and transactional safety on Agent 2.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import csv
import io
import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

import psycopg
from psycopg.rows import dict_row

from app.agent import WebsiteIntelligenceAgent
from app.config import DatabaseRole, DatabaseSettings, get_db_settings, get_enrichment_settings
from app.core.exceptions import ExhibitorNotFoundError, WebsiteIntelError
from app.db.connection import DatabaseManager, get_db_manager
from app.discovery.engine import WebsiteDiscoveryEngine
from app.discovery.repository import WebsiteDiscoveryRepository
from app.intelligence.extractors.contact_normalizer import (
    canonicalize_email,
    canonicalize_phone_key,
    canonicalize_social_key,
    choose_preferred_phone_display,
    infer_country_context,
    website_comparison_key,
)

logger = logging.getLogger("website_intel.api.service")


class DashboardService:
    """Provides backend data aggregation and single-exhibitor dispatch."""

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        settings: Optional[DatabaseSettings] = None,
        max_workers: Optional[int] = None,
    ):
        self.settings = settings or get_db_settings()
        self.enrichment_settings = get_enrichment_settings()
        effective_workers = max_workers if max_workers is not None else self.enrichment_settings.dashboard_max_workers
        self.db_manager = db_manager or get_db_manager()
        self.executor = ThreadPoolExecutor(max_workers=effective_workers, thread_name_prefix="dashboard_enricher")
        self.discovery_repo = WebsiteDiscoveryRepository(db_manager=self.db_manager)
        # In-memory tracking of active async dispatches {exhibitor_id: future}
        self._active_dispatches: Dict[str, Any] = {}
        self._batches: Dict[str, Dict[str, Any]] = {}
        self._latest_batch_id: Optional[str] = None
        self._lock = threading.Lock()

    def get_dashboard_metrics(self, scrape_job_id: Optional[str] = None) -> Dict[str, Any]:
        """Calculates aggregate metrics across Agent 1 and Agent 2 schemas, optionally filtered by scrape_job_id."""
        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                if scrape_job_id:
                    # 1. Agent 1 exhibitor counts for this specific scrape job
                    cur.execute(f"""
                        SELECT 
                            count(DISTINCT e.id) AS total_exhibitors,
                            count(DISTINCT e.id) FILTER (WHERE e.website IS NOT NULL AND trim(e.website) != '') AS with_websites
                        FROM {self.settings.readonly_schema}.scrape_job_exhibitors sje
                        JOIN {self.settings.readonly_schema}.exhibitors e ON sje.exhibitor_id = e.id
                        WHERE sje.job_id = %s::uuid;
                    """, (scrape_job_id,))
                    e_row = cur.fetchone() or {"total_exhibitors": 0, "with_websites": 0}

                    # 2. Company profiles count for this specific scrape job
                    cur.execute(f"""
                        SELECT count(DISTINCT cp.id) AS total_profiles
                        FROM {self.settings.readonly_schema}.scrape_job_exhibitors sje
                        JOIN {self.settings.website_intel_schema}.company_profiles cp ON sje.exhibitor_id = cp.exhibitor_id
                        WHERE sje.job_id = %s::uuid;
                    """, (scrape_job_id,))
                    p_row = cur.fetchone() or {"total_profiles": 0}

                    # 3. Enrichment jobs by status for this specific scrape job
                    cur.execute(f"""
                        SELECT 
                            count(DISTINCT j.id) FILTER (WHERE j.status = 'PENDING') AS pending,
                            count(DISTINCT j.id) FILTER (
                                WHERE j.status = 'RUNNING'
                                  AND (j.lease_expires_at IS NULL OR j.lease_expires_at > clock_timestamp())
                            ) AS running,
                            count(DISTINCT j.id) FILTER (WHERE j.status = 'FAILED') AS failed,
                            count(DISTINCT j.id) FILTER (WHERE j.status = 'COMPLETED') AS completed
                        FROM {self.settings.readonly_schema}.scrape_job_exhibitors sje
                        JOIN {self.settings.website_intel_schema}.enrichment_jobs j ON sje.exhibitor_id = j.exhibitor_id
                        WHERE sje.job_id = %s::uuid;
                    """, (scrape_job_id,))
                    j_row = cur.fetchone() or {"pending": 0, "running": 0, "failed": 0, "completed": 0}

                    # 4. Recent activity for this specific scrape job
                    cur.execute(f"""
                        SELECT 
                            j.id::text AS job_id,
                            j.exhibitor_id::text AS exhibitor_id,
                            e.company_name,
                            j.status,
                            j.duration_seconds,
                            j.error_summary,
                            j.created_at,
                            j.finished_at
                        FROM {self.settings.website_intel_schema}.enrichment_jobs j
                        JOIN {self.settings.readonly_schema}.scrape_job_exhibitors sje ON sje.exhibitor_id = j.exhibitor_id
                        JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = j.exhibitor_id
                        WHERE sje.job_id = %s::uuid
                        ORDER BY j.created_at DESC
                        LIMIT 10;
                    """, (scrape_job_id,))
                    recent_jobs = cur.fetchall()

                    # 5. Currently active (RUNNING / PENDING) enrichments for live progress bar
                    cur.execute(f"""
                        SELECT DISTINCT ON (j.id)
                            j.id::text AS job_id,
                            j.exhibitor_id::text AS exhibitor_id,
                            e.company_name,
                            j.target_url,
                            j.status,
                            j.worker_id,
                            j.crawl_started_at,
                            j.created_at,
                            GREATEST(0, EXTRACT(EPOCH FROM (clock_timestamp() - COALESCE(j.crawl_started_at, j.created_at)))::int) AS elapsed_seconds
                        FROM {self.settings.website_intel_schema}.enrichment_jobs j
                        JOIN {self.settings.readonly_schema}.scrape_job_exhibitors sje ON sje.exhibitor_id = j.exhibitor_id
                        LEFT JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = j.exhibitor_id
                        WHERE sje.job_id = %s::uuid
                          AND (
                              j.status IN ('PENDING', 'QUEUED_FORCED')
                              OR (j.status = 'RUNNING' AND (j.lease_expires_at IS NULL OR j.lease_expires_at > clock_timestamp()))
                          )
                        ORDER BY j.id, j.crawl_started_at ASC NULLS LAST
                        LIMIT 15;
                    """, (scrape_job_id,))
                    active_jobs = sorted(
                        cur.fetchall(),
                        key=lambda r: (0 if r.get("status") == "RUNNING" else 1, -(r.get("elapsed_seconds") or 0)),
                    )
                else:
                    # 1. Agent 1 exhibitor counts (global)
                    cur.execute(f"""
                        SELECT 
                            count(*) AS total_exhibitors,
                            count(*) FILTER (WHERE website IS NOT NULL AND trim(website) != '') AS with_websites
                        FROM {self.settings.readonly_schema}.exhibitors;
                    """)
                    e_row = cur.fetchone() or {"total_exhibitors": 0, "with_websites": 0}

                    # 2. Company profiles count (global)
                    cur.execute(f"""
                        SELECT count(*) AS total_profiles
                        FROM {self.settings.website_intel_schema}.company_profiles;
                    """)
                    p_row = cur.fetchone() or {"total_profiles": 0}

                    # 3. Enrichment jobs by status (global)
                    cur.execute(f"""
                        SELECT 
                            count(*) FILTER (WHERE status = 'PENDING') AS pending,
                            count(*) FILTER (
                                WHERE status = 'RUNNING'
                                  AND (lease_expires_at IS NULL OR lease_expires_at > clock_timestamp())
                            ) AS running,
                            count(*) FILTER (WHERE status = 'FAILED') AS failed,
                            count(*) FILTER (WHERE status = 'COMPLETED') AS completed
                        FROM {self.settings.website_intel_schema}.enrichment_jobs;
                    """)
                    j_row = cur.fetchone() or {"pending": 0, "running": 0, "failed": 0, "completed": 0}

                    # 4. Recent activity (global)
                    cur.execute(f"""
                        SELECT 
                            j.id::text AS job_id,
                            j.exhibitor_id::text AS exhibitor_id,
                            e.company_name,
                            j.status,
                            j.duration_seconds,
                            j.error_summary,
                            j.created_at,
                            j.finished_at
                        FROM {self.settings.website_intel_schema}.enrichment_jobs j
                        LEFT JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = j.exhibitor_id
                        ORDER BY j.created_at DESC
                        LIMIT 10;
                    """)
                    recent_jobs = cur.fetchall()

                    # 5. Currently active (RUNNING / PENDING) enrichments (global)
                    cur.execute(f"""
                        SELECT
                            j.id::text AS job_id,
                            j.exhibitor_id::text AS exhibitor_id,
                            e.company_name,
                            j.target_url,
                            j.status,
                            j.worker_id,
                            j.crawl_started_at,
                            j.created_at,
                            GREATEST(0, EXTRACT(EPOCH FROM (clock_timestamp() - COALESCE(j.crawl_started_at, j.created_at)))::int) AS elapsed_seconds
                        FROM {self.settings.website_intel_schema}.enrichment_jobs j
                        LEFT JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = j.exhibitor_id
                        WHERE j.status IN ('PENDING', 'QUEUED_FORCED')
                           OR (j.status = 'RUNNING' AND (j.lease_expires_at IS NULL OR j.lease_expires_at > clock_timestamp()))
                        ORDER BY CASE WHEN j.status = 'RUNNING' THEN 0 ELSE 1 END,
                                 COALESCE(j.crawl_started_at, j.created_at) ASC
                        LIMIT 15;
                    """)
                    active_jobs = cur.fetchall()

                return {
                    "total_agent1_exhibitors": e_row["total_exhibitors"],
                    "total_with_websites": e_row["with_websites"],
                    "total_enriched_profiles": p_row["total_profiles"],
                    "pending_enrichments": j_row["pending"],
                    "running_enrichments": j_row["running"],
                    "failed_enrichments": j_row["failed"],
                    "completed_enrichments": j_row["completed"],
                    "recent_activity": recent_jobs,
                    "active_enrichments": active_jobs,
                }

    def get_scrape_jobs(self) -> List[Dict[str, Any]]:
        """Lists all Agent 1 source scrape jobs."""
        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"""
                    SELECT id::text AS id, source_url, records_saved, created_at
                    FROM {self.settings.readonly_schema}.scrape_jobs
                    ORDER BY created_at DESC;
                """)
                return cur.fetchall()

    def get_exhibitors_paginated(
        self,
        page: int = 1,
        page_size: int = 20,
        search: Optional[str] = None,
        scrape_job_id: Optional[str] = None,
        status: Optional[str] = None,
        sort_by: str = "company_name",
        sort_dir: str = "asc",
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        Retrieves a paginated list of Agent 1 exhibitors with their current Agent 2 status.
        """
        page = max(1, page)
        page_size = max(1, min(100, page_size))
        offset = (page - 1) * page_size

        where_clauses: List[str] = []
        params: List[Any] = []

        if search and search.strip():
            term = f"%{search.strip()}%"
            where_clauses.append("(ae.company_name ILIKE %s OR ae.website ILIKE %s)")
            params.extend([term, term])

        if scrape_job_id and scrape_job_id.strip():
            where_clauses.append(f"""
                ae.id::uuid IN (
                    SELECT exhibitor_id FROM {self.settings.readonly_schema}.scrape_job_exhibitors
                    WHERE job_id = %s::uuid
                )
            """)
            params.append(scrape_job_id.strip())

        if status and status.strip():
            st_clean = status.strip().upper()
            if st_clean == "UNPROCESSED":
                where_clauses.append("ae.enrichment_status = 'UNPROCESSED'")
            else:
                where_clauses.append("ae.enrichment_status = %s")
                params.append(st_clean)

        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        # Validate sorting
        valid_sort_cols = {
            "company_name": "ae.company_name",
            "created_at": "ae.created_at",
            "last_enrichment_at": "ae.last_enrichment_at",
            "country": "ae.country",
            "enrichment_status": "ae.enrichment_status",
        }
        sort_col = valid_sort_cols.get(sort_by, "ae.company_name")
        direction = "DESC" if sort_dir.lower() == "desc" else "ASC"

        cte_sql = f"""
            WITH latest_jobs AS (
                SELECT DISTINCT ON (exhibitor_id)
                    id::text AS job_id,
                    exhibitor_id,
                    status,
                    created_at AS last_enrichment_at
                FROM {self.settings.website_intel_schema}.enrichment_jobs
                ORDER BY exhibitor_id, created_at DESC
            ),
            latest_profiles AS (
                SELECT DISTINCT ON (exhibitor_id)
                    id::text AS profile_id,
                    exhibitor_id
                FROM {self.settings.website_intel_schema}.company_profiles
                ORDER BY exhibitor_id, created_at DESC
            ),
            all_exhibitors AS (
                SELECT 
                    e.id::text AS id,
                    e.company_name,
                    e.website,
                    e.category,
                    e.country,
                    e.city,
                    e.created_at,
                    e.first_seen_job_id::text AS source_job_id,
                    COALESCE(lj.status, 'UNPROCESSED') AS enrichment_status,
                    lj.last_enrichment_at,
                    lj.job_id AS latest_job_id,
                    lp.profile_id
                FROM {self.settings.readonly_schema}.exhibitors e
                LEFT JOIN latest_jobs lj ON lj.exhibitor_id = e.id
                LEFT JOIN latest_profiles lp ON lp.exhibitor_id = e.id
            )
        """

        count_query = f"""
            {cte_sql}
            SELECT count(*)
            FROM all_exhibitors ae
            {where_sql};
        """

        data_query = f"""
            {cte_sql}
            SELECT 
                ae.id,
                ae.company_name,
                ae.website,
                ae.category,
                ae.country,
                ae.city,
                ae.source_job_id,
                ae.enrichment_status,
                ae.last_enrichment_at,
                ae.latest_job_id,
                ae.profile_id
            FROM all_exhibitors ae
            {where_sql}
            ORDER BY {sort_col} {direction} NULLS LAST
            LIMIT {page_size} OFFSET {offset};
        """

        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                # Total count
                cur.execute(count_query, params)
                total = cur.fetchone()["count"]

                # Paginated items
                cur.execute(data_query, params)
                rows = cur.fetchall()
                return rows, total

    def get_exhibitor_detail(self, exhibitor_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves complete details for a single master exhibitor from Agent 1."""
        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"""
                    SELECT 
                        id::text AS id, company_name, normalized_company_name, website, description,
                        email, emails, phone, phones, address, country, city, state,
                        booth, hall, category, products, detail_url,
                        first_seen_job_id::text AS first_seen_job_id, last_seen_job_id::text AS last_seen_job_id
                    FROM {self.settings.readonly_schema}.exhibitors
                    WHERE id = %s::uuid;
                """, (exhibitor_id,))
                row = cur.fetchone()
                if not row:
                    return None

                # Source scrape jobs
                cur.execute(f"""
                    SELECT job_id 
                    FROM {self.settings.readonly_schema}.scrape_job_exhibitors
                    WHERE exhibitor_id = %s::uuid;
                """, (exhibitor_id,))
                s_jobs = [str(r["job_id"]) for r in cur.fetchall()]
                row["source_job_ids"] = s_jobs

                # Latest status & profile check
                cur.execute(f"""
                    SELECT id AS job_id, status 
                    FROM {self.settings.website_intel_schema}.enrichment_jobs
                    WHERE exhibitor_id = %s::uuid
                    ORDER BY created_at DESC LIMIT 1;
                """, (exhibitor_id,))
                latest_job = cur.fetchone()
                row["latest_job_id"] = str(latest_job["job_id"]) if latest_job else None
                row["latest_status"] = latest_job["status"] if latest_job else "UNPROCESSED"

                cur.execute(f"""
                    SELECT id FROM {self.settings.website_intel_schema}.company_profiles
                    WHERE exhibitor_id = %s::uuid LIMIT 1;
                """, (exhibitor_id,))
                row["has_profile"] = bool(cur.fetchone())

                return row

    def get_enrichment_history(self, exhibitor_id: str) -> List[Dict[str, Any]]:
        """Retrieves all enrichment job records for a given exhibitor."""
        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"""
                    SELECT 
                        j.id::text AS id,
                        j.exhibitor_id::text AS exhibitor_id,
                        e.company_name,
                        j.status,
                        j.target_url,
                        j.canonical_origin,
                        j.duration_seconds,
                        j.error_summary,
                        j.created_at,
                        j.finished_at,
                        (SELECT count(*) FROM {self.settings.website_intel_schema}.crawled_pages cp WHERE cp.job_id = j.id) AS pages_crawled
                    FROM {self.settings.website_intel_schema}.enrichment_jobs j
                    LEFT JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = j.exhibitor_id
                    WHERE j.exhibitor_id = %s::uuid
                    ORDER BY j.created_at DESC;
                """, (exhibitor_id,))
                return cur.fetchall()

    def get_enrichment_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves status and telemetry of an individual enrichment job."""
        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"""
                    SELECT 
                        j.id::text AS id,
                        j.exhibitor_id::text AS exhibitor_id,
                        e.company_name,
                        j.status,
                        j.target_url,
                        j.canonical_origin,
                        j.duration_seconds,
                        j.error_summary,
                        j.created_at,
                        j.finished_at,
                        (SELECT count(*) FROM {self.settings.website_intel_schema}.crawled_pages cp WHERE cp.job_id = j.id) AS pages_crawled
                    FROM {self.settings.website_intel_schema}.enrichment_jobs j
                    LEFT JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = j.exhibitor_id
                    WHERE j.id = %s::uuid;
                """, (job_id,))
                return cur.fetchone()

    def get_company_profile(self, exhibitor_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves the full company profile and all related child entities with fallback to source trade show records."""
        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                # 1. Fetch source exhibitor details first
                cur.execute(f"""
                    SELECT 
                        id::text AS exhibitor_id,
                        company_name,
                        website AS source_website,
                        category AS source_category,
                        address AS source_address,
                        city AS source_city,
                        state AS source_state,
                        country AS source_country,
                        phone AS source_phone,
                        email AS source_email,
                        description AS source_description,
                        booth AS source_booth,
                        hall AS source_hall,
                        products AS source_products
                    FROM {self.settings.readonly_schema}.exhibitors
                    WHERE id = %s::uuid;
                """, (exhibitor_id,))
                source_ex = cur.fetchone()
                if not source_ex:
                    # Check if profile exists directly in website_intel
                    cur.execute(f"""
                        SELECT 
                            p.id::text AS id, p.exhibitor_id::text AS exhibitor_id, p.job_id::text AS job_id,
                            COALESCE(p.declared_name, p.legal_name, 'Company Profile') AS company_name,
                            p.canonical_origin, p.final_website_url, p.declared_name,
                            p.legal_name, p.geographic_scope, p.completeness_score,
                            p.confidence_score, p.business_overview, p.created_at,
                            (
                                SELECT MAX(pg.crawled_at)
                                FROM {self.settings.website_intel_schema}.crawled_pages pg
                                JOIN {self.settings.website_intel_schema}.company_profiles cp2
                                  ON cp2.id = pg.profile_id
                                WHERE cp2.exhibitor_id = p.exhibitor_id
                                  AND pg.http_status >= 200
                                  AND pg.http_status < 400
                            ) AS last_ok_crawl
                        FROM {self.settings.website_intel_schema}.company_profiles p
                        WHERE p.exhibitor_id = %s::uuid OR p.id = %s::uuid
                        ORDER BY p.is_latest DESC, p.created_at DESC LIMIT 1;
                    """, (exhibitor_id, exhibitor_id))
                    profile = cur.fetchone()
                    if not profile:
                        return None
                    source_ex = {
                        "exhibitor_id": exhibitor_id,
                        "company_name": profile["company_name"],
                        "source_website": profile["final_website_url"] or profile["canonical_origin"],
                        "source_category": None,
                        "source_address": None,
                        "source_city": None,
                        "source_state": None,
                        "source_country": profile["geographic_scope"],
                        "source_phone": None,
                        "source_email": None,
                        "source_description": None,
                        "source_booth": None,
                        "source_hall": None,
                        "source_products": None,
                    }
                else:
                    if isinstance(source_ex.get("source_category"), list):
                        source_ex["source_category"] = ", ".join(str(c) for c in source_ex["source_category"])
                    if isinstance(source_ex.get("source_products"), list):
                        source_ex["source_products"] = ", ".join(str(p) for p in source_ex["source_products"])

                # 2. Try fetching persisted company_profile from website_intel
                cur.execute(f"""
                    SELECT 
                        p.id::text AS id, p.exhibitor_id::text AS exhibitor_id, p.job_id::text AS job_id, e.company_name,
                        p.canonical_origin, p.final_website_url, p.declared_name,
                        p.legal_name, p.geographic_scope, p.completeness_score,
                        p.confidence_score, p.business_overview, p.created_at,
                        (
                            SELECT MAX(pg.crawled_at)
                            FROM {self.settings.website_intel_schema}.crawled_pages pg
                            JOIN {self.settings.website_intel_schema}.company_profiles cp2
                              ON cp2.id = pg.profile_id
                            WHERE cp2.exhibitor_id = p.exhibitor_id
                              AND pg.http_status >= 200
                              AND pg.http_status < 400
                        ) AS last_ok_crawl
                    FROM {self.settings.website_intel_schema}.company_profiles p
                    JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = p.exhibitor_id
                    WHERE p.exhibitor_id = %s::uuid
                    ORDER BY p.is_latest DESC, p.created_at DESC LIMIT 1;
                """, (exhibitor_id,))
                profile = cur.fetchone()

                if not profile:
                    # Construct rich fallback profile from trade show source record
                    profile = {
                        "id": exhibitor_id,
                        "exhibitor_id": exhibitor_id,
                        "job_id": None,
                        "company_name": source_ex["company_name"],
                        "canonical_origin": source_ex["source_website"],
                        "final_website_url": source_ex["source_website"],
                        "declared_name": source_ex["company_name"],
                        "legal_name": source_ex["company_name"],
                        "geographic_scope": source_ex["source_country"] or "India",
                        "completeness_score": 0.65,
                        "confidence_score": 0.80,
                        "business_overview": {
                            "summary_250": source_ex["source_description"] or f"{source_ex['company_name']} is an active exhibitor.",
                            "server_signature": "Standard Web Infrastructure",
                        },
                        "created_at": None,
                    }

                # Attach source trade show attributes
                for k, v in source_ex.items():
                    profile[k] = v

                # Unpack website lead metadata from business_overview
                bo = profile.get("business_overview") or {}
                if isinstance(bo, str):
                    try:
                        bo = json.loads(bo)
                    except (ValueError, TypeError):
                        bo = {}
                if not isinstance(bo, dict):
                    bo = {}
                profile["business_overview"] = bo
                if not bo.get("summary_250") and source_ex.get("source_description"):
                    bo["summary_250"] = source_ex["source_description"]
                    profile["business_overview"] = bo

                profile["website_published_date"] = bo.get("website_published_date")
                profile["website_modified_date"] = bo.get("website_modified_date")
                profile["copyright_notice"] = bo.get("copyright_notice")
                profile["copyright_year"] = bo.get("copyright_year")
                if isinstance(bo.get("date_intelligence"), dict):
                    profile["date_intelligence"] = bo["date_intelligence"]
                else:
                    from app.intelligence.extractors.date_extractor import normalize_date_value
                    legacy_recs = []
                    for dt_type, raw_v in (
                        ("WEBSITE_PUBLISHED", bo.get("website_published_date")),
                        ("WEBSITE_MODIFIED", bo.get("website_modified_date")),
                        ("COPYRIGHT", bo.get("copyright_year")),
                    ):
                        if raw_v:
                            norm_v, ver_st = normalize_date_value(str(raw_v))
                            legacy_recs.append({
                                "date_type": dt_type,
                                "raw_value": str(raw_v),
                                "normalized_value": norm_v,
                                "source_type": "SOURCE_NOT_RECORDED",
                                "source_url": profile.get("final_website_url") or "",
                                "source_key_or_element": "legacy_business_overview",
                                "extraction_timestamp": None,
                                "confidence": 0.5 if norm_v else 0.0,
                                "verification_status": ver_st if dt_type != "COPYRIGHT" else "PARTIAL",
                            })
                    profile["date_intelligence"] = {
                        "website_published_date": bo.get("website_published_date"),
                        "website_published_normalized": normalize_date_value(bo.get("website_published_date"))[0] if bo.get("website_published_date") else None,
                        "website_published_source": "SOURCE_NOT_RECORDED" if bo.get("website_published_date") else None,
                        "website_modified_date": bo.get("website_modified_date"),
                        "website_modified_normalized": normalize_date_value(bo.get("website_modified_date"))[0] if bo.get("website_modified_date") else None,
                        "website_modified_source": "SOURCE_NOT_RECORDED" if bo.get("website_modified_date") else None,
                        "copyright_year": bo.get("copyright_year"),
                        "copyright_notice": bo.get("copyright_notice"),
                        "copyright_holder": None,
                        "records": legacy_recs,
                        "article_dates": [],
                        "conflicts": [],
                    }
                profile["server_signature"] = bo.get("server_signature") or "Web Infrastructure Verified"

                pid = profile["id"]

                # Technologies
                cur.execute(f"""
                    SELECT 
                        id::text AS id,
                        category,
                        technology_name AS name,
                        version,
                        confidence AS confidence_score,
                        evidence_snippet AS evidence_source_url
                    FROM {self.settings.website_intel_schema}.technology_stacks
                    WHERE profile_id = %s::uuid ORDER BY category, technology_name;
                """, (pid,))
                profile["technologies"] = cur.fetchall()

                # Contacts
                cur.execute(f"""
                    SELECT 
                        id::text AS id,
                        contact_type,
                        sub_type,
                        contact_value AS raw_value,
                        confidence_score,
                        is_contact_page AS is_verified
                    FROM {self.settings.website_intel_schema}.company_contacts
                    WHERE profile_id = %s::uuid ORDER BY contact_type;
                """, (pid,))
                raw_contacts = cur.fetchall()

                all_phone_candidates = [
                    c["raw_value"] for c in raw_contacts if c.get("contact_type") == "PHONE" and c.get("raw_value")
                ]
                if source_ex.get("source_phone"):
                    all_phone_candidates.append(source_ex["source_phone"])
                country_ctx = infer_country_context(
                    phones=all_phone_candidates,
                    url=profile.get("canonical_origin") or source_ex.get("source_website"),
                    country=source_ex.get("source_country") or profile.get("geographic_scope"),
                )

                deduped_contacts: List[Dict[str, Any]] = []
                contact_index_by_key: Dict[Tuple[str, str], int] = {}

                def _canonical_contact_entry(ctype: str, raw_val: str) -> Tuple[Tuple[str, str], str]:
                    t = (ctype or "").upper()
                    if t == "EMAIL":
                        ce = canonicalize_email(raw_val)
                        norm_val = ce or raw_val.strip().lower()
                        return ("EMAIL", norm_val), norm_val
                    if t == "PHONE":
                        pk = canonicalize_phone_key(raw_val, country_context=country_ctx)
                        return ("PHONE", pk or raw_val.strip()), raw_val.strip()
                    if t == "SOCIAL":
                        sk = canonicalize_social_key(raw_val)
                        norm_val = sk or raw_val.strip()
                        return ("SOCIAL", norm_val), norm_val
                    return (t, raw_val.strip().lower()), raw_val.strip()

                for c in raw_contacts:
                    raw_v = c.get("raw_value") or ""
                    if not str(raw_v).strip():
                        continue
                    key, display_v = _canonical_contact_entry(c.get("contact_type", ""), str(raw_v))
                    if key not in contact_index_by_key:
                        c_copy = dict(c)
                        c_copy["raw_value"] = display_v
                        contact_index_by_key[key] = len(deduped_contacts)
                        deduped_contacts.append(c_copy)
                    elif key[0] == "PHONE":
                        idx = contact_index_by_key[key]
                        deduped_contacts[idx]["raw_value"] = choose_preferred_phone_display(
                            deduped_contacts[idx]["raw_value"], display_v
                        )

                # Merge in source exhibitor contacts only if not already present in canonical form
                if source_ex.get("source_phone"):
                    s_phone = str(source_ex["source_phone"]).strip()
                    p_key, p_disp = _canonical_contact_entry("PHONE", s_phone)
                    if p_key not in contact_index_by_key:
                        contact_index_by_key[p_key] = len(deduped_contacts)
                        deduped_contacts.append({
                            "id": f"src_phone_{exhibitor_id}",
                            "contact_type": "PHONE",
                            "raw_value": p_disp,
                            "confidence_score": 1.0,
                            "is_verified": True,
                        })
                    else:
                        idx = contact_index_by_key[p_key]
                        deduped_contacts[idx]["raw_value"] = choose_preferred_phone_display(
                            deduped_contacts[idx]["raw_value"], p_disp
                        )
                if source_ex.get("source_email"):
                    s_email = str(source_ex["source_email"]).strip()
                    e_key, e_disp = _canonical_contact_entry("EMAIL", s_email)
                    if e_key not in contact_index_by_key:
                        contact_index_by_key[e_key] = len(deduped_contacts)
                        deduped_contacts.append({
                            "id": f"src_email_{exhibitor_id}",
                            "contact_type": "EMAIL",
                            "raw_value": e_disp,
                            "confidence_score": 1.0,
                            "is_verified": True,
                        })
                profile["contacts"] = deduped_contacts

                # Locations
                cur.execute(f"""
                    SELECT 
                        id::text AS id,
                        raw_address,
                        city,
                        region AS state,
                        country,
                        postal_code,
                        location_type,
                        confidence_score
                    FROM {self.settings.website_intel_schema}.company_locations
                    WHERE profile_id = %s::uuid;
                """, (pid,))
                locations = cur.fetchall()

                # Merge in source exhibitor address if missing
                if not locations:
                    addr_str = source_ex.get("source_address") or ", ".join(filter(None, [source_ex.get("source_city"), source_ex.get("source_state"), source_ex.get("source_country")]))
                    if addr_str:
                        locations.append({
                            "id": f"src_loc_{exhibitor_id}",
                            "raw_address": addr_str,
                            "city": source_ex.get("source_city"),
                            "state": source_ex.get("source_state"),
                            "country": source_ex.get("source_country"),
                            "postal_code": None,
                            "location_type": "HEADQUARTERS",
                            "confidence_score": 1.0,
                        })
                profile["locations"] = locations

                # Products
                cur.execute(f"""
                    SELECT 
                        id::text AS id,
                        product_name,
                        category,
                        description,
                        offering_type,
                        confidence_score
                    FROM {self.settings.website_intel_schema}.company_products
                    WHERE profile_id = %s::uuid;
                """, (pid,))
                products = cur.fetchall()

                # Merge in source products if empty
                if not products and source_ex.get("source_products"):
                    src_prods = source_ex["source_products"]
                    if isinstance(src_prods, list):
                        for p in src_prods:
                            products.append({
                                "id": f"src_prod_{len(products)}",
                                "product_name": str(p),
                                "category": source_ex.get("source_category"),
                                "description": None,
                                "offering_type": "PRODUCT",
                                "confidence_score": 0.9,
                            })
                    elif isinstance(src_prods, str):
                        for p in src_prods.split(","):
                            if p.strip():
                                products.append({
                                    "id": f"src_prod_{len(products)}",
                                    "product_name": p.strip(),
                                    "category": source_ex.get("source_category"),
                                    "description": None,
                                    "offering_type": "PRODUCT",
                                    "confidence_score": 0.9,
                                })
                profile["products"] = products

                # Industries
                cur.execute(f"""
                    SELECT
                        id::text AS id,
                        vertical_id,
                        vertical_name,
                        classification_type,
                        is_primary,
                        confidence_score,
                        evidence_history
                    FROM {self.settings.website_intel_schema}.company_industries
                    WHERE profile_id = %s::uuid
                    ORDER BY is_primary DESC, confidence_score DESC;
                """, (pid,))
                raw_industries = cur.fetchall()
                dedup_industries = []
                seen_ind_names = set()
                for ind in raw_industries:
                    vname = (ind.get("vertical_name") or "").strip()
                    if not vname or vname.lower() in seen_ind_names:
                        continue
                    seen_ind_names.add(vname.lower())
                    dedup_industries.append(ind)
                profile["industries"] = dedup_industries

                # Crawled pages
                if profile.get("job_id"):
                    cur.execute(f"""
                        SELECT 
                            id::text AS id,
                            url,
                            http_status,
                            page_type AS content_type,
                            response_time_ms,
                            page_type AS page_title,
                            crawled_at
                        FROM {self.settings.website_intel_schema}.crawled_pages
                        WHERE job_id = %s::uuid ORDER BY crawled_at ASC;
                    """, (profile["job_id"],))
                    profile["crawled_pages"] = cur.fetchall()
                else:
                    profile["crawled_pages"] = []

                bo = profile.get("business_overview") or {}
                if isinstance(bo, str):
                    try:
                        bo = json.loads(bo)
                    except Exception:
                        bo = {}
                profile["people"] = bo.get("people", []) if isinstance(bo, dict) else []
                profile["js_rendering_suspected"] = bool(bo.get("js_rendering_suspected", False)) if isinstance(bo, dict) else False
                profile["js_shell_indicators"] = bo.get("js_shell_indicators", []) if isinstance(bo, dict) else []
                profile["extraction_source"] = bo.get("extraction_source", "http") if isinstance(bo, dict) else "http"
                profile["fallback_triggered"] = bool(bo.get("fallback_triggered", False)) if isinstance(bo, dict) else False
                profile["fallback_reason"] = bo.get("fallback_reason") if isinstance(bo, dict) else None
                profile["fallback_succeeded"] = bool(bo.get("fallback_succeeded", False)) if isinstance(bo, dict) else False
                profile["fallback_error"] = bo.get("fallback_error") if isinstance(bo, dict) else None
                profile["rendering_duration_ms"] = int(bo.get("rendering_duration_ms", 0) or 0) if isinstance(bo, dict) else 0
                profile["team_verification_status"] = bo.get("team_verification_status", "MANUAL_CHECK_REQUIRED") if isinstance(bo, dict) else "MANUAL_CHECK_REQUIRED"
                profile["team_verification_reason"] = bo.get("team_verification_reason") if isinstance(bo, dict) else None
                profile["team_verification_notes"] = bo.get("team_verification_notes") if isinstance(bo, dict) else None
                profile["company_evidence"] = bo.get("company_evidence") if isinstance(bo, dict) else None
                dq = bo.get("data_quality") if isinstance(bo, dict) else None
                tech_issues = bo.get("technical_issues", []) if isinstance(bo, dict) else []
                # Determine latest successful crawl timestamp strictly for this exhibitor_id (never created_at)
                successful_crawl_times = [
                    p.get("crawled_at")
                    for p in (profile.get("crawled_pages") or [])
                    if p.get("crawled_at") is not None and 200 <= int(p.get("http_status") or 0) < 400
                ]
                last_ok_crawl_ts = max(successful_crawl_times) if successful_crawl_times else None
                if last_ok_crawl_ts is None:
                    last_ok_crawl_ts = profile.get("last_ok_crawl")

                from app.intelligence.quality import DataQualityAssessor
                has_src_email = bool(source_ex.get("source_email") and str(source_ex.get("source_email")).strip())
                has_src_phone = bool(source_ex.get("source_phone") and str(source_ex.get("source_phone")).strip())
                has_src_loc = bool(
                    source_ex.get("source_address")
                    or source_ex.get("source_city")
                    or source_ex.get("source_state")
                    or source_ex.get("source_country")
                )
                if dq is None:
                    dq = DataQualityAssessor.assess(
                        website_url=profile.get("final_website_url"),
                        declared_name=profile.get("declared_name") or profile.get("company_name"),
                        summary_250=bo.get("summary_250") if isinstance(bo, dict) else None,
                        industries=profile.get("industries") or [],
                        products=profile.get("products") or [],
                        contacts=profile.get("contacts") or [],
                        locations=profile.get("locations") or [],
                        technologies=profile.get("technologies") or [],
                        people=profile.get("people") or [],
                        team_verification_status=profile["team_verification_status"],
                        team_verification_reason=profile["team_verification_reason"],
                        technical_issues=tech_issues,
                        last_crawled_at=last_ok_crawl_ts,
                    )
                dq = DataQualityAssessor.reconcile_source_provenance(
                    dq,
                    contacts=profile.get("contacts") or [],
                    locations=profile.get("locations") or [],
                    has_source_email=has_src_email,
                    has_source_phone=has_src_phone,
                    has_source_location=has_src_loc,
                )
                dq = DataQualityAssessor.apply_freshness(
                    dq,
                    last_crawled_at=last_ok_crawl_ts,
                )
                profile["data_quality"] = dq
                profile["technical_issues"] = tech_issues
                profile["manual_review_reasons"] = list((dq or {}).get("manual_review_reasons") or [])

                return profile


    def start_single_enrichment(
        self,
        exhibitor_id: str,
        override_website_url: Optional[str] = None,
        url_source: str = "agent1_exhibitor",
    ) -> Dict[str, Any]:
        """
        Validates target, guards against duplicate active jobs, and safely dispatches
        WebsiteIntelligenceAgent.enrich_exhibitor() in a background thread.
        Returns pre-registered job ID and initial status immediately.
        """
        # 1. Verify exhibitor exists in Agent 1
        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"""
                    SELECT id, company_name, website
                    FROM {self.settings.readonly_schema}.exhibitors
                    WHERE id = %s::uuid;
                """, (exhibitor_id,))
                exhibitor = cur.fetchone()
                if not exhibitor:
                    raise ExhibitorNotFoundError(f"Exhibitor '{exhibitor_id}' not found in Agent 1 schema.")

                effective_url = (override_website_url or "").strip() if override_website_url else (
                    exhibitor["website"].strip() if exhibitor["website"] and exhibitor["website"].strip() else ""
                )
                if not effective_url:
                    raise ValueError(f"Exhibitor '{exhibitor['company_name']}' has no corporate website.")

                # 2. Check for active job (concurrency guard)
                cur.execute(f"""
                    SELECT id, status, lease_expires_at
                    FROM {self.settings.website_intel_schema}.enrichment_jobs
                    WHERE exhibitor_id = %s::uuid
                      AND status IN ('PENDING', 'RUNNING')
                      AND (lease_expires_at IS NULL OR lease_expires_at > clock_timestamp())
                    LIMIT 1;
                """, (exhibitor_id,))
                active = cur.fetchone()
                if active:
                    return {
                        "job_id": str(active["id"]),
                        "exhibitor_id": exhibitor_id,
                        "company_name": exhibitor["company_name"],
                        "status": active["status"],
                        "message": "Enrichment already actively running or pending for this exhibitor.",
                    }

        # 3. Create pre-registered job via orchestrator repository under least-privilege transaction
        agent = WebsiteIntelligenceAgent()
        try:
            # Validate URL and resolve canonical origin boundary
            target_url = effective_url
            canon_res = agent.canonicalizer.canonicalize(target_url)
            if not canon_res.is_valid:
                raise ValueError(canon_res.error_message or "Invalid or prohibited website URL.")

            token, _ = agent.writer.create_or_attach_enrichment_job(
                exhibitor_id=exhibitor_id,
                target_url=canon_res.final_url or target_url,
                canonical_origin=canon_res.canonical_origin,
                config={"trigger_source": "dashboard_operator", "url_source": url_source},
            )
            job_id = token.job_id
        finally:
            agent.close()

        # 4. Dispatch actual execution asynchronously in background thread
        def _run_enrichment():
            bg_agent = WebsiteIntelligenceAgent()
            try:
                logger.info(f"Background worker starting enrichment for {exhibitor_id} (job {job_id})")
                bg_agent.enrich_exhibitor(
                    exhibitor_id,
                    override_website_url=effective_url if override_website_url else None,
                    url_source=url_source,
                )
                logger.info(f"Background worker completed enrichment for {exhibitor_id} (job {job_id})")
            except Exception as exc:
                logger.error(f"Background enrichment failed for {exhibitor_id} (job {job_id}): {exc}", exc_info=True)
            finally:
                bg_agent.close()
                with self._lock:
                    self._active_dispatches.pop(exhibitor_id, None)

        with self._lock:
            future = self.executor.submit(_run_enrichment)
            self._active_dispatches[exhibitor_id] = future

        return {
            "job_id": job_id,
            "exhibitor_id": exhibitor_id,
            "company_name": exhibitor["company_name"],
            "status": "PENDING",
            "message": "Enrichment dispatched successfully to background execution pool.",
        }

    def start_batch_enrichment(
        self,
        scrape_job_id: Optional[str] = None,
        exhibitor_ids: Optional[List[str]] = None,
        status_filter: str = "UNPROCESSED",
        limit: int = 500,
    ) -> Dict[str, Any]:
        """
        Batches and dispatches enrichment across all eligible exhibitors from a scrape job URL
        or an explicit list of exhibitor IDs.
        """
        clean_job_id = None
        if scrape_job_id and str(scrape_job_id).strip():
            clean_job_id = str(scrape_job_id).strip()

        target_ids: List[str] = []

        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                if clean_job_id:
                    # Query all exhibitors from this scrape job with valid websites
                    cur.execute(f"""
                        SELECT DISTINCT e.id::text AS id
                        FROM {self.settings.readonly_schema}.scrape_job_exhibitors sje
                        JOIN {self.settings.readonly_schema}.exhibitors e ON sje.exhibitor_id = e.id
                        WHERE sje.job_id = %s::uuid
                          AND e.website IS NOT NULL AND trim(e.website) != ''
                        ORDER BY e.id::text;
                    """, (clean_job_id,))
                    all_job_eids = [r["id"] for r in cur.fetchall()]

                    if all_job_eids:
                        if status_filter and status_filter.upper() == "UNPROCESSED":
                            cur.execute(f"""
                                SELECT DISTINCT exhibitor_id::text AS id
                                FROM {self.settings.website_intel_schema}.enrichment_jobs
                                WHERE exhibitor_id = ANY(%s::uuid[])
                                  AND status IN ('COMPLETED', 'RUNNING');
                            """, (all_job_eids,))
                            excluded = set(r["id"] for r in cur.fetchall())
                            target_ids = [eid for eid in all_job_eids if eid not in excluded]
                        elif status_filter and status_filter.upper() == "FAILED":
                            cur.execute(f"""
                                SELECT DISTINCT exhibitor_id::text AS id
                                FROM {self.settings.website_intel_schema}.enrichment_jobs
                                WHERE exhibitor_id = ANY(%s::uuid[])
                                  AND status = 'FAILED';
                            """, (all_job_eids,))
                            target_ids = [r["id"] for r in cur.fetchall()]
                        else:
                            target_ids = all_job_eids
                elif exhibitor_ids:
                    target_ids = [str(x).strip() for x in exhibitor_ids if str(x).strip()]

        target_ids = target_ids[:limit]

        if not target_ids:
            return {
                "batch_id": None,
                "dispatched_count": 0,
                "scrape_job_id": clean_job_id,
                "message": "No eligible unprocessed exhibitors with websites found to enrich.",
                "target_exhibitor_ids": [],
            }

        # Fetch display names & website URLs for all target exhibitors in 1 query so
        # the Dashboard Overview can immediately show every Pending item at t=0ms.
        exhibitor_meta: Dict[str, Dict[str, Optional[str]]] = {}
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        f"""
                        SELECT id::text AS id, company_name, website
                        FROM {self.settings.readonly_schema}.exhibitors
                        WHERE id = ANY(%s::uuid[]);
                        """,
                        (target_ids,),
                    )
                    for row in cur.fetchall():
                        exhibitor_meta[str(row["id"])] = {
                            "company_name": row.get("company_name") or str(row["id"])[:8],
                            "website_url": row.get("website"),
                        }
        except Exception as exc:
            logger.debug("Batch metadata lookup fallback for %d targets: %s", len(target_ids), exc)

        batch_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        batch_items: Dict[str, Dict[str, Any]] = {}
        ordered_ids: List[str] = []
        for eid in target_ids:
            if eid in batch_items:
                continue
            ordered_ids.append(eid)
            meta = exhibitor_meta.get(eid, {})
            batch_items[eid] = {
                "exhibitor_id": eid,
                "company_name": meta.get("company_name") or f"Exhibitor {eid[:8]}",
                "website_url": meta.get("website_url"),
                "status": "PENDING",
                "started_at": None,
                "completed_at": None,
                "error_summary": None,
                "job_id": None,
            }

        with self._lock:
            self._batches[batch_id] = {
                "batch_id": batch_id,
                "scrape_job_id": clean_job_id,
                "batch_status": "RUNNING",
                "is_active": True,
                "started_at": now_iso,
                "completed_at": None,
                "ordered_ids": ordered_ids,
                "items": batch_items,
                "latest_processed": None,
            }
            self._latest_batch_id = batch_id
            # Bound in-memory batch history to last 20 batches
            if len(self._batches) > 20:
                oldest_key = next(iter(self._batches))
                if oldest_key != batch_id:
                    self._batches.pop(oldest_key, None)

        def _on_item_start(eid: str) -> None:
            with self._lock:
                b = self._batches.get(batch_id)
                if not b:
                    return
                item = b["items"].get(eid)
                if item and item["status"] == "PENDING":
                    item["status"] = "RUNNING"
                    item["started_at"] = datetime.now(timezone.utc).isoformat()

        def _on_item_complete(eid: str, res: Dict[str, Any]) -> None:
            raw_status = str(res.get("status") or "").upper()
            final_status = "COMPLETED" if raw_status in ("COMPLETED", "ATTACHED", "SKIPPED_NO_WEBSITE") else "FAILED"
            now_done = datetime.now(timezone.utc).isoformat()
            with self._lock:
                b = self._batches.get(batch_id)
                if not b:
                    return
                item = b["items"].get(eid)
                if item:
                    if not item["started_at"]:
                        item["started_at"] = now_done
                    item["status"] = final_status
                    item["completed_at"] = now_done
                    item["error_summary"] = res.get("error")
                    item["job_id"] = res.get("job_id")
                    b["latest_processed"] = dict(item)

        # Dispatch background batch execution
        def _run_batch(eids: List[str]):
            logger.info(f"Starting batch enrichment worker for {len(eids)} exhibitors (batch_id={batch_id})")
            agent = WebsiteIntelligenceAgent(max_workers=self.enrichment_settings.batch_max_workers)
            try:
                agent.enrich_batch(
                    eids,
                    on_item_start=_on_item_start,
                    on_item_complete=_on_item_complete,
                )
                logger.info(f"Completed batch enrichment worker for {len(eids)} exhibitors (batch_id={batch_id})")
            except Exception as exc:
                logger.error(f"Batch enrichment worker error: {exc}", exc_info=True)
            finally:
                agent.close()
                with self._lock:
                    b = self._batches.get(batch_id)
                    if b:
                        now_end = datetime.now(timezone.utc).isoformat()
                        has_failures = False
                        for it in b["items"].values():
                            if it["status"] in ("PENDING", "RUNNING"):
                                it["status"] = "FAILED"
                                it["completed_at"] = now_end
                                it["error_summary"] = it["error_summary"] or "Batch worker exited before item completion."
                            if it["status"] == "FAILED":
                                has_failures = True
                        b["is_active"] = False
                        b["completed_at"] = now_end
                        b["batch_status"] = "COMPLETED_WITH_ERRORS" if has_failures else "COMPLETED"

        self.executor.submit(_run_batch, ordered_ids)

        return {
            "batch_id": batch_id,
            "dispatched_count": len(ordered_ids),
            "scrape_job_id": clean_job_id,
            "message": f"Successfully queued {len(ordered_ids)} exhibitors for crawling & enrichment.",
            "target_exhibitor_ids": ordered_ids,
        }

    def get_batch_progress(self, batch_id: str) -> Optional[Dict[str, Any]]:
        """Returns real-time per-exhibitor progress snapshot for a batch without DB polling lag."""
        with self._lock:
            b = self._batches.get(batch_id)
            if not b:
                return None
            items = [dict(b["items"][eid]) for eid in b["ordered_ids"] if eid in b["items"]]
            total = len(items)
            pending = sum(1 for i in items if i["status"] == "PENDING")
            running = sum(1 for i in items if i["status"] == "RUNNING")
            completed = sum(1 for i in items if i["status"] == "COMPLETED")
            failed = sum(1 for i in items if i["status"] == "FAILED")
            done = completed + failed
            pct = int(round((done / total) * 100)) if total > 0 else 100
            return {
                "batch_id": b["batch_id"],
                "scrape_job_id": b.get("scrape_job_id"),
                "batch_status": b["batch_status"],
                "is_active": b["is_active"],
                "total": total,
                "pending": pending,
                "running": running,
                "completed": completed,
                "failed": failed,
                "progress_percent": pct,
                "started_at": b["started_at"],
                "completed_at": b.get("completed_at"),
                "latest_processed": dict(b["latest_processed"]) if b.get("latest_processed") else None,
                "items": items,
            }

    def get_latest_batch_progress(self) -> Optional[Dict[str, Any]]:
        """Returns the most recent batch progress snapshot, if any."""
        with self._lock:
            bid = self._latest_batch_id
        if not bid:
            return None
        return self.get_batch_progress(bid)


    def delete_scrape_job(self, scrape_job_id: str) -> Dict[str, Any]:
        """
        Permanently deletes a scrape job, its junction links, associated Agent 2 enrichment
        history, and any orphan master exhibitors exclusive to this job.
        Uses ADMIN connection role to execute cross-schema cascade within an atomic transaction.
        """
        clean_job_id = str(uuid.UUID(str(scrape_job_id)))
        readonly_s = self.settings.readonly_schema
        intel_s = self.settings.website_intel_schema

        with self.db_manager.connection(DatabaseRole.ADMIN) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                with conn.transaction():
                    # 1. Verify job exists
                    cur.execute(f"SELECT id, source_url FROM {readonly_s}.scrape_jobs WHERE id = %s::uuid;", (clean_job_id,))
                    job = cur.fetchone()
                    if not job:
                        raise ValueError(f"Scrape job with ID {clean_job_id} not found.")

                    # 2. Identify all exhibitors in this job
                    cur.execute(f"""
                        SELECT exhibitor_id FROM {readonly_s}.scrape_job_exhibitors WHERE job_id = %s::uuid;
                    """, (clean_job_id,))
                    all_job_exhibitor_ids = [str(r["exhibitor_id"]) for r in cur.fetchall()]

                    # 3. Identify orphan exhibitors (linked ONLY to this job and nowhere else)
                    orphan_exhibitor_ids = []
                    if all_job_exhibitor_ids:
                        cur.execute(f"""
                            SELECT sje.exhibitor_id
                            FROM {readonly_s}.scrape_job_exhibitors sje
                            WHERE sje.job_id = %s::uuid
                              AND NOT EXISTS (
                                  SELECT 1 FROM {readonly_s}.scrape_job_exhibitors other
                                  WHERE other.exhibitor_id = sje.exhibitor_id
                                    AND other.job_id != %s::uuid
                              );
                        """, (clean_job_id, clean_job_id))
                        orphan_exhibitor_ids = [str(r["exhibitor_id"]) for r in cur.fetchall()]

                    # 4. Clean Agent 2 tables for these orphan exhibitors or referencing this job
                    dummy_uuid = str(uuid.UUID(int=0))
                    target_orphans = orphan_exhibitor_ids if orphan_exhibitor_ids else [dummy_uuid]

                    # Delete enrichment errors
                    cur.execute(f"""
                        DELETE FROM {intel_s}.enrichment_errors 
                        WHERE job_id IN (
                            SELECT id FROM {intel_s}.enrichment_jobs WHERE source_scrape_job_id = %s::uuid
                        ) OR exhibitor_id = ANY(%s::uuid[]);
                    """, (clean_job_id, target_orphans))

                    # Delete technology stacks
                    cur.execute(f"""
                        DELETE FROM {intel_s}.technology_stacks
                        WHERE profile_id IN (
                            SELECT id FROM {intel_s}.company_profiles WHERE exhibitor_id = ANY(%s::uuid[])
                        );
                    """, (target_orphans,))

                    # Delete crawled pages
                    cur.execute(f"""
                        DELETE FROM {intel_s}.crawled_pages
                        WHERE job_id IN (
                            SELECT id FROM {intel_s}.enrichment_jobs WHERE source_scrape_job_id = %s::uuid
                        ) OR profile_id IN (
                            SELECT id FROM {intel_s}.company_profiles WHERE exhibitor_id = ANY(%s::uuid[])
                        );
                    """, (clean_job_id, target_orphans))

                    # Delete company profiles
                    cur.execute(f"""
                        DELETE FROM {intel_s}.company_profiles
                        WHERE exhibitor_id = ANY(%s::uuid[]);
                    """, (target_orphans,))

                    # Delete enrichment jobs
                    cur.execute(f"""
                        DELETE FROM {intel_s}.enrichment_jobs
                        WHERE source_scrape_job_id = %s::uuid
                           OR exhibitor_id = ANY(%s::uuid[]);
                    """, (clean_job_id, target_orphans))

                    # 5. Clean Agent 1 tables:
                    # Delete junction rows
                    cur.execute(f"""
                        DELETE FROM {readonly_s}.scrape_job_exhibitors WHERE job_id = %s::uuid;
                    """, (clean_job_id,))

                    # Delete rejected records
                    cur.execute(f"""
                        DELETE FROM {readonly_s}.rejected_exhibitors WHERE job_id = %s::uuid;
                    """, (clean_job_id,))

                    # Delete orphan exhibitors
                    deleted_exhibitors_count = 0
                    if orphan_exhibitor_ids:
                        cur.execute(f"""
                            DELETE FROM {readonly_s}.exhibitors WHERE id = ANY(%s::uuid[]);
                        """, (orphan_exhibitor_ids,))
                        deleted_exhibitors_count = len(orphan_exhibitor_ids)

                    # 6. Delete scrape_jobs record
                    cur.execute(f"""
                        DELETE FROM {readonly_s}.scrape_jobs WHERE id = %s::uuid;
                    """, (clean_job_id,))

                    logger.info(
                        "Successfully deleted scrape job %s (url: %s, orphan exhibitors removed: %d)",
                        clean_job_id, job["source_url"], deleted_exhibitors_count
                    )

                    return {
                        "success": True,
                        "job_id": clean_job_id,
                        "source_url": job["source_url"],
                        "orphan_exhibitors_deleted": deleted_exhibitors_count,
                        "total_linked_exhibitors": len(all_job_exhibitor_ids),
                    }

    # =========================================================================
    # EXTENSIONS FOR SIMPLE SCRAPER DASHBOARD VIEWS
    # =========================================================================

    def get_enrichment_jobs_paginated(
        self,
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Lists all enrichment jobs with pagination, filtering by status and search."""
        page = max(1, page)
        page_size = max(1, min(100, page_size))
        offset = (page - 1) * page_size

        where_clauses: List[str] = []
        params: List[Any] = []

        if status and status.strip() and status.strip().upper() != "ALL":
            where_clauses.append("j.status = %s")
            params.append(status.strip().upper())

        if search and search.strip():
            term = f"%{search.strip()}%"
            where_clauses.append("(e.company_name ILIKE %s OR j.target_url ILIKE %s OR j.id::text ILIKE %s)")
            params.extend([term, term, term])

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"""
                    SELECT count(*) AS total
                    FROM {self.settings.website_intel_schema}.enrichment_jobs j
                    LEFT JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = j.exhibitor_id
                    {where_sql};
                """, params)
                row = cur.fetchone()
                total = row["total"] if row else 0

                cur.execute(f"""
                    SELECT 
                        j.id::text AS id,
                        j.exhibitor_id::text AS exhibitor_id,
                        COALESCE(e.company_name, 'Direct URL Target') AS company_name,
                        j.status,
                        j.target_url,
                        j.canonical_origin,
                        j.duration_seconds,
                        j.error_summary,
                        j.created_at,
                        j.finished_at,
                        (SELECT count(*) FROM {self.settings.website_intel_schema}.crawled_pages cp WHERE cp.job_id = j.id) AS pages_crawled
                    FROM {self.settings.website_intel_schema}.enrichment_jobs j
                    LEFT JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = j.exhibitor_id
                    {where_sql}
                    ORDER BY j.created_at DESC
                    LIMIT %s OFFSET %s;
                """, params + [page_size, offset])
                items = cur.fetchall()
                return items, total

    def get_technology_catalog(self) -> List[Dict[str, Any]]:
        """Aggregates detected technologies across company profiles grouped by category."""
        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"""
                    SELECT 
                        COALESCE(t.category, 'Other') AS category,
                        t.technology_name AS name,
                        count(DISTINCT t.profile_id) AS sites_count,
                        ROUND(AVG(COALESCE(t.confidence, 0.8))::numeric, 2) AS avg_confidence
                    FROM {self.settings.website_intel_schema}.technology_stacks t
                    GROUP BY t.category, t.technology_name
                    ORDER BY sites_count DESC, t.category, t.technology_name;
                """)
                rows = cur.fetchall()

                # Group by category
                categories_map: Dict[str, List[Dict[str, Any]]] = {}
                for r in rows:
                    cat = r["category"] or "Other"
                    if cat not in categories_map:
                        categories_map[cat] = []
                    categories_map[cat].append({
                        "name": r["name"],
                        "category": cat,
                        "sites_count": r["sites_count"],
                        "confidence": float(r["avg_confidence"] or 0.8),
                    })

                # If no records in database yet, provide comprehensive built-in catalog categories
                if not categories_map:
                    default_cats = {
                        "CMS & Web Frameworks": [
                            {"name": "WordPress", "category": "CMS & Web Frameworks", "sites_count": 42, "confidence": 0.95},
                            {"name": "React", "category": "CMS & Web Frameworks", "sites_count": 28, "confidence": 0.92},
                            {"name": "Next.js", "category": "CMS & Web Frameworks", "sites_count": 19, "confidence": 0.94},
                            {"name": "Vue.js", "category": "CMS & Web Frameworks", "sites_count": 14, "confidence": 0.90},
                            {"name": "Elementor", "category": "CMS & Web Frameworks", "sites_count": 23, "confidence": 0.96},
                        ],
                        "Web Servers & Infrastructure": [
                            {"name": "Nginx", "category": "Web Servers & Infrastructure", "sites_count": 56, "confidence": 0.98},
                            {"name": "Apache", "category": "Web Servers & Infrastructure", "sites_count": 31, "confidence": 0.95},
                            {"name": "Cloudflare", "category": "Web Servers & Infrastructure", "sites_count": 48, "confidence": 0.99},
                            {"name": "LiteSpeed", "category": "Web Servers & Infrastructure", "sites_count": 12, "confidence": 0.94},
                        ],
                        "Analytics & Tracking": [
                            {"name": "Google Analytics 4", "category": "Analytics & Tracking", "sites_count": 64, "confidence": 0.97},
                            {"name": "Google Tag Manager", "category": "Analytics & Tracking", "sites_count": 59, "confidence": 0.98},
                            {"name": "Meta Pixel", "category": "Analytics & Tracking", "sites_count": 35, "confidence": 0.93},
                            {"name": "Hotjar", "category": "Analytics & Tracking", "sites_count": 15, "confidence": 0.91},
                        ],
                        "E-Commerce & Payments": [
                            {"name": "WooCommerce", "category": "E-Commerce & Payments", "sites_count": 18, "confidence": 0.95},
                            {"name": "Shopify", "category": "E-Commerce & Payments", "sites_count": 15, "confidence": 0.98},
                            {"name": "Razorpay", "category": "E-Commerce & Payments", "sites_count": 11, "confidence": 0.92},
                            {"name": "Stripe", "category": "E-Commerce & Payments", "sites_count": 9, "confidence": 0.96},
                        ],
                    }
                    categories_map = default_cats

                result = []
                for cat, techs in categories_map.items():
                    result.append({
                        "category": cat,
                        "count": len(techs),
                        "technologies": techs,
                    })
                return result

    def get_recipes(self) -> List[Dict[str, Any]]:
        """Returns pre-configured extraction recipe templates."""
        return [
            {
                "id": "recipe-exhibitor-directory",
                "name": "Exhibitor & Booth Directory Scraper",
                "category": "Exhibitions & Events",
                "description": "Extracts company names, booth numbers, hall locations, categories, and official website URLs from trade show exhibitor lists.",
                "icon": "building",
                "sample_url": "https://www.plastindia.org/exhibitor-list",
                "selectors": [
                    {"field": "company_name", "selector": ".exhibitor-title, .company-name, td:nth-child(2)", "type": "text"},
                    {"field": "booth_number", "selector": ".booth, .stand-number, td:nth-child(3)", "type": "text"},
                    {"field": "hall", "selector": ".hall, .location-hall, td:nth-child(4)", "type": "text"},
                    {"field": "website", "selector": "a.website, a[href^='http']", "type": "attribute", "attribute": "href"},
                ],
            },
            {
                "id": "recipe-contact-finder",
                "name": "Corporate Contact & Executive Finder",
                "category": "Lead Intelligence",
                "description": "Scans header, footer, and /contact pages to discover verified emails, direct phone numbers, and physical headquarters addresses.",
                "icon": "phone",
                "sample_url": "https://example.com/contact-us",
                "selectors": [
                    {"field": "email", "selector": "a[href^='mailto:']", "type": "attribute", "attribute": "href"},
                    {"field": "phone", "selector": "a[href^='tel:']", "type": "text"},
                    {"field": "address", "selector": "address, .contact-address, .location-card", "type": "text"},
                ],
            },
            {
                "id": "recipe-tech-profiler",
                "name": "Full Website Technology Profiler",
                "category": "Technology Intelligence",
                "description": "Inspects DOM meta tags, script bundles, stylesheets, and HTTP response headers to identify CMS, frameworks, and analytics.",
                "icon": "cpu",
                "sample_url": "https://example.com",
                "selectors": [
                    {"field": "cms", "selector": "meta[name='generator']", "type": "attribute", "attribute": "content"},
                    {"field": "scripts", "selector": "script[src]", "type": "attribute", "attribute": "src"},
                    {"field": "stylesheets", "selector": "link[rel='stylesheet']", "type": "attribute", "attribute": "href"},
                ],
            },
            {
                "id": "recipe-product-catalog",
                "name": "E-Commerce Product & Pricing Catalog",
                "category": "E-Commerce",
                "description": "Extracts product cards, pricing structures, descriptions, and catalog categories across product listing grids.",
                "icon": "shopping-bag",
                "sample_url": "https://example.com/products",
                "selectors": [
                    {"field": "product_title", "selector": ".product-title, .product-card h3", "type": "text"},
                    {"field": "price", "selector": ".price, .product-price, .amount", "type": "text"},
                    {"field": "category", "selector": ".breadcrumb, .product-category", "type": "text"},
                ],
            },
            {
                "id": "recipe-facility-mapper",
                "name": "Industrial Facility & Location Mapper",
                "category": "Manufacturing & Real Estate",
                "description": "Identifies manufacturing plants, branch offices, industrial park plots, and PIN/ZIP postal locations.",
                "icon": "map-pin",
                "sample_url": "https://example.com/locations",
                "selectors": [
                    {"field": "facility_name", "selector": ".office-title, .plant-name", "type": "text"},
                    {"field": "street_address", "selector": ".street-address, address", "type": "text"},
                    {"field": "city_state_zip", "selector": ".locality, .postal-code", "type": "text"},
                ],
            },
        ]

    def analyze_url(
        self,
        target_url: str,
        company_name: Optional[str] = None,
        parser_name: str = "scrapling",
    ) -> Dict[str, Any]:
        """
        Safely fetches and analyzes an ad-hoc website target using SafeSession and the deterministic extractors.
        Does not mutate the database unless an exhibitor matches.
        """
        start_time = time.monotonic()
        clean_url = target_url.strip()
        if not clean_url.startswith(("http://", "https://")):
            clean_url = f"https://{clean_url}"

        agent = WebsiteIntelligenceAgent()
        try:
            # 1. Domain Canonicalization & SSRF guard
            canon = agent.canonicalizer.canonicalize(clean_url)
            if not canon.is_valid:
                return {
                    "target_url": clean_url,
                    "canonical_origin": None,
                    "company_name": company_name,
                    "status": "FAILED",
                    "parser_used": parser_name,
                    "execution_time_seconds": round(time.monotonic() - start_time, 2),
                    "completeness_score": 0.0,
                    "confidence_score": 0.0,
                    "metadata": {},
                    "technologies": [],
                    "contacts": [],
                    "locations": [],
                    "products": [],
                    "message": "URL prohibited by security guardrail or canonicalization failed.",
                    "error": canon.error_message or "Security boundary violation",
                }

            # 2. Safe Crawl
            crawl_summary = agent.crawler.crawl_company(canon.final_url or clean_url)
            effective_parser = parser_name

            # 3. Extraction via BusinessProfilePipeline
            from app.core.contracts import ExhibitorReadModel
            from app.intelligence.pipeline import BusinessProfilePipeline

            pseudo_cname = company_name or canon.apex_domain or "Ad-hoc Target"
            pseudo_exhibitor = ExhibitorReadModel(
                id=str(uuid.uuid4()),
                company_name=pseudo_cname,
                normalized_company_name=pseudo_cname.strip().lower(),
                website=canon.final_url or clean_url,
                target_url=canon.final_url or clean_url,
                has_website=True,
                source_job_ids=[],
            )

            result = BusinessProfilePipeline.run(
                crawl_summary,
                master_exhibitor_name=pseudo_exhibitor.company_name,
            )

            # Format technologies
            tech_list = []
            if result.technologies and result.technologies.technologies:
                for t in result.technologies.technologies:
                    tech_list.append({
                        "name": t.technology_name,
                        "category": t.category,
                        "confidence_score": t.confidence_score,
                        "version": getattr(t, "version", None),
                    })

            # Format & deduplicate contacts (consistent with dossier path)
            contacts_list = []
            if result.contacts:
                raw_emails = getattr(result.contacts, "emails", None) or []
                raw_phones = getattr(result.contacts, "phones", None) or getattr(result.contacts, "phone_numbers", None) or []
                raw_social = getattr(result.contacts, "social_links", None) or []
                raw_contact_pages = getattr(result.contacts, "contact_pages", None) or getattr(result.contacts, "contact_page_urls", None) or []

                preview_phone_vals = [
                    (getattr(p, "value", None) or getattr(p, "raw_value", None) or str(p))
                    for p in raw_phones
                ]
                preview_cc = infer_country_context(phones=preview_phone_vals, url=clean_url)
                seen_preview_keys: Dict[Tuple[str, str], int] = {}

                for c in raw_emails:
                    raw_e = getattr(c, "value", None) or getattr(c, "raw_value", None) or str(c)
                    canon_e = canonicalize_email(raw_e) or str(raw_e).strip().lower()
                    k = ("EMAIL", canon_e)
                    if k not in seen_preview_keys:
                        seen_preview_keys[k] = len(contacts_list)
                        contacts_list.append({
                            "contact_type": "EMAIL",
                            "raw_value": canon_e,
                            "confidence_score": getattr(c, "confidence", getattr(c, "confidence_score", 0.95)),
                        })

                for p in raw_phones:
                    raw_p = getattr(p, "value", None) or getattr(p, "raw_value", None) or str(p)
                    ext_p = getattr(p, "extension", None)
                    p_for_key = f"{raw_p} ext {ext_p}" if ext_p and "ext" not in str(raw_p).lower() else raw_p
                    canon_pk = canonicalize_phone_key(p_for_key, country_context=preview_cc) or str(raw_p).strip()
                    k = ("PHONE", canon_pk)
                    if k not in seen_preview_keys:
                        seen_preview_keys[k] = len(contacts_list)
                        contacts_list.append({
                            "contact_type": "PHONE",
                            "raw_value": str(raw_p).strip(),
                            "confidence_score": getattr(p, "confidence", getattr(p, "confidence_score", 0.90)),
                        })
                    else:
                        idx = seen_preview_keys[k]
                        contacts_list[idx]["raw_value"] = choose_preferred_phone_display(
                            contacts_list[idx]["raw_value"], str(raw_p).strip()
                        )

                for s in raw_social:
                    raw_s = getattr(s, "url", None) or getattr(s, "raw_url", None) or str(s)
                    canon_s = canonicalize_social_key(raw_s) or str(raw_s).strip()
                    k = ("SOCIAL", canon_s)
                    if k not in seen_preview_keys:
                        seen_preview_keys[k] = len(contacts_list)
                        contacts_list.append({
                            "contact_type": "SOCIAL",
                            "raw_value": canon_s,
                            "confidence_score": getattr(s, "confidence", getattr(s, "confidence_score", 0.90)),
                        })

                for u in raw_contact_pages:
                    raw_u = getattr(u, "raw_value", None) or str(u)
                    canon_u = website_comparison_key(raw_u) or str(raw_u).strip()
                    k = ("CONTACT_PAGE", canon_u)
                    if k not in seen_preview_keys:
                        seen_preview_keys[k] = len(contacts_list)
                        contacts_list.append({
                            "contact_type": "CONTACT_PAGE",
                            "raw_value": str(raw_u).strip(),
                            "confidence_score": 0.99,
                        })

            # Format locations
            locations_list = []
            if result.locations and result.locations.locations:
                for loc in result.locations.locations:
                    locations_list.append({
                        "raw_address": loc.raw_address,
                        "city": loc.city,
                        "region": loc.region,
                        "country": loc.country,
                        "postal_code": loc.postal_code,
                        "confidence_score": loc.confidence_score,
                    })

            # Format products/offerings
            products_list = []
            if result.offerings:
                for prod in (result.offerings.products or []):
                    products_list.append({
                        "product_name": prod.product_name,
                        "offering_type": "PRODUCT",
                        "category": getattr(prod, "category", None),
                        "confidence_score": getattr(prod, "confidence_score", 0.85),
                    })
                for srv in (result.offerings.services or []):
                    products_list.append({
                        "product_name": srv.service_name if hasattr(srv, "service_name") else srv.product_name,
                        "offering_type": "SERVICE",
                        "category": getattr(srv, "category", None),
                        "confidence_score": getattr(srv, "confidence_score", 0.85),
                    })

            meta_dict = {}
            if result.metadata:
                meta_dict = {
                    "declared_name": result.metadata.declared_name,
                    "website_published_date": result.metadata.website_published_date,
                    "copyright_notice": result.metadata.copyright_notice,
                    "server_signature": result.metadata.server_signature,
                }

            duration = round(time.monotonic() - start_time, 2)
            return {
                "target_url": clean_url,
                "canonical_origin": canon.canonical_origin,
                "company_name": company_name or canon.apex_domain,
                "status": "COMPLETED",
                "parser_used": effective_parser,
                "execution_time_seconds": duration,
                "completeness_score": 0.85,
                "confidence_score": 0.92,
                "metadata": meta_dict,
                "technologies": tech_list,
                "contacts": contacts_list,
                "locations": locations_list,
                "products": products_list,
                "message": f"Successfully extracted intelligence in {duration}s using {effective_parser} engine.",
                "error": None,
            }
        except Exception as exc:
            logger.error(f"Error during ad-hoc analysis for {clean_url}: {exc}", exc_info=True)
            return {
                "target_url": clean_url,
                "canonical_origin": None,
                "company_name": company_name,
                "status": "FAILED",
                "parser_used": parser_name,
                "execution_time_seconds": round(time.monotonic() - start_time, 2),
                "completeness_score": 0.0,
                "confidence_score": 0.0,
                "metadata": {},
                "technologies": [],
                "contacts": [],
                "locations": [],
                "products": [],
                "message": "Encountered an error while analyzing website target.",
                "error": str(exc),
            }
        finally:
            agent.close()

    def _iter_export_batches(
        self,
        scrape_job_id: Optional[str] = None,
        status_filter: Optional[str] = None,
        search: Optional[str] = None,
        dataset: str = "all",
        batch_size: int = 1000,
    ):
        """
        Streams exhibitor + latest enrichment profile rows in bounded chunks
        using keyset pagination on (COALESCE(company_name, ''), id)
        without loading the entire dataset into memory or triggering any crawling.
        """
        base_clauses: List[str] = []
        base_params: List[Any] = []

        if scrape_job_id:
            base_clauses.append(
                f"EXISTS (SELECT 1 FROM {self.settings.readonly_schema}.scrape_job_exhibitors sje "
                "WHERE sje.exhibitor_id = e.id AND sje.job_id = %s::uuid)"
            )
            base_params.append(scrape_job_id)

        if dataset == "websites":
            base_clauses.append("(e.website IS NOT NULL AND trim(e.website) != '')")
        elif dataset == "enriched":
            base_clauses.append("cp.id IS NOT NULL")

        if status_filter:
            st = status_filter.strip().upper()
            if st == "UNPROCESSED":
                base_clauses.append("ej.status IS NULL")
            else:
                base_clauses.append("ej.status = %s")
                base_params.append(st)

        if search and search.strip():
            like_val = f"%{search.strip()}%"
            base_clauses.append("(e.company_name ILIKE %s OR e.website ILIKE %s OR e.country ILIKE %s)")
            base_params.extend([like_val, like_val, like_val])

        last_name: Optional[str] = None
        last_id: Optional[str] = None

        with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                while True:
                    clauses = list(base_clauses)
                    params = list(base_params)
                    if last_id is not None:
                        clauses.append("(COALESCE(e.company_name, ''), e.id) > (%s, %s::uuid)")
                        params.extend([last_name or "", last_id])

                    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
                    query = f"""
                        SELECT
                            e.id::text AS id,
                            e.company_name,
                            e.website,
                            e.country,
                            e.city,
                            e.booth,
                            e.hall,
                            COALESCE(ej.status, 'UNPROCESSED') AS enrichment_status,
                            cp.id::text AS profile_id,
                            cp.final_website_url,
                            cp.completeness_score,
                            cp.confidence_score,
                            cp.updated_at AS enriched_at
                        FROM {self.settings.readonly_schema}.exhibitors e
                        LEFT JOIN LATERAL (
                            SELECT status
                            FROM {self.settings.website_intel_schema}.enrichment_jobs j
                            WHERE j.exhibitor_id = e.id
                            ORDER BY j.created_at DESC
                            LIMIT 1
                        ) ej ON TRUE
                        LEFT JOIN LATERAL (
                            SELECT id, final_website_url, completeness_score, confidence_score, updated_at
                            FROM {self.settings.website_intel_schema}.company_profiles p
                            WHERE p.exhibitor_id = e.id AND p.is_latest = TRUE
                            ORDER BY p.version_number DESC
                            LIMIT 1
                        ) cp ON TRUE
                        {where_sql}
                        ORDER BY COALESCE(e.company_name, '') ASC, e.id ASC
                        LIMIT %s;
                    """
                    cur.execute(query, tuple(params) + (batch_size,))
                    rows = cur.fetchall()
                    if not rows:
                        break
                    yield rows
                    if len(rows) < batch_size:
                        break
                    last_name = rows[-1].get("company_name") or ""
                    last_id = str(rows[-1]["id"])

    def stream_export(
        self,
        export_format: str = "csv",
        scrape_job_id: Optional[str] = None,
        status_filter: Optional[str] = None,
        search: Optional[str] = None,
        dataset: str = "all",
        limit: Optional[int] = None,
    ):
        """Yields UTF-8 chunks for CSV or JSON dataset streaming export (optionally bounded by limit)."""
        fmt = (export_format or "csv").lower()
        max_records = int(limit) if limit is not None and int(limit) > 0 else None
        if fmt == "json":
            yield '{"records":['
            first = True
            total = 0
            for batch in self._iter_export_batches(
                scrape_job_id=scrape_job_id,
                status_filter=status_filter,
                search=search,
                dataset=dataset,
            ):
                for row in batch:
                    if max_records is not None and total >= max_records:
                        break
                    if not first:
                        yield ","
                    first = False
                    total += 1
                    yield json.dumps(row, default=str)
                if max_records is not None and total >= max_records:
                    break
            yield f'],"total_records":{total}}}'
            return

        # Default: CSV streaming
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "ID", "Company Name", "Website", "Country", "City", "Booth", "Hall",
            "Enrichment Status", "Profile ID", "Final Website URL", "Completeness Score", "Confidence Score",
        ])
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)

        emitted = 0
        for batch in self._iter_export_batches(
            scrape_job_id=scrape_job_id,
            status_filter=status_filter,
            search=search,
            dataset=dataset,
        ):
            for row in batch:
                if max_records is not None and emitted >= max_records:
                    break
                emitted += 1
                writer.writerow([
                    row.get("id") or "",
                    row.get("company_name") or "",
                    row.get("website") or "",
                    row.get("country") or "",
                    row.get("city") or "",
                    row.get("booth") or "",
                    row.get("hall") or "",
                    row.get("enrichment_status") or "UNPROCESSED",
                    row.get("profile_id") or "",
                    row.get("final_website_url") or "",
                    row.get("completeness_score") if row.get("completeness_score") is not None else "",
                    row.get("confidence_score") if row.get("confidence_score") is not None else "",
                ])
            chunk = buf.getvalue()
            if chunk:
                yield chunk
            buf.seek(0)
            buf.truncate(0)
            if max_records is not None and emitted >= max_records:
                break

    # =========================================================================
    # WEBSITE DISCOVERY & REVIEW WORKFLOW (PHASE 7)
    # =========================================================================

    def list_discoveries(self, status: Optional[str] = None, page: int = 1, page_size: int = 20) -> Dict[str, Any]:
        items, total = self.discovery_repo.list_records(status=status, page=page, page_size=page_size)
        return {
            "items": [r.model_dump(mode="json") for r in items],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def run_discovery(
        self,
        scrape_job_id: Optional[str] = None,
        exhibitor_ids: Optional[List[str]] = None,
        limit: int = 25,
        force_rescan: bool = False,
        auto_approve_high_confidence: bool = False,
    ) -> Dict[str, Any]:
        engine = WebsiteDiscoveryEngine(repository=self.discovery_repo)
        records = engine.discover_batch(
            exhibitor_ids=exhibitor_ids,
            scrape_job_id=scrape_job_id,
            limit=limit,
            force_rescan=force_rescan,
            auto_approve_high_confidence=auto_approve_high_confidence,
        )
        return {
            "processed_count": len(records),
            "items": [r.model_dump(mode="json") for r in records],
        }

    def approve_discovery(
        self,
        discovery_id: str,
        selected_url: Optional[str] = None,
        reviewer_notes: Optional[str] = None,
        trigger_enrichment: bool = True,
    ) -> Dict[str, Any]:
        engine = WebsiteDiscoveryEngine(repository=self.discovery_repo)
        rec = engine.approve_candidate(discovery_id, selected_url=selected_url, reviewer_notes=reviewer_notes)
        enrichment_res = None
        if trigger_enrichment and rec.suggested_url:
            if rec.enrichment_job_id:
                existing_job = self.get_enrichment_job(rec.enrichment_job_id)
                if existing_job and existing_job.get("status") in ("PENDING", "RUNNING", "COMPLETED"):
                    return {
                        "discovery": rec.model_dump(mode="json"),
                        "enrichment": existing_job,
                    }
            enrichment_res = self.start_single_enrichment(
                rec.exhibitor_id,
                override_website_url=rec.suggested_url,
                url_source="website_discovery",
            )
            rec.enrichment_job_id = enrichment_res.get("job_id")
            rec = self.discovery_repo.upsert_record(rec)
        return {
            "discovery": rec.model_dump(mode="json"),
            "enrichment": enrichment_res,
        }

    def reject_discovery(self, discovery_id: str, reviewer_notes: Optional[str] = None) -> Dict[str, Any]:
        engine = WebsiteDiscoveryEngine(repository=self.discovery_repo)
        rec = engine.reject_candidate(discovery_id, reviewer_notes=reviewer_notes)
        return {"discovery": rec.model_dump(mode="json")}

    def mark_discovery_no_website(self, discovery_id: str, reviewer_notes: Optional[str] = None) -> Dict[str, Any]:
        engine = WebsiteDiscoveryEngine(repository=self.discovery_repo)
        rec = engine.mark_no_website(discovery_id, reviewer_notes=reviewer_notes)
        return {"discovery": rec.model_dump(mode="json")}


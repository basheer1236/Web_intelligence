"""
app/db/repository_reader.py
Read-only repository for querying exhibitor records from Agent 1 (exhibitor_scraper).
Strictly prevents any write, update, or deletion operations against Agent 1's schema.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Sequence

from psycopg.rows import dict_row

from app.config import DatabaseRole, DatabaseSettings, FailurePolicy, get_db_settings
from app.core.contracts import ExhibitorReadModel, RetrievalFilter
from app.core.exceptions import (
    DatabaseConnectionError,
    ExhibitorNotFoundError,
    InvalidTargetError,
    PermissionViolationError,
)
from app.db.connection import DatabaseManager, get_db_manager

logger = logging.getLogger(__name__)

# Disallowed SQL command keywords to guarantee read-only execution
MUTATING_SQL_PATTERN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE)\b",
    re.IGNORECASE,
)


class ExhibitorReaderRepository:
    """
    Read-only repository querying exhibitor_scraper tables.
    Adheres strictly to the Agent 1 integration contract.
    """

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        settings: Optional[DatabaseSettings] = None,
    ):
        self.settings = settings or get_db_settings()
        self.db_manager = db_manager or get_db_manager()

    def _assert_read_only(self, query: str) -> None:
        """Guards against accidental SQL mutation attempts."""
        cleaned = query.strip()
        # Find first word
        first_token = cleaned.split()[0].upper() if cleaned else ""
        if first_token not in ("SELECT", "WITH"):
            raise PermissionViolationError(
                f"Security Guardrail: ExhibitorReaderRepository only permits SELECT queries. Attempted: {first_token}"
            )
        if MUTATING_SQL_PATTERN.search(cleaned):
            # Check if it's within a SELECT or genuine mutation
            # Specifically reject any statement with INSERT, UPDATE, DELETE, DROP, TRUNCATE
            raise PermissionViolationError(
                "Security Guardrail: Mutation keywords are forbidden in read-only repository queries."
            )

    def _row_to_model(self, row: Dict[str, Any], source_job_ids: Optional[List[str]] = None) -> ExhibitorReadModel:
        """Converts raw dictionary row into immutable ExhibitorReadModel."""
        jobs = source_job_ids or []
        job_id = row.get("job_id")
        if job_id and str(job_id) not in jobs:
            jobs.append(str(job_id))

        first_seen = row.get("first_seen_job_id")
        if first_seen and str(first_seen) not in jobs:
            jobs.append(str(first_seen))

        last_seen = row.get("last_seen_job_id")
        if last_seen and str(last_seen) not in jobs:
            jobs.append(str(last_seen))

        raw_emails = row.get("emails")
        parsed_emails: List[str] = []
        if isinstance(raw_emails, list):
            parsed_emails = [str(x).strip() for x in raw_emails if str(x).strip()]

        raw_category = row.get("category")
        if isinstance(raw_category, list):
            clean_category = ", ".join(str(x).strip() for x in raw_category if str(x).strip()) or None
        elif raw_category is not None:
            clean_category = str(raw_category).strip() or None
        else:
            clean_category = None

        return ExhibitorReadModel(
            id=str(row["id"]),
            company_name=row["company_name"],
            normalized_company_name=row.get("normalized_company_name") or row["company_name"].strip().lower(),
            website=row.get("website"),
            normalized_website=row.get("normalized_website"),
            country=row.get("country"),
            city=row.get("city"),
            state=row.get("state"),
            description=row.get("description"),
            category=clean_category,
            booth=row.get("booth") or row.get("booth_at_job"),
            hall=row.get("hall") or row.get("hall_at_job"),
            detail_url=row.get("detail_url") or row.get("detail_url_at_job"),
            email=row.get("email"),
            emails=parsed_emails,
            address=row.get("address"),
            source_url=row.get("source_url"),
            source_job_ids=jobs,
        )

    def get_exhibitor_by_id(self, exhibitor_id: str) -> Optional[ExhibitorReadModel]:
        """
        Retrieves a single master exhibitor by stable primary key UUID.
        Returns None if not found (or raises if failure_policy is STRICT).
        """
        if not exhibitor_id or not isinstance(exhibitor_id, str):
            raise InvalidTargetError("Exhibitor ID must be a non-empty string UUID.")

        query = f"""
        SELECT 
            e.id, e.company_name, e.normalized_company_name, e.website, e.normalized_website,
            e.country, e.city, e.state, e.description, e.category, e.booth, e.hall, e.detail_url,
            e.email, e.emails, e.address, e.source_url,
            e.first_seen_job_id, e.last_seen_job_id
        FROM {self.settings.readonly_schema}.exhibitors e
        WHERE e.id = %s;
        """
        self._assert_read_only(query)

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (exhibitor_id,))
                    row = cur.fetchone()
                    if not row:
                        return None

                    # Also fetch all scrape_jobs where this exhibitor was discovered
                    cur.execute(
                        f"""
                        SELECT job_id 
                        FROM {self.settings.readonly_schema}.scrape_job_exhibitors
                        WHERE exhibitor_id = %s;
                        """,
                        (exhibitor_id,),
                    )
                    job_rows = cur.fetchall()
                    source_jobs = [str(r["job_id"]) for r in job_rows]
                    return self._row_to_model(row, source_job_ids=source_jobs)

        except Exception as exc:
            err_msg = f"Failed querying exhibitor {exhibitor_id}: {exc}"
            logger.warning(err_msg)
            if self.settings.failure_policy == FailurePolicy.STRICT:
                raise DatabaseConnectionError(err_msg) from exc
            return None

    def get_exhibitors_by_scrape_job_id(
        self,
        job_id: str,
        filter_criteria: Optional[RetrievalFilter] = None,
    ) -> List[ExhibitorReadModel]:
        """
        Retrieves all exhibitors discovered in a given scrape job using the junction table.
        Guarantees retrieval of all exhibitors present at the event, including those first
        discovered in earlier jobs.
        """
        if not job_id or not isinstance(job_id, str):
            raise InvalidTargetError("Scrape job ID must be a non-empty string UUID.")

        f = filter_criteria or RetrievalFilter()

        website_clause = "AND e.website IS NOT NULL AND TRIM(e.website) != ''" if f.require_website else ""
        limit_clause = f"LIMIT {int(f.limit)}" if f.limit else ""
        offset_clause = f"OFFSET {int(f.offset)}" if f.offset else ""

        query = f"""
        SELECT 
            e.id, e.company_name, e.normalized_company_name, e.website, e.normalized_website,
            e.country, e.city, e.state, e.description,
            sje.booth_at_job, sje.hall_at_job, sje.detail_url_at_job, sje.job_id,
            e.email, e.emails, e.address, e.source_url,
            e.first_seen_job_id, e.last_seen_job_id
        FROM {self.settings.readonly_schema}.scrape_job_exhibitors sje
        JOIN {self.settings.readonly_schema}.exhibitors e ON sje.exhibitor_id = e.id
        WHERE sje.job_id = %s
        {website_clause}
        ORDER BY sje.id ASC
        {limit_clause} {offset_clause};
        """
        self._assert_read_only(query)

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (job_id,))
                    rows = cur.fetchall()
                    return [self._row_to_model(r, source_job_ids=[job_id]) for r in rows]

        except Exception as exc:
            err_msg = f"Failed querying exhibitors for job {job_id}: {exc}"
            logger.warning(err_msg)
            if self.settings.failure_policy == FailurePolicy.STRICT:
                raise DatabaseConnectionError(err_msg) from exc
            return []

    def get_exhibitors_by_ids(
        self,
        exhibitor_ids: Sequence[str],
        filter_criteria: Optional[RetrievalFilter] = None,
    ) -> List[ExhibitorReadModel]:
        """
        Batch retrieval of exhibitors by a list of UUIDs.
        Deduplicates input UUIDs and preserves stable ordering.
        """
        if not exhibitor_ids:
            return []

        # Deduplicate input IDs while preserving order
        unique_ids = []
        seen = set()
        for eid in exhibitor_ids:
            clean_id = str(eid).strip()
            if clean_id and clean_id not in seen:
                seen.add(clean_id)
                unique_ids.append(clean_id)

        f = filter_criteria or RetrievalFilter()
        website_clause = "AND e.website IS NOT NULL AND TRIM(e.website) != ''" if f.require_website else ""

        query = f"""
        SELECT 
            e.id, e.company_name, e.normalized_company_name, e.website, e.normalized_website,
            e.country, e.city, e.state, e.description, e.category, e.booth, e.hall, e.detail_url,
            e.email, e.emails, e.address, e.source_url,
            e.first_seen_job_id, e.last_seen_job_id
        FROM {self.settings.readonly_schema}.exhibitors e
        WHERE e.id = ANY(%s)
        {website_clause};
        """
        self._assert_read_only(query)

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (unique_ids,))
                    rows = cur.fetchall()
                    return [self._row_to_model(r) for r in rows]

        except Exception as exc:
            err_msg = f"Failed querying exhibitors batch: {exc}"
            logger.warning(err_msg)
            if self.settings.failure_policy == FailurePolicy.STRICT:
                raise DatabaseConnectionError(err_msg) from exc
            return []

    def find_sibling_websites(
        self,
        normalized_company_name: str,
        exclude_exhibitor_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Read-only lookup for other Agent 1 exhibitor records sharing the same
        normalized_company_name that already possess a website URL, returning
        identity attributes (country, city, state, address, email) for verification.
        """
        if not normalized_company_name or not normalized_company_name.strip():
            return []

        query = f"""
        SELECT DISTINCT ON (COALESCE(NULLIF(TRIM(e.normalized_website), ''), TRIM(e.website)))
            e.id::text AS exhibitor_id,
            e.company_name,
            COALESCE(NULLIF(TRIM(e.normalized_website), ''), TRIM(e.website)) AS candidate_url,
            e.country,
            e.city,
            e.state,
            e.address,
            e.email
        FROM {self.settings.readonly_schema}.exhibitors e
        WHERE e.normalized_company_name = %s
          AND e.website IS NOT NULL AND TRIM(e.website) != ''
          AND (%s IS NULL OR e.id::text != %s)
        LIMIT 5;
        """
        self._assert_read_only(query)
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (normalized_company_name.strip().lower(), exclude_exhibitor_id, exclude_exhibitor_id))
                    return [dict(r) for r in cur.fetchall() if r.get("candidate_url")]
        except Exception as exc:
            logger.debug("Sibling website lookup failed for '%s': %s", normalized_company_name, exc)
            return []

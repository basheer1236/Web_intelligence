"""
app/db/repository_writer.py
Milestone 4.4.4.2: Idempotent persistence service for website crawling results,
company profiles, enrichment jobs, child tables, and error audits in website_intel.
Strictly restricted to website_intel tables with zero mutations against exhibitor_scraper.
"""

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, List, Optional, Tuple
import uuid

from app.config import DatabaseRole, DatabaseSettings, get_db_settings
from app.core.exceptions import (
    DatabaseConnectionError,
    DatabaseQueryError,
    FencingError,
    JobMismatchError,
    OwnershipViolationError,
    PayloadValidationError,
    PermissionViolationError,
    PersistenceIntegrityError,
    SecurityViolationError,
    SequenceCollisionError,
)
from app.crawler.models import CrawledPageResult, CrawlJobSummary
from app.db.connection import DatabaseManager, get_db_manager
from app.db.contracts import (
    CrawlTelemetryBatch,
    JobFencingToken,
    ProfileFinalizationRequest,
    RequestType,
    uuid_to_lock_key,
    validate_url_against_canonical_origin,
)
from app.intelligence.extractors.technology_extractor import TechnologyExtractor

logger = logging.getLogger(__name__)


class IntelRepositoryWriter:
    """
    Persistence service writing strictly to website_intel schema.
    Guarantees idempotency, lease fencing, monotonic profile promotion,
    and scoped child-table snapshot synchronization.
    """

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        settings: Optional[DatabaseSettings] = None,
    ):
        self.settings = settings or get_db_settings()
        self.db_manager = db_manager or get_db_manager()

    def _assert_website_intel_target(self, query: str) -> None:
        """Security guardrail: ensures mutations target only website_intel schema."""
        query_upper = query.upper()
        if "EXHIBITOR_SCRAPER" in query_upper and any(
            mut in query_upper for mut in ("INSERT INTO", "UPDATE ", "DELETE FROM", "ALTER TABLE", "DROP TABLE")
        ):
            raise PermissionViolationError(
                "Security Guardrail: Mutations to exhibitor_scraper schema are strictly forbidden."
            )

    # =========================================================================
    # PHASE D: JOB COORDINATION AND IDEMPOTENCY
    # =========================================================================

    def create_or_attach_enrichment_job(
        self,
        exhibitor_id: str,
        request_type: str = "NORMAL",
        operation_id: Optional[str] = None,
        target_url: Optional[str] = None,
        canonical_origin: Optional[str] = None,
        parent_job_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[JobFencingToken, str]:
        """
        Coordinates single-exhibitor enrichment execution.
        Enforces:
        - Exactly one active normal job (PENDING or RUNNING).
        - At most one queued forced refresh job.
        - Stale lease recovery for expired RUNNING jobs.
        - Monotonic request sequencing.
        - Subscriber attachment for concurrent requests.
        Returns (JobFencingToken, action_taken).
        """
        if not exhibitor_id:
            raise ValueError("exhibitor_id must be provided")

        op_id = operation_id or str(uuid.uuid4())
        req_type = request_type.upper()
        if req_type not in ("NORMAL", "FORCED"):
            raise ValueError(f"Invalid request_type: {request_type}")

        lock_key = uuid_to_lock_key(exhibitor_id)

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    # 1. Acquire advisory lock on exhibitor hash to serialize job creation
                    cur.execute("SELECT pg_advisory_xact_lock(%s);", (lock_key,))

                    # 2. Check for existing active normal job (PENDING or RUNNING)
                    cur.execute(
                        """
                        SELECT id, exhibitor_id, request_type, status, request_sequence,
                               worker_id, lease_token, lease_expires_at, canonical_origin
                        FROM website_intel.enrichment_jobs
                        WHERE exhibitor_id = %s AND status IN ('PENDING', 'RUNNING')
                        FOR UPDATE;
                        """,
                        (exhibitor_id,),
                    )
                    active_job = cur.fetchone()

                    # Stale lease recovery: if active job is RUNNING but lease is expired (>10s past), fail it
                    if active_job and active_job["status"] == "RUNNING":
                        lease_exp = active_job.get("lease_expires_at")
                        now_utc = datetime.now(timezone.utc)
                        if lease_exp and lease_exp.tzinfo is None:
                            lease_exp = lease_exp.replace(tzinfo=timezone.utc)
                        if lease_exp and lease_exp < (now_utc - timedelta(seconds=10)):
                            stale_jid = str(active_job["id"])
                            cur.execute(
                                """
                                UPDATE website_intel.enrichment_jobs
                                SET status = 'FAILED',
                                    error_summary = 'Job lease expired while in RUNNING state without completion',
                                    finished_at = NOW()
                                WHERE id = %s;
                                """,
                                (stale_jid,),
                            )
                            cur.execute(
                                """
                                INSERT INTO website_intel.enrichment_errors (
                                    job_id, exhibitor_id, error_stage, error_code, error_message, retryable, created_at
                                ) VALUES (%s, %s, 'CRAWLING', 'LEASE_TIMEOUT', 'Job lease expired while in RUNNING state without completion', TRUE, NOW());
                                """,
                                (stale_jid, exhibitor_id),
                            )
                            active_job = None

                    # 3. Check for existing queued forced job
                    cur.execute(
                        """
                        SELECT id, exhibitor_id, request_type, status, request_sequence,
                               worker_id, lease_token, lease_expires_at, canonical_origin
                        FROM website_intel.enrichment_jobs
                        WHERE exhibitor_id = %s AND status = 'QUEUED_FORCED'
                        FOR UPDATE;
                        """,
                        (exhibitor_id,),
                    )
                    queued_forced_job = cur.fetchone()

                    # CASE 1: No active job exists
                    if not active_job:
                        cur.execute("SELECT nextval('website_intel.enrichment_request_seq') AS seq;")
                        req_seq = cur.fetchone()["seq"]
                        job_id = str(uuid.uuid4())

                        cur.execute(
                            """
                            INSERT INTO website_intel.enrichment_jobs (
                                id, exhibitor_id, request_type, status, total_targets,
                                request_sequence, target_url, canonical_origin, parent_job_id, config, created_at
                            ) VALUES (
                                %s, %s, %s, 'PENDING', 1,
                                %s, %s, %s, %s, %s::jsonb, NOW()
                            );
                            """,
                            (job_id, exhibitor_id, req_type, req_seq, target_url, canonical_origin, parent_job_id, json.dumps(config or {})),
                        )

                        cur.execute(
                            """
                            INSERT INTO website_intel.enrichment_subscribers (
                                job_id, operation_id, request_type, subscribed_at
                            ) VALUES (%s, %s, %s, NOW())
                            ON CONFLICT (job_id, operation_id) DO NOTHING;
                            """,
                            (job_id, op_id, req_type),
                        )

                        token = JobFencingToken(
                            job_id=job_id,
                            exhibitor_id=exhibitor_id,
                            worker_id="",
                            lease_token=str(uuid.uuid4()),
                            lease_expires_at=datetime.now(timezone.utc),
                            request_sequence=req_seq,
                            canonical_origin=canonical_origin or "",
                        )
                        conn.commit()
                        return token, "CREATED"

                    # CASE 2: Active job is PENDING
                    if active_job["status"] == "PENDING":
                        job_id = str(active_job["id"])
                        action = "ATTACHED_PENDING"

                        if req_type == "FORCED" and active_job["request_type"] != "FORCED":
                            cur.execute(
                                "UPDATE website_intel.enrichment_jobs SET request_type = 'FORCED' WHERE id = %s;",
                                (job_id,),
                            )
                            action = "UPGRADED_PENDING"

                        cur.execute(
                            """
                            INSERT INTO website_intel.enrichment_subscribers (
                                job_id, operation_id, request_type, subscribed_at
                            ) VALUES (%s, %s, %s, NOW())
                            ON CONFLICT (job_id, operation_id) DO NOTHING;
                            """,
                            (job_id, op_id, req_type),
                        )

                        token = JobFencingToken(
                            job_id=job_id,
                            exhibitor_id=str(active_job["exhibitor_id"]),
                            worker_id=active_job.get("worker_id") or "",
                            lease_token=str(active_job.get("lease_token") or uuid.uuid4()),
                            lease_expires_at=active_job.get("lease_expires_at") or datetime.now(timezone.utc),
                            request_sequence=active_job["request_sequence"],
                            canonical_origin=active_job.get("canonical_origin") or "",
                        )
                        conn.commit()
                        return token, action

                    # CASE 3: Active job is RUNNING
                    if req_type == "NORMAL":
                        job_id = str(active_job["id"])
                        cur.execute(
                            """
                            INSERT INTO website_intel.enrichment_subscribers (
                                job_id, operation_id, request_type, subscribed_at
                            ) VALUES (%s, %s, %s, NOW())
                            ON CONFLICT (job_id, operation_id) DO NOTHING;
                            """,
                            (job_id, op_id, req_type),
                        )

                        token = JobFencingToken(
                            job_id=job_id,
                            exhibitor_id=str(active_job["exhibitor_id"]),
                            worker_id=active_job.get("worker_id") or "",
                            lease_token=str(active_job.get("lease_token") or uuid.uuid4()),
                            lease_expires_at=active_job.get("lease_expires_at") or datetime.now(timezone.utc),
                            request_sequence=active_job["request_sequence"],
                            canonical_origin=active_job.get("canonical_origin") or "",
                        )
                        conn.commit()
                        return token, "ATTACHED_RUNNING"

                    # CASE 4: Active job is RUNNING and request is FORCED
                    if queued_forced_job:
                        child_job_id = str(queued_forced_job["id"])
                        cur.execute(
                            """
                            INSERT INTO website_intel.enrichment_subscribers (
                                job_id, operation_id, request_type, subscribed_at
                            ) VALUES (%s, %s, %s, NOW())
                            ON CONFLICT (job_id, operation_id) DO NOTHING;
                            """,
                            (child_job_id, op_id, req_type),
                        )

                        token = JobFencingToken(
                            job_id=child_job_id,
                            exhibitor_id=str(queued_forced_job["exhibitor_id"]),
                            worker_id=queued_forced_job.get("worker_id") or "",
                            lease_token=str(queued_forced_job.get("lease_token") or uuid.uuid4()),
                            lease_expires_at=queued_forced_job.get("lease_expires_at") or datetime.now(timezone.utc),
                            request_sequence=queued_forced_job["request_sequence"],
                            canonical_origin=queued_forced_job.get("canonical_origin") or "",
                        )
                        conn.commit()
                        return token, "ATTACHED_QUEUED_FORCED"

                    # Spawn child QUEUED_FORCED job
                    cur.execute("SELECT nextval('website_intel.enrichment_request_seq') AS seq;")
                    child_seq = cur.fetchone()["seq"]
                    child_job_id = str(uuid.uuid4())
                    parent_job_id = str(active_job["id"])

                    cur.execute(
                        """
                        INSERT INTO website_intel.enrichment_jobs (
                            id, exhibitor_id, request_type, status, total_targets,
                            request_sequence, parent_job_id, target_url, canonical_origin, config, created_at
                        ) VALUES (
                            %s, %s, 'FORCED', 'QUEUED_FORCED', 1,
                            %s, %s, %s, %s, %s::jsonb, NOW()
                        );
                        """,
                        (child_job_id, exhibitor_id, child_seq, parent_job_id, target_url, canonical_origin, json.dumps(config or {})),
                    )

                    cur.execute(
                        """
                        INSERT INTO website_intel.enrichment_subscribers (
                            job_id, operation_id, request_type, subscribed_at
                        ) VALUES (%s, %s, %s, NOW())
                        ON CONFLICT (job_id, operation_id) DO NOTHING;
                        """,
                        (child_job_id, op_id, "FORCED"),
                    )

                    token = JobFencingToken(
                        job_id=child_job_id,
                        exhibitor_id=exhibitor_id,
                        worker_id="",
                        lease_token=str(uuid.uuid4()),
                        lease_expires_at=datetime.now(timezone.utc),
                        request_sequence=child_seq,
                        canonical_origin=canonical_origin or "",
                    )
                    conn.commit()
                    return token, "CREATED_QUEUED_FORCED"
        except Exception as exc:
            if isinstance(exc, (FencingError, OwnershipViolationError, JobMismatchError)):
                raise
            raise DatabaseQueryError(f"Failed in create_or_attach_enrichment_job: {exc}") from exc

    def claim_specific_job_lease(
        self,
        job_id: str,
        worker_id: str,
        lease_duration_seconds: int = 300,
    ) -> Optional[JobFencingToken]:
        """
        Worker lease acquisition for a specific job (Tx 1).
        Atomically locks and claims ONLY the requested job_id if it is PENDING
        or an expired RUNNING job.
        Prevents cross-worker job stealing and guarantees that the acquired lease token
        strictly references the requested job_id.
        """
        if not job_id or not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a non-empty string UUID")
        if not worker_id or not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be provided")

        new_lease_token = str(uuid.uuid4())

        query = """
            UPDATE website_intel.enrichment_jobs
            SET status = 'RUNNING',
                worker_id = %s,
                lease_token = %s,
                lease_expires_at = clock_timestamp() + (%s || ' seconds')::interval,
                last_heartbeat_at = clock_timestamp(),
                crawl_started_at = COALESCE(crawl_started_at, clock_timestamp())
            WHERE id = (
                SELECT id
                FROM website_intel.enrichment_jobs
                WHERE id = %s::uuid
                  AND (status = 'PENDING'
                       OR (status = 'RUNNING' AND lease_expires_at < clock_timestamp()))
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id, exhibitor_id, worker_id, lease_token, lease_expires_at,
                      request_sequence, canonical_origin;
        """
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (worker_id.strip(), new_lease_token, lease_duration_seconds, job_id.strip()))
                    row = cur.fetchone()
                    if not row:
                        return None

                    conn.commit()
                    return JobFencingToken(
                        job_id=str(row["id"]),
                        exhibitor_id=str(row["exhibitor_id"]) if row.get("exhibitor_id") else "",
                        worker_id=str(row["worker_id"]),
                        lease_token=str(row["lease_token"]),
                        lease_expires_at=row["lease_expires_at"],
                        request_sequence=row["request_sequence"],
                        canonical_origin=row.get("canonical_origin") or "",
                    )
        except Exception as exc:
            raise DatabaseQueryError(f"Failed in claim_specific_job_lease: {exc}") from exc

    def claim_job_lease(
        self,
        worker_id: str,
        lease_duration_seconds: int = 300,
    ) -> Optional[JobFencingToken]:
        """
        Worker lease acquisition (Tx 1).
        Selects next pending or expired job using FOR UPDATE SKIP LOCKED.
        Allocates fresh lease token and extends lease expiry.
        """
        if not worker_id:
            raise ValueError("worker_id must be provided")

        new_lease_token = str(uuid.uuid4())

        query = """
            UPDATE website_intel.enrichment_jobs
            SET status = 'RUNNING',
                worker_id = %s,
                lease_token = %s,
                lease_expires_at = clock_timestamp() + (%s || ' seconds')::interval,
                last_heartbeat_at = clock_timestamp(),
                crawl_started_at = COALESCE(crawl_started_at, clock_timestamp())
            WHERE id = (
                SELECT id
                FROM website_intel.enrichment_jobs
                WHERE status = 'PENDING'
                   OR (status = 'RUNNING' AND lease_expires_at < clock_timestamp())
                ORDER BY created_at ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            RETURNING id, exhibitor_id, worker_id, lease_token, lease_expires_at,
                      request_sequence, canonical_origin;
        """
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (worker_id, new_lease_token, lease_duration_seconds))
                    row = cur.fetchone()
                    if not row:
                        return None

                    conn.commit()
                    return JobFencingToken(
                        job_id=str(row["id"]),
                        exhibitor_id=str(row["exhibitor_id"]) if row.get("exhibitor_id") else "",
                        worker_id=str(row["worker_id"]),
                        lease_token=str(row["lease_token"]),
                        lease_expires_at=row["lease_expires_at"],
                        request_sequence=row["request_sequence"],
                        canonical_origin=row.get("canonical_origin") or "",
                    )
        except Exception as exc:
            raise DatabaseQueryError(f"Failed in claim_job_lease: {exc}") from exc

    def recover_expired_running_jobs(self, grace_seconds: int = 10) -> int:
        """
        Idempotently recovers orphaned RUNNING jobs whose worker lease has expired
        (e.g. after an unexpected server restart or worker crash).
        Uses FOR UPDATE SKIP LOCKED so active workers or concurrent startups never collide.
        Returns the number of jobs transitioned to FAILED.
        """
        if not self.settings.enabled:
            return 0

        safe_grace = max(0, int(grace_seconds))
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        WITH expired AS (
                            SELECT id, exhibitor_id
                            FROM website_intel.enrichment_jobs
                            WHERE status = 'RUNNING'
                              AND lease_expires_at IS NOT NULL
                              AND lease_expires_at < (clock_timestamp() - make_interval(secs => %s))
                            FOR UPDATE SKIP LOCKED
                        ),
                        updated AS (
                            UPDATE website_intel.enrichment_jobs j
                            SET status = 'FAILED',
                                error_summary = COALESCE(j.error_summary, 'Job lease expired while in RUNNING state (recovered)'),
                                finished_at = COALESCE(j.finished_at, NOW())
                            FROM expired
                            WHERE j.id = expired.id
                            RETURNING j.id, j.exhibitor_id
                        )
                        INSERT INTO website_intel.enrichment_errors (
                            job_id, exhibitor_id, error_stage, error_code, error_message, retryable, created_at
                        )
                        SELECT id, exhibitor_id, 'CRAWLING', 'LEASE_TIMEOUT',
                               'Job lease expired while in RUNNING state (recovered)', TRUE, NOW()
                        FROM updated
                        RETURNING job_id;
                        """,
                        (safe_grace,),
                    )
                    recovered = cur.fetchall()
                    conn.commit()
                    count = len(recovered)
                    if count > 0:
                        logger.warning("Recovered %d expired RUNNING enrichment job(s) to FAILED.", count)
                    return count
        except Exception as exc:
            logger.warning("Stale job recovery skipped or failed: %s", exc)
            return 0

    # =========================================================================
    # PHASE E: FENCED CRAWLER TELEMETRY PERSISTENCE (Tx 2)
    # =========================================================================

    def persist_crawled_pages_fenced(self, batch: CrawlTelemetryBatch) -> int:
        """
        Persists crawl telemetry under strict lease fencing and canonical origin boundary validation.
        Guarantees:
        - Post-lock lease expiry validation.
        - Token, worker, exhibitor, and origin validation.
        - Fail-closed boundary check preventing prefix hijacking.
        - Set-based persistence verification.
        Returns count of persisted pages.
        """
        if not batch.pages:
            return 0

        # Preflight application-level validations
        if not batch.worker_id or not batch.lease_token:
            raise FencingError("Worker ID and Lease Token must be non-null")

        seen_urls = set()
        for page in batch.pages:
            if page.url in seen_urls:
                raise PayloadValidationError(f"Duplicate URL in telemetry batch: {page.url}")
            seen_urls.add(page.url)

            if batch.canonical_origin and not validate_url_against_canonical_origin(page.url, batch.canonical_origin):
                raise SecurityViolationError(
                    f"Page URL {page.url} crosses canonical origin boundary {batch.canonical_origin}"
                )

        lock_key = uuid_to_lock_key(batch.exhibitor_id)

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    # 1. Advisory Lock
                    cur.execute("SELECT pg_advisory_xact_lock(%s);", (lock_key,))

                    # 2. Lock Job Row and Validate Fencing
                    cur.execute(
                        """
                        SELECT id, exhibitor_id, worker_id, lease_token, status,
                               lease_expires_at, canonical_origin
                        FROM website_intel.enrichment_jobs
                        WHERE id = %s
                        FOR UPDATE;
                        """,
                        (batch.job_id,),
                    )
                    job_row = cur.fetchone()
                    if not job_row:
                        raise FencingError(f"Job {batch.job_id} not found")

                    if job_row["status"] != "RUNNING":
                        raise FencingError(f"Job {batch.job_id} status is {job_row['status']}, expected RUNNING")

                    if str(job_row.get("worker_id")) != batch.worker_id or str(job_row.get("lease_token")) != batch.lease_token:
                        raise FencingError(f"Worker or lease token mismatch for job {batch.job_id}")

                    # Post-lock expiry evaluation
                    cur.execute("SELECT clock_timestamp() AS now_clock;")
                    now_clock = cur.fetchone()["now_clock"]
                    if job_row["lease_expires_at"] <= now_clock:
                        raise FencingError(f"Lease expired at {job_row['lease_expires_at']} (clock: {now_clock})")

                    if str(job_row["exhibitor_id"]) != batch.exhibitor_id:
                        raise FencingError(f"Exhibitor mismatch for job {batch.job_id}")

                    # Fail-closed canonical origin check
                    job_origin = job_row.get("canonical_origin")
                    if not job_origin:
                        raise FencingError(f"Job {batch.job_id} has NULL or empty canonical_origin (Fail-Closed)")

                    # 3. Renew Lease under lock
                    cur.execute(
                        """
                        UPDATE website_intel.enrichment_jobs
                        SET lease_expires_at = clock_timestamp() + interval '300 seconds',
                            last_heartbeat_at = clock_timestamp()
                        WHERE id = %s;
                        """,
                        (batch.job_id,),
                    )

                    # 4. Insert pages with profile_id = NULL
                    insert_query = """
                        INSERT INTO website_intel.crawled_pages (
                            job_id, profile_id, url, page_type, http_status, crawl_depth,
                            content_hash, raw_content_length_bytes, extracted_text_snippet,
                            response_time_ms, crawled_at
                        ) VALUES (
                            %s, NULL, %s, %s, %s, %s,
                            %s, %s, %s,
                            %s, %s
                        )
                        ON CONFLICT (job_id, url) DO UPDATE SET
                            page_type = EXCLUDED.page_type,
                            http_status = EXCLUDED.http_status,
                            crawl_depth = EXCLUDED.crawl_depth,
                            content_hash = EXCLUDED.content_hash,
                            raw_content_length_bytes = EXCLUDED.raw_content_length_bytes,
                            extracted_text_snippet = EXCLUDED.extracted_text_snippet,
                            response_time_ms = EXCLUDED.response_time_ms,
                            crawled_at = EXCLUDED.crawled_at;
                    """
                    for page in batch.pages:
                        cur.execute(
                            insert_query,
                            (
                                batch.job_id,
                                page.url,
                                page.page_type,
                                page.http_status,
                                page.crawl_depth,
                                page.content_hash,
                                page.raw_content_length_bytes,
                                page.extracted_text_snippet,
                                page.response_time_ms,
                                page.crawled_at,
                            ),
                        )

                    # 5. Set-based verification: verify count of stored pages matches batch
                    cur.execute(
                        "SELECT COUNT(*) AS stored_count FROM website_intel.crawled_pages WHERE job_id = %s;",
                        (batch.job_id,),
                    )
                    stored_count = cur.fetchone()["stored_count"]
                    if stored_count < len(batch.pages):
                        raise PersistenceIntegrityError(
                            f"Persistence verification failed: expected >= {len(batch.pages)}, found {stored_count}"
                        )

                conn.commit()
                return len(batch.pages)
        except Exception as exc:
            if isinstance(exc, (FencingError, PayloadValidationError, SecurityViolationError, PersistenceIntegrityError)):
                raise
            raise DatabaseQueryError(f"Failed in persist_crawled_pages_fenced: {exc}") from exc

    # =========================================================================
    # PHASE F, G, H: PROFILE FINALIZATION, PROMOTION, AND SNAPSHOT SYNC (Tx 3)
    # =========================================================================

    def finalize_and_promote_profile(self, req: ProfileFinalizationRequest) -> None:
        """
        Executes Tx 3 Profile Finalization:
        - Fencing and ownership assertions.
        - Monotonic sequence evaluation and recovery.
        - In-place duplicate retry authorization.
        - Profile promotion (`is_latest = true`).
        - Crawled pages linkage (`profile_id = target_profile_id`).
        - Scoped snapshot synchronization for child tables.
        - True evidence-history merging for technologies.
        - Promotion of queued forced refresh job.
        """
        lock_key = uuid_to_lock_key(req.exhibitor_id)

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    # 1. Advisory Lock on Exhibitor Hash
                    cur.execute("SELECT pg_advisory_xact_lock(%s);", (lock_key,))

                    # 2. Lock Job Row and Validate Fencing
                    cur.execute(
                        """
                        SELECT id, exhibitor_id, worker_id, lease_token, status,
                               lease_expires_at, request_sequence, canonical_origin, crawl_started_at
                        FROM website_intel.enrichment_jobs
                        WHERE id = %s
                        FOR UPDATE;
                        """,
                        (req.job_id,),
                    )
                    job_row = cur.fetchone()
                    if not job_row:
                        raise FencingError(f"Job {req.job_id} not found")

                    if job_row["status"] != "RUNNING":
                        raise FencingError(f"Job {req.job_id} status is {job_row['status']}, expected RUNNING")

                    if str(job_row.get("worker_id")) != req.worker_id or str(job_row.get("lease_token")) != req.lease_token:
                        raise FencingError(f"Worker or lease token mismatch for job {req.job_id}")

                    cur.execute("SELECT clock_timestamp() AS now_clock;")
                    now_clock = cur.fetchone()["now_clock"]
                    if job_row["lease_expires_at"] <= now_clock:
                        raise FencingError(f"Lease expired at {job_row['lease_expires_at']} (clock: {now_clock})")

                    if str(job_row["exhibitor_id"]) != req.exhibitor_id:
                        raise FencingError(f"Exhibitor mismatch for job {req.job_id}")

                    incoming_seq = job_row["request_sequence"]

                    # 3. Profile Identity and Ownership Validation
                    cur.execute(
                        """
                        SELECT id, exhibitor_id, job_id, request_sequence, is_latest
                        FROM website_intel.company_profiles
                        WHERE id = %s;
                        """,
                        (req.profile_id,),
                    )
                    existing_by_id = cur.fetchone()
                    if existing_by_id:
                        if str(existing_by_id["exhibitor_id"]) != req.exhibitor_id:
                            raise OwnershipViolationError(f"Profile {req.profile_id} belongs to another exhibitor")
                        if str(existing_by_id["job_id"]) != req.job_id:
                            raise JobMismatchError(f"Profile {req.profile_id} was generated by job {existing_by_id['job_id']}")

                    # Sequence-Collision Check
                    cur.execute(
                        """
                        SELECT id, exhibitor_id, job_id, request_sequence, is_latest
                        FROM website_intel.company_profiles
                        WHERE exhibitor_id = %s AND request_sequence = %s
                        FOR UPDATE;
                        """,
                        (req.exhibitor_id, incoming_seq),
                    )
                    existing_by_seq = cur.fetchone()
                    is_duplicate_retry = False

                    if existing_by_seq:
                        if str(existing_by_seq["job_id"]) != req.job_id:
                            raise SequenceCollisionError(
                                f"Sequence {incoming_seq} for exhibitor {req.exhibitor_id} already claimed by job {existing_by_seq['job_id']}"
                            )
                        target_profile_id = str(existing_by_seq["id"])
                        should_promote = existing_by_seq["is_latest"]
                        is_duplicate_retry = True
                    else:
                        target_profile_id = req.profile_id

                    # 4. Monotonic Sequence and Promotion Decision
                    cur.execute(
                        "SELECT MAX(request_sequence) AS max_seq FROM website_intel.company_profiles WHERE exhibitor_id = %s;",
                        (req.exhibitor_id,),
                    )
                    max_existing_seq = cur.fetchone()["max_seq"]

                    cur.execute(
                        """
                        SELECT id, request_sequence, business_overview FROM website_intel.company_profiles
                        WHERE exhibitor_id = %s AND is_latest = true
                        FOR UPDATE;
                        """,
                        (req.exhibitor_id,),
                    )
                    current_latest = cur.fetchone()
                    current_latest_id = str(current_latest["id"]) if current_latest else None
                    prior_overview = current_latest.get("business_overview") if current_latest else None
                    if isinstance(prior_overview, str):
                        try:
                            prior_overview = json.loads(prior_overview)
                        except Exception:
                            prior_overview = None

                    if not is_duplicate_retry:
                        if max_existing_seq is None or incoming_seq > max_existing_seq:
                            should_promote = True
                        else:
                            should_promote = False
                            # Recovery: if latest flag is missing, restore on maximum sequence
                            if not current_latest and max_existing_seq is not None:
                                cur.execute(
                                    "UPDATE website_intel.company_profiles SET is_latest = true WHERE exhibitor_id = %s AND request_sequence = %s;",
                                    (req.exhibitor_id, max_existing_seq),
                                )

                    # Demote previous latest if promoting a distinct profile
                    if should_promote and current_latest_id and current_latest_id != target_profile_id:
                        cur.execute(
                            "UPDATE website_intel.company_profiles SET is_latest = false WHERE id = %s;",
                            (current_latest_id,),
                        )

                    # Determine version number
                    cur.execute(
                        "SELECT COALESCE(MAX(version_number), 0) + 1 AS next_ver FROM website_intel.company_profiles WHERE exhibitor_id = %s;",
                        (req.exhibitor_id,),
                    )
                    next_version = cur.fetchone()["next_ver"]

                    now_iso = datetime.now(timezone.utc).isoformat()
                    merged_people, eff_tv_status, eff_tv_reason, eff_tv_notes = self._merge_people_for_promotion(
                        prior_overview=prior_overview if isinstance(prior_overview, dict) else None,
                        incoming_people=list(req.people or []),
                        tv_status=str(req.team_verification_status or "MANUAL_CHECK_REQUIRED"),
                        tv_reason=req.team_verification_reason,
                        tv_notes=req.team_verification_notes,
                        now_iso=now_iso,
                    )

                    # Preserve prior date_intelligence when re-enrichment finds 0 new date records
                    prior_date_intel = prior_overview.get("date_intelligence") if isinstance(prior_overview, dict) else None
                    incoming_date_intel = req.date_intelligence if isinstance(req.date_intelligence, dict) else None
                    incoming_date_records = list((incoming_date_intel or {}).get("records") or [])
                    if incoming_date_records:
                        eff_date_intel = incoming_date_intel
                        eff_pub_date = req.website_published_date
                        eff_mod_date = req.website_modified_date
                        eff_copy_notice = req.copyright_notice
                        eff_copy_year = req.copyright_year
                    elif isinstance(prior_date_intel, dict) and prior_date_intel.get("records"):
                        eff_date_intel = prior_date_intel
                        eff_pub_date = req.website_published_date or (prior_overview or {}).get("website_published_date")
                        eff_mod_date = req.website_modified_date or (prior_overview or {}).get("website_modified_date")
                        eff_copy_notice = req.copyright_notice or (prior_overview or {}).get("copyright_notice")
                        eff_copy_year = req.copyright_year or (prior_overview or {}).get("copyright_year")
                    else:
                        eff_date_intel = incoming_date_intel
                        eff_pub_date = req.website_published_date or ((prior_overview or {}).get("website_published_date") if isinstance(prior_overview, dict) else None)
                        eff_mod_date = req.website_modified_date or ((prior_overview or {}).get("website_modified_date") if isinstance(prior_overview, dict) else None)
                        eff_copy_notice = req.copyright_notice or ((prior_overview or {}).get("copyright_notice") if isinstance(prior_overview, dict) else None)
                        eff_copy_year = req.copyright_year or ((prior_overview or {}).get("copyright_year") if isinstance(prior_overview, dict) else None)

                    # Preserve prior company_evidence when re-enrichment finds no new evidence
                    prior_company_ev = prior_overview.get("company_evidence") if isinstance(prior_overview, dict) else None
                    incoming_company_ev = req.company_evidence if isinstance(req.company_evidence, dict) else None
                    eff_company_ev = incoming_company_ev if incoming_company_ev else prior_company_ev

                    # 5. Insert or Update Profile (Conforming strictly to canonical Neon schema)
                    business_overview = {
                        "summary_250": req.summary_250,
                        "summary_1000": req.summary_1000,
                        "company_type": req.company_type,
                        "primary_industry": req.primary_industry,
                        "business_model": req.business_model,
                        "target_market": req.target_market,
                        "industries_served": req.industries_served,
                        "data_points_count": req.data_points_count,
                        "website_published_date": eff_pub_date,
                        "website_modified_date": eff_mod_date,
                        "copyright_notice": eff_copy_notice,
                        "copyright_year": eff_copy_year,
                        "date_intelligence": eff_date_intel,
                        "company_evidence": eff_company_ev,
                        "server_signature": req.server_signature,
                        "people": merged_people,
                        "js_rendering_suspected": bool(req.js_rendering_suspected),
                        "js_shell_indicators": list(req.js_shell_indicators or []),
                        "extraction_source": str(req.extraction_source or "http"),
                        "fallback_triggered": bool(req.fallback_triggered),
                        "fallback_reason": req.fallback_reason,
                        "fallback_succeeded": bool(req.fallback_succeeded),
                        "fallback_error": req.fallback_error,
                        "rendering_duration_ms": int(req.rendering_duration_ms or 0),
                        "team_verification_status": eff_tv_status,
                        "team_verification_reason": eff_tv_reason,
                        "team_verification_notes": eff_tv_notes,
                        "data_quality": req.data_quality,
                        "technical_issues": list(req.technical_issues or []),
                    }

                    target_markets_list = [s.strip() for s in req.target_market.split(",") if s.strip()] if req.target_market else []
                    industries_served_list = [s.strip() for s in req.industries_served.split(",") if s.strip()] if req.industries_served else []

                    comp_score = round(float(req.metadata_completeness if req.metadata_completeness is not None else 0.0), 2)
                    conf_score = round(float(req.confidence_score if req.confidence_score is not None else 0.0), 2)

                    profile_upsert_sql = """
                        INSERT INTO website_intel.company_profiles (
                            id, exhibitor_id, job_id, request_sequence,
                            declared_name, legal_name, geographic_scope,
                            business_overview, target_markets, industries_served,
                            completeness_score, confidence_score,
                            canonical_origin, final_website_url, version_number, is_latest, created_at
                        ) VALUES (
                            %s, %s, %s, %s,
                            %s, %s, %s,
                            %s::jsonb, %s::jsonb, %s::jsonb,
                            %s, %s,
                            %s, %s, %s, %s, NOW()
                        )
                        ON CONFLICT (id) DO UPDATE SET
                            declared_name = EXCLUDED.declared_name,
                            legal_name = EXCLUDED.legal_name,
                            geographic_scope = EXCLUDED.geographic_scope,
                            business_overview = EXCLUDED.business_overview,
                            target_markets = EXCLUDED.target_markets,
                            industries_served = EXCLUDED.industries_served,
                            completeness_score = EXCLUDED.completeness_score,
                            confidence_score = EXCLUDED.confidence_score,
                            canonical_origin = EXCLUDED.canonical_origin,
                            final_website_url = EXCLUDED.final_website_url,
                            is_latest = EXCLUDED.is_latest;
                    """
                    cur.execute(
                        profile_upsert_sql,
                        (
                            target_profile_id,
                            req.exhibitor_id,
                            req.job_id,
                            incoming_seq,
                            req.declared_name,
                            req.legal_name,
                            req.geographic_scope,
                            json.dumps(business_overview),
                            json.dumps(target_markets_list),
                            json.dumps(industries_served_list),
                            comp_score,
                            conf_score,
                            req.canonical_origin,
                            req.final_website_url,
                            next_version,
                            should_promote,
                        ),
                    )

                    # 6. Link Crawled Pages to target profile
                    cur.execute(
                        "UPDATE website_intel.crawled_pages SET profile_id = %s WHERE job_id = %s AND profile_id IS NULL;",
                        (target_profile_id, req.job_id),
                    )

                    # 7. Scoped Child-Table Snapshot Synchronization (None = Skip/Preserve, [] = Clear Snapshot)
                    if req.industries is not None:
                        self._sync_company_industries(cur, target_profile_id, req.industries)
                    if req.products is not None:
                        self._sync_company_products(cur, target_profile_id, req.products)
                    if req.contacts is not None:
                        self._sync_company_contacts(cur, target_profile_id, req.contacts)
                    if req.locations is not None:
                        self._sync_company_locations(cur, target_profile_id, req.locations)

                    # 8. True Technology Evidence Merging (None = Skip/Preserve)
                    if req.technologies is not None:
                        self._merge_technology_stacks(cur, target_profile_id, req.technologies)

                    # 9. Finalize Job
                    cur.execute(
                        """
                        UPDATE website_intel.enrichment_jobs
                        SET status = 'COMPLETED',
                            finished_at = clock_timestamp(),
                            duration_seconds = ROUND(EXTRACT(EPOCH FROM (clock_timestamp() - crawl_started_at))::NUMERIC, 2),
                            successfully_enriched = 1,
                            failed_enrichment = 0
                        WHERE id = %s;
                        """,
                        (req.job_id,),
                    )

                    # 10. Atomically Promote Queued Forced Job (if exists)
                    cur.execute(
                        """
                        UPDATE website_intel.enrichment_jobs
                        SET status = 'PENDING',
                            parent_job_id = NULL
                        WHERE parent_job_id = %s AND status = 'QUEUED_FORCED';
                        """,
                        (req.job_id,),
                    )

                conn.commit()
        except Exception as exc:
            if isinstance(exc, (FencingError, OwnershipViolationError, JobMismatchError, SequenceCollisionError)):
                raise
            raise DatabaseQueryError(f"Failed in finalize_and_promote_profile: {exc}") from exc

    def _sync_company_industries(self, cur, profile_id: str, industries: List[Any]) -> None:
        """Scoped snapshot synchronization for company_industries."""
        incoming_vids = [ind.vertical_id for ind in industries]
        if incoming_vids:
            cur.execute(
                """
                DELETE FROM website_intel.company_industries
                WHERE profile_id = %s
                  AND NOT (vertical_id = ANY(%s));
                """,
                (profile_id, incoming_vids),
            )
        else:
            cur.execute("DELETE FROM website_intel.company_industries WHERE profile_id = %s;", (profile_id,))

        for ind in industries:
            cur.execute(
                """
                INSERT INTO website_intel.company_industries (
                    profile_id, vertical_id, vertical_name, classification_type,
                    is_primary, confidence_score, evidence_history, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
                ON CONFLICT (profile_id, vertical_id) DO UPDATE SET
                    vertical_name = EXCLUDED.vertical_name,
                    classification_type = EXCLUDED.classification_type,
                    is_primary = EXCLUDED.is_primary,
                    confidence_score = EXCLUDED.confidence_score,
                    evidence_history = EXCLUDED.evidence_history;
                """,
                (
                    profile_id,
                    ind.vertical_id,
                    ind.vertical_name,
                    ind.classification_type,
                    ind.is_primary,
                    ind.confidence_score,
                    json.dumps(ind.evidence_history),
                ),
            )

    def _sync_company_products(self, cur, profile_id: str, products: List[Any]) -> None:
        """Scoped snapshot synchronization for company_products."""
        incoming_keys = [(p.product_name, p.offering_type) for p in products]
        if incoming_keys:
            # Delete stale offerings not in incoming list for this profile
            cur.execute("SELECT product_name, offering_type FROM website_intel.company_products WHERE profile_id = %s;", (profile_id,))
            existing = [(r["product_name"], r["offering_type"]) for r in cur.fetchall()]
            for name, otype in existing:
                if (name, otype) not in incoming_keys:
                    cur.execute(
                        "DELETE FROM website_intel.company_products WHERE profile_id = %s AND product_name = %s AND offering_type = %s;",
                        (profile_id, name, otype),
                    )
        else:
            cur.execute("DELETE FROM website_intel.company_products WHERE profile_id = %s;", (profile_id,))

        for p in products:
            cur.execute(
                """
                INSERT INTO website_intel.company_products (
                    profile_id, product_name, offering_type, ownership, description,
                    category, sku, confidence_score, evidence_history, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
                ON CONFLICT (profile_id, product_name, offering_type) DO UPDATE SET
                    ownership = EXCLUDED.ownership,
                    description = EXCLUDED.description,
                    category = EXCLUDED.category,
                    sku = EXCLUDED.sku,
                    confidence_score = EXCLUDED.confidence_score,
                    evidence_history = EXCLUDED.evidence_history;
                """,
                (
                    profile_id,
                    p.product_name,
                    p.offering_type,
                    p.ownership,
                    p.description,
                    p.category,
                    p.sku,
                    p.confidence_score,
                    json.dumps(p.evidence_history),
                ),
            )

    def _sync_company_contacts(self, cur, profile_id: str, contacts: List[Any]) -> None:
        """Scoped snapshot synchronization for company_contacts with canonical pre-deduplication."""
        from app.intelligence.extractors.contact_normalizer import (
            canonicalize_email,
            canonicalize_phone_key,
            canonicalize_social_key,
            choose_preferred_phone_display,
            infer_country_context,
        )

        phone_vals = [
            c.contact_value for c in contacts
            if getattr(c, "contact_type", "").upper() == "PHONE" and getattr(c, "contact_value", None)
        ]
        country_ctx = infer_country_context(phones=phone_vals)

        deduped_map: Dict[tuple, Any] = {}
        for c in contacts:
            ctype = (getattr(c, "contact_type", "") or "").upper()
            cval = (getattr(c, "contact_value", "") or "").strip()
            if not ctype or not cval:
                continue

            if ctype == "EMAIL":
                canon_val = canonicalize_email(cval) or cval.lower()
                key = ("EMAIL", canon_val)
            elif ctype == "PHONE":
                canon_val = cval
                pk = canonicalize_phone_key(cval, country_context=country_ctx)
                key = ("PHONE", pk or cval)
            elif ctype == "SOCIAL":
                canon_val = canonicalize_social_key(cval) or cval
                key = ("SOCIAL", canon_val)
            else:
                canon_val = cval
                key = (ctype, cval.lower())

            if key not in deduped_map:
                deduped_map[key] = c.model_copy(update={"contact_value": canon_val, "evidence_history": list(c.evidence_history or [])})
            else:
                existing = deduped_map[key]
                merged_val = choose_preferred_phone_display(existing.contact_value, canon_val) if ctype == "PHONE" else existing.contact_value
                merged_ev = list(existing.evidence_history or [])
                seen_ev = {json.dumps(e, sort_keys=True, default=str) for e in merged_ev}
                for ev in (c.evidence_history or []):
                    ev_sig = json.dumps(ev, sort_keys=True, default=str)
                    if ev_sig not in seen_ev:
                        seen_ev.add(ev_sig)
                        merged_ev.append(ev)
                deduped_map[key] = existing.model_copy(
                    update={
                        "contact_value": merged_val,
                        "sub_type": existing.sub_type or c.sub_type,
                        "confidence_score": max(float(existing.confidence_score), float(c.confidence_score)),
                        "is_contact_page": bool(existing.is_contact_page or c.is_contact_page),
                        "evidence_history": merged_ev,
                    }
                )

        deduped_contacts = list(deduped_map.values())
        incoming_keys = [(c.contact_type, c.contact_value) for c in deduped_contacts]
        if incoming_keys:
            cur.execute("SELECT contact_type, contact_value FROM website_intel.company_contacts WHERE profile_id = %s;", (profile_id,))
            existing = [(r["contact_type"], r["contact_value"]) for r in cur.fetchall()]
            for ctype, cval in existing:
                if (ctype, cval) not in incoming_keys:
                    cur.execute(
                        "DELETE FROM website_intel.company_contacts WHERE profile_id = %s AND contact_type = %s AND contact_value = %s;",
                        (profile_id, ctype, cval),
                    )
        else:
            cur.execute("DELETE FROM website_intel.company_contacts WHERE profile_id = %s;", (profile_id,))

        for c in deduped_contacts:
            cur.execute(
                """
                INSERT INTO website_intel.company_contacts (
                    profile_id, contact_type, contact_value, sub_type, confidence_score,
                    is_contact_page, evidence_history, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
                ON CONFLICT (profile_id, contact_type, contact_value) DO UPDATE SET
                    sub_type = EXCLUDED.sub_type,
                    confidence_score = EXCLUDED.confidence_score,
                    is_contact_page = EXCLUDED.is_contact_page,
                    evidence_history = EXCLUDED.evidence_history;
                """,
                (
                    profile_id,
                    c.contact_type,
                    c.contact_value,
                    c.sub_type,
                    c.confidence_score,
                    c.is_contact_page,
                    json.dumps(c.evidence_history),
                ),
            )

    def _sync_company_locations(self, cur, profile_id: str, locations: List[Any]) -> None:
        """Scoped snapshot synchronization for company_locations."""
        incoming_addrs = [loc.raw_address for loc in locations]
        if incoming_addrs:
            cur.execute(
                """
                DELETE FROM website_intel.company_locations
                WHERE profile_id = %s
                  AND NOT (raw_address = ANY(%s));
                """,
                (profile_id, incoming_addrs),
            )
        else:
            cur.execute("DELETE FROM website_intel.company_locations WHERE profile_id = %s;", (profile_id,))

        for loc in locations:
            cur.execute(
                """
                INSERT INTO website_intel.company_locations (
                    profile_id, location_type, raw_address, street_address, city,
                    region, postal_code, country, confidence_score, evidence_history, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
                ON CONFLICT (profile_id, raw_address) DO UPDATE SET
                    location_type = EXCLUDED.location_type,
                    street_address = EXCLUDED.street_address,
                    city = EXCLUDED.city,
                    region = EXCLUDED.region,
                    postal_code = EXCLUDED.postal_code,
                    country = EXCLUDED.country,
                    confidence_score = EXCLUDED.confidence_score,
                    evidence_history = EXCLUDED.evidence_history;
                """,
                (
                    profile_id,
                    loc.location_type,
                    loc.raw_address,
                    loc.street_address,
                    loc.city,
                    loc.region,
                    loc.postal_code,
                    loc.country,
                    loc.confidence_score,
                    json.dumps(loc.evidence_history),
                ),
            )

    def _merge_technology_stacks(self, cur, profile_id: str, technologies: List[Any]) -> None:
        """
        True evidence-history merging for technology_stacks.
        Preserves previously stored evidence, deduplicates on (source_url, extraction_method, supporting_text),
        and recalculates version priority tuple.
        """
        for tech in technologies:
            cur.execute(
                """
                SELECT evidence_history, confidence
                FROM website_intel.technology_stacks
                WHERE profile_id = %s AND technology_name = %s;
                """,
                (profile_id, tech.technology_name),
            )
            existing_row = cur.fetchone()

            existing_history = existing_row["evidence_history"] if existing_row and existing_row.get("evidence_history") else []
            incoming_history = tech.evidence_history or []

            # Deduplicate by (source_url, extraction_method, supporting_text)
            dedup_map = {}
            for ev in existing_history + incoming_history:
                key = (ev.get("source_url"), ev.get("extraction_method"), ev.get("supporting_text"))
                dedup_map[key] = ev

            merged_history = list(dedup_map.values())

            # Recalculate version and confidence
            version_map = {}
            max_conf = tech.confidence_score
            for ev in merged_history:
                conf = float(ev.get("heuristic_score") or 0.80)
                if conf > max_conf:
                    max_conf = conf
                ver = ev.get("version")
                if ver:
                    depth = int(ev.get("crawl_depth") or 0)
                    version_map.setdefault(ver, []).append((conf, depth))

            resolved_version = TechnologyExtractor._resolve_versions(version_map)
            detection_method = getattr(tech, "detection_method", None) or (merged_history[0].get("extraction_method") if merged_history else "HEURISTIC") or "HEURISTIC"

            cur.execute(
                """
                INSERT INTO website_intel.technology_stacks (
                    profile_id, technology_name, category, confidence,
                    version, evidence_snippet, evidence_history, detection_method, detected_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, NOW())
                ON CONFLICT (profile_id, technology_name) DO UPDATE SET
                    category = EXCLUDED.category,
                    confidence = EXCLUDED.confidence,
                    version = EXCLUDED.version,
                    detection_method = EXCLUDED.detection_method,
                    evidence_snippet = EXCLUDED.evidence_snippet,
                    evidence_history = EXCLUDED.evidence_history;
                """,
                (
                    profile_id,
                    tech.technology_name,
                    tech.category,
                    round(max_conf, 2),
                    resolved_version,
                    tech.evidence_snippet,
                    json.dumps(merged_history),
                    detection_method,
                ),
            )

    # Legacy method compatibility
    def create_enrichment_job(
        self,
        source_scrape_job_id: Optional[str] = None,
        trigger_source: str = "OPERATOR_CLI",
        total_targets: int = 0,
        config: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Legacy enrichment job creator."""
        job_id = str(uuid.uuid4())
        query = """
            INSERT INTO website_intel.enrichment_jobs (
                id, source_scrape_job_id, trigger_source, total_targets,
                status, config, created_at
            ) VALUES (
                %s, %s, %s, %s,
                'RUNNING', %s::jsonb, NOW()
            );
        """
        self._assert_website_intel_target(query)
        cfg_json = json.dumps(config or {})

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (job_id, source_scrape_job_id, trigger_source, total_targets, cfg_json))
                conn.commit()
            return job_id
        except Exception as exc:
            raise DatabaseQueryError(f"Failed to create enrichment job: {exc}") from exc

    def update_job_status(
        self,
        job_id: str,
        status: str,
        successfully_enriched: int = 0,
        failed_enrichment: int = 0,
        duration_seconds: float = 0.0,
        error_summary: Optional[str] = None,
    ) -> None:
        """Updates enrichment job progress and completion status."""
        query = """
            UPDATE website_intel.enrichment_jobs
            SET status = %s,
                successfully_enriched = %s,
                failed_enrichment = %s,
                duration_seconds = %s,
                error_summary = %s,
                finished_at = CASE WHEN %s IN ('COMPLETED', 'FAILED', 'PARTIAL') THEN NOW() ELSE finished_at END
            WHERE id = %s;
        """
        self._assert_website_intel_target(query)

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        query,
                        (status, successfully_enriched, failed_enrichment, duration_seconds, error_summary, status, job_id),
                    )
                conn.commit()
        except Exception as exc:
            raise DatabaseQueryError(f"Failed to update enrichment job {job_id}: {exc}") from exc

    def ensure_or_create_company_profile(
        self,
        exhibitor_id: str,
        job_id: str,
        canonical_origin: str,
        final_website_url: str,
    ) -> str:
        """Legacy helper for ensure_or_create_company_profile."""
        check_query = """
            SELECT id FROM website_intel.company_profiles
            WHERE exhibitor_id = %s AND job_id = %s
            LIMIT 1;
        """
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(check_query, (exhibitor_id, job_id))
                    existing = cur.fetchone()
                    if existing:
                        return str(existing["id"])

                    cur.execute(
                        "SELECT COALESCE(MAX(version_number), 0) + 1 AS next_ver FROM website_intel.company_profiles WHERE exhibitor_id = %s;",
                        (exhibitor_id,),
                    )
                    next_ver = cur.fetchone()["next_ver"]

                    cur.execute(
                        "UPDATE website_intel.company_profiles SET is_latest = FALSE WHERE exhibitor_id = %s;",
                        (exhibitor_id,),
                    )

                    # Retrieve request_sequence from job or allocate from sequence
                    cur.execute("SELECT request_sequence FROM website_intel.enrichment_jobs WHERE id = %s;", (job_id,))
                    j_row = cur.fetchone()
                    req_seq = j_row["request_sequence"] if j_row and j_row.get("request_sequence") else None
                    if req_seq is None:
                        cur.execute("SELECT nextval('website_intel.enrichment_request_seq') AS seq;")
                        req_seq = cur.fetchone()["seq"]

                    new_profile_id = str(uuid.uuid4())
                    insert_query = """
                        INSERT INTO website_intel.company_profiles (
                            id, exhibitor_id, job_id, request_sequence, version_number, is_latest,
                            canonical_origin, final_website_url, created_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, TRUE,
                            %s, %s, NOW()
                        );
                    """
                    self._assert_website_intel_target(insert_query)
                    cur.execute(
                        insert_query,
                        (new_profile_id, exhibitor_id, job_id, req_seq, next_ver, canonical_origin, final_website_url),
                    )
                conn.commit()
            return new_profile_id
        except Exception as exc:
            raise DatabaseQueryError(f"Failed to create or ensure company profile for exhibitor {exhibitor_id}: {exc}") from exc

    def get_company_profile(self, profile_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves a company profile by ID, reconstructing the application-level model.
        Resolves company_name via JOIN with Agent 1's exhibitor_scraper.exhibitors.
        Deserializes business_overview, target_markets, and industries_served JSONB.
        Attaches child records (products, industries, contacts, locations, technologies).
        """
        query = """
            SELECT 
                cp.id, cp.exhibitor_id, cp.job_id, cp.version_number, cp.is_latest,
                cp.canonical_origin, cp.final_website_url, cp.request_sequence,
                cp.declared_name, cp.legal_name, cp.geographic_scope,
                cp.completeness_score, cp.confidence_score, cp.created_at,
                cp.business_overview, cp.target_markets, cp.industries_served,
                e.company_name
            FROM website_intel.company_profiles cp
            LEFT JOIN exhibitor_scraper.exhibitors e ON e.id = cp.exhibitor_id
            WHERE cp.id = %s;
        """
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (profile_id,))
                    row = cur.fetchone()
                    if not row:
                        return None

                    # Reconstruct overview fields from JSONB
                    overview = row.get("business_overview") or {}
                    if isinstance(overview, str):
                        overview = json.loads(overview)

                    result = {
                        "id": str(row["id"]),
                        "exhibitor_id": str(row["exhibitor_id"]),
                        "job_id": str(row["job_id"]),
                        "company_name": row.get("company_name"),
                        "version_number": row["version_number"],
                        "is_latest": row["is_latest"],
                        "canonical_origin": row["canonical_origin"],
                        "final_website_url": row["final_website_url"],
                        "request_sequence": row["request_sequence"],
                        "declared_name": row.get("declared_name"),
                        "legal_name": row.get("legal_name"),
                        "geographic_scope": row.get("geographic_scope"),
                        "completeness_score": float(row["completeness_score"]) if row.get("completeness_score") is not None else 0.0,
                        "metadata_completeness": float(row["completeness_score"]) if row.get("completeness_score") is not None else 0.0,
                        "confidence_score": float(row["confidence_score"]) if row.get("confidence_score") is not None else 0.0,
                        "created_at": row["created_at"],
                        "summary_250": overview.get("summary_250"),
                        "summary_1000": overview.get("summary_1000"),
                        "company_type": overview.get("company_type"),
                        "primary_industry": overview.get("primary_industry"),
                        "business_model": overview.get("business_model"),
                        "target_market": overview.get("target_market"),
                        "industries_served": overview.get("industries_served"),
                        "data_points_count": overview.get("data_points_count", 0),
                        "people": overview.get("people", []),
                        "js_rendering_suspected": bool(overview.get("js_rendering_suspected", False)),
                        "js_shell_indicators": overview.get("js_shell_indicators", []),
                        "extraction_source": overview.get("extraction_source", "http"),
                        "fallback_triggered": bool(overview.get("fallback_triggered", False)),
                        "fallback_reason": overview.get("fallback_reason"),
                        "fallback_succeeded": bool(overview.get("fallback_succeeded", False)),
                        "fallback_error": overview.get("fallback_error"),
                        "rendering_duration_ms": int(overview.get("rendering_duration_ms", 0) or 0),
                        "team_verification_status": overview.get("team_verification_status", "MANUAL_CHECK_REQUIRED"),
                        "team_verification_reason": overview.get("team_verification_reason"),
                        "team_verification_notes": overview.get("team_verification_notes"),
                        "data_quality": overview.get("data_quality"),
                        "technical_issues": overview.get("technical_issues", []),
                        "business_overview": overview,
                    }

                    # Fetch child products
                    cur.execute("SELECT product_name, offering_type, ownership, description, category, sku, confidence_score, evidence_history FROM website_intel.company_products WHERE profile_id = %s;", (profile_id,))
                    result["products"] = cur.fetchall()

                    # Fetch child industries
                    cur.execute("SELECT vertical_id, vertical_name, classification_type, is_primary, confidence_score, evidence_history FROM website_intel.company_industries WHERE profile_id = %s;", (profile_id,))
                    result["industries"] = cur.fetchall()

                    # Fetch child contacts
                    cur.execute("SELECT contact_type, contact_value, sub_type, confidence_score, is_contact_page, evidence_history FROM website_intel.company_contacts WHERE profile_id = %s;", (profile_id,))
                    result["contacts"] = cur.fetchall()

                    # Fetch child locations
                    cur.execute("SELECT location_type, raw_address, street_address, city, region, postal_code, country, confidence_score, evidence_history FROM website_intel.company_locations WHERE profile_id = %s;", (profile_id,))
                    result["locations"] = cur.fetchall()

                    # Fetch technologies
                    cur.execute("SELECT technology_name, category, confidence AS confidence_score, version AS detected_version, evidence_snippet, evidence_history FROM website_intel.technology_stacks WHERE profile_id = %s;", (profile_id,))
                    result["technologies"] = cur.fetchall()

                    return result
        except Exception as exc:
            raise DatabaseQueryError(f"Failed to retrieve company profile {profile_id}: {exc}") from exc

    def get_latest_company_profile(self, exhibitor_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves the canonical latest company profile for an exhibitor (is_latest = TRUE).
        """
        query = """
            SELECT id FROM website_intel.company_profiles
            WHERE exhibitor_id = %s AND is_latest = TRUE
            LIMIT 1;
        """
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (exhibitor_id,))
                    row = cur.fetchone()
                    if not row:
                        return None
                    return self.get_company_profile(str(row["id"]))
        except Exception as exc:
            raise DatabaseQueryError(f"Failed to retrieve latest company profile for exhibitor {exhibitor_id}: {exc}") from exc

    def save_crawled_pages(
        self,
        profile_id: str,
        pages: List[CrawledPageResult],
    ) -> int:
        """Legacy save_crawled_pages helper."""
        if not pages:
            return 0

        existing_urls_query = """
            SELECT url FROM website_intel.crawled_pages
            WHERE profile_id = %s;
        """
        insert_query = """
            INSERT INTO website_intel.crawled_pages (
                profile_id, url, page_type, http_status, crawl_depth,
                content_hash, raw_content_length_bytes, extracted_text_snippet,
                response_time_ms, crawled_at
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s
            )
            ON CONFLICT (profile_id, url) DO NOTHING;
        """
        self._assert_website_intel_target(insert_query)

        saved_count = 0
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(existing_urls_query, (profile_id,))
                    existing_set = {row["url"] for row in cur.fetchall()}

                    for page in pages:
                        if page.url in existing_set:
                            continue

                        cur.execute(
                            insert_query,
                            (
                                profile_id,
                                page.url,
                                page.page_type,
                                page.http_status,
                                page.crawl_depth,
                                page.content_hash,
                                page.raw_content_length_bytes,
                                page.extracted_text_snippet,
                                page.response_time_ms,
                                page.crawled_at,
                            ),
                        )
                        rowcount = getattr(cur, "rowcount", 1)
                        if isinstance(rowcount, int):
                            if rowcount > 0:
                                saved_count += 1
                        else:
                            saved_count += 1
                        existing_set.add(page.url)
                conn.commit()
            return saved_count
        except Exception as exc:
            raise DatabaseQueryError(f"Failed to save crawled pages for profile {profile_id}: {exc}") from exc

    def record_enrichment_error(
        self,
        job_id: str,
        exhibitor_id: str,
        error_stage: str,
        error_code: str,
        error_message: str,
        retryable: bool = False,
    ) -> None:
        """Records an enrichment failure in website_intel.enrichment_errors."""
        query = """
            INSERT INTO website_intel.enrichment_errors (
                job_id, exhibitor_id, error_stage, error_code, error_message, retryable, created_at
            ) VALUES (
                %s, %s, %s, %s, %s, %s, NOW()
            );
        """
        self._assert_website_intel_target(query)

        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        query,
                        (job_id, exhibitor_id, error_stage, error_code, error_message, retryable),
                    )
                conn.commit()
        except Exception as exc:
            logger.warning("Failed to record enrichment error audit: %s", exc)

    def get_job_by_id(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves a single enrichment job by its UUID."""
        query = """
            SELECT id, exhibitor_id, request_type, status, total_targets,
                   successfully_enriched, failed_enrichment, duration_seconds,
                   error_summary, request_sequence, target_url, canonical_origin,
                   config, worker_id, lease_token, lease_expires_at,
                   last_heartbeat_at, crawl_started_at, finished_at, created_at
            FROM website_intel.enrichment_jobs
            WHERE id = %s;
        """
        self._assert_website_intel_target(query)
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (job_id,))
                    return cur.fetchone()
        except Exception as exc:
            raise DatabaseQueryError(f"Failed to get job {job_id}: {exc}") from exc

    def get_failed_enrichment_jobs(self, job_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Retrieves failed enrichment jobs, including their most recent error details
        from website_intel.enrichment_errors.
        Also includes RUNNING jobs whose leases have expired (lease_expires_at < clock_timestamp()).
        """
        query = """
            SELECT j.id, j.exhibitor_id, j.target_url, j.canonical_origin, j.config,
                   j.created_at, j.finished_at, j.error_summary, j.status,
                   COALESCE((j.config->>'retry_attempt')::int, 0) AS retry_attempt,
                   COALESCE(e.error_code, CASE WHEN j.status = 'RUNNING' THEN 'LEASE_TIMEOUT' ELSE 'UNKNOWN_ERROR' END) AS error_code,
                   COALESCE(e.error_stage, CASE WHEN j.status = 'RUNNING' THEN 'CRAWLING' ELSE 'ENRICHMENT' END) AS error_stage,
                   COALESCE(e.error_message, CASE WHEN j.status = 'RUNNING' THEN 'Job lease expired while in RUNNING state without completion' ELSE j.error_summary END) AS error_message,
                   COALESCE(e.retryable, CASE WHEN j.status = 'RUNNING' THEN TRUE ELSE FALSE END) AS retryable,
                   COALESCE(e.created_at, j.created_at) AS error_created_at
            FROM website_intel.enrichment_jobs j
            LEFT JOIN LATERAL (
                SELECT error_code, error_stage, error_message, retryable, created_at
                FROM website_intel.enrichment_errors
                WHERE job_id = j.id
                ORDER BY created_at DESC
                LIMIT 1
            ) e ON true
            WHERE (j.status = 'FAILED' OR (j.status = 'RUNNING' AND j.lease_expires_at IS NOT NULL AND j.lease_expires_at < clock_timestamp()))
              AND (%s::uuid IS NULL OR j.id = %s::uuid)
            ORDER BY j.created_at ASC;
        """
        self._assert_website_intel_target(query)
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(query, (job_id, job_id))
                    return cur.fetchall() or []
        except Exception as exc:
            raise DatabaseQueryError(f"Failed to query failed enrichment jobs: {exc}") from exc

    @staticmethod
    def _merge_people_for_promotion(
        prior_overview: Optional[Dict[str, Any]],
        incoming_people: List[Dict[str, Any]],
        tv_status: str,
        tv_reason: Optional[str],
        tv_notes: Optional[str],
        now_iso: str,
    ) -> tuple[List[Dict[str, Any]], str, Optional[str], Optional[str]]:
        """
        Preserves previously verified people from the prior is_latest profile of the SAME
        exhibitor_id when a subsequent crawl returns empty or partial results, marking
        unreconfirmed records explicitly as CARRIED_FORWARD.
        """
        prior_people_raw = (prior_overview or {}).get("people") or []
        prior_people = [dict(p) for p in prior_people_raw if isinstance(p, dict) and (p.get("name") or "").strip()]

        def _person_match_key(p: Dict[str, Any]) -> tuple[str, str, str]:
            name = (p.get("name") or "").strip().lower()
            email = (p.get("email") or "").strip().lower()
            li = (p.get("linkedin_url") or "").strip().lower()
            return (name, email, li)

        merged: List[Dict[str, Any]] = []
        matched_prior_indices: set[int] = set()

        for inc in incoming_people:
            if not isinstance(inc, dict) or not (inc.get("name") or "").strip():
                continue
            item = dict(inc)
            item["carried_forward"] = False
            item["reconfirmed_in_latest_crawl"] = True
            item["verification_state"] = "VERIFIED"
            item.setdefault("last_verified_at", now_iso)
            item.setdefault("original_source_url", item.get("source_url"))

            inc_name, inc_email, inc_li = _person_match_key(item)
            for idx, prev in enumerate(prior_people):
                p_name, p_email, p_li = _person_match_key(prev)
                if p_name == inc_name and (
                    (not p_email or not inc_email or p_email == inc_email)
                    and (not p_li or not inc_li or p_li == inc_li)
                ):
                    matched_prior_indices.add(idx)
                    if not item.get("original_source_url") and prev.get("source_url"):
                        item["original_source_url"] = prev.get("source_url")
            merged.append(item)

        carried_count = 0
        for idx, prev in enumerate(prior_people):
            if idx in matched_prior_indices:
                continue
            carried = dict(prev)
            carried["carried_forward"] = True
            carried["reconfirmed_in_latest_crawl"] = False
            carried["verification_state"] = "CARRIED_FORWARD"
            carried.setdefault("original_source_url", carried.get("source_url"))
            carried.setdefault("last_verified_at", carried.get("last_verified_at"))
            merged.append(carried)
            carried_count += 1

        eff_status = tv_status or "MANUAL_CHECK_REQUIRED"
        eff_reason = tv_reason
        eff_notes = tv_notes

        if carried_count > 0:
            if not incoming_people:
                eff_status = "PARTIAL"
                eff_reason = "CARRIED_FORWARD_NOT_RECONFIRMED"
                suffix = (
                    f"Carried forward {carried_count} previously verified leader(s) "
                    "(not reconfirmed in latest crawl)."
                )
                eff_notes = f"{eff_notes} {suffix}".strip() if eff_notes else suffix
            elif eff_status == "VERIFIED":
                eff_notes = (
                    f"{eff_notes} Also carried forward {carried_count} prior record(s).".strip()
                    if eff_notes
                    else f"Carried forward {carried_count} prior record(s)."
                )

        return merged, eff_status, eff_reason, eff_notes

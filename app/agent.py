"""
app/agent.py
Top-level application orchestrator for Agent 2: Website Intelligence Agent.
Binds Agent 1 read-only retrieval, domain canonicalization, security boundary validation,
bounded web crawling, deterministic 7-subsystem intelligence extraction, transactional persistence,
and profile retrieval into a unified, reliable pipeline.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
import random
import time
from typing import Any, Callable, Dict, List, Optional, Sequence
import uuid

from pydantic import BaseModel, Field

from app.config import get_db_settings, get_enrichment_settings
from app.core.contracts import ExhibitorReadModel
from app.core.error_classifier import is_retryable
from app.core.exceptions import (
    ExhibitorNotFoundError,
    InvalidTargetError,
    PersistenceIntegrityError,
    WebsiteIntelError,
)
from app.core.logging import redact_sensitive_data
from app.core.security.domain_canonicalizer import (
    CanonicalDomainResult,
    DomainCanonicalizer,
)
from app.crawler.crawler import BoundedWebsiteCrawler
from app.crawler.rate_limiter import OriginRateLimiter
from app.db.repository_reader import ExhibitorReaderRepository
from app.db.repository_writer import IntelRepositoryWriter
from app.intelligence.orchestrator import IntelPersistenceCoordinator
from app.retrieval.exhibitor_retriever import ExhibitorRetrieverService

logger = logging.getLogger(__name__)


class ExhibitorEnrichmentResult(BaseModel):
    """Structured result of single exhibitor intelligence enrichment."""

    exhibitor_id: str = Field(..., description="Stable master exhibitor UUID")
    company_name: Optional[str] = Field(None, description="Master company name from Agent 1")
    website_url: Optional[str] = Field(None, description="Authoritative website URL crawled/evaluated")
    canonical_origin: Optional[str] = Field(None, description="Resolved canonical origin boundary")
    status: str = Field(..., description="Machine-readable status: COMPLETED, FAILED, SKIPPED_NO_WEBSITE, SKIPPED_MISSING, ATTACHED")
    outcome: Optional[str] = Field(None, description="Detailed enrichment outcome classification")
    job_id: Optional[str] = Field(None, description="Unique website_intel enrichment job UUID")
    profile_id: Optional[str] = Field(None, description="Canonical company profile UUID if persisted")
    pages_crawled: int = Field(default=0, description="Number of distinct pages crawled and persisted")
    completeness_score: Optional[float] = Field(None, description="Profile metadata completeness score (0.0 to 1.0)")
    confidence_score: Optional[float] = Field(None, description="Overall profile confidence score (0.0 to 1.0)")
    error: Optional[str] = Field(None, description="Error explanation if status is FAILED or skipped")
    action: Optional[str] = Field(None, description="Job action: CREATED_NEW, ATTACHED_RUNNING, etc.")
    profile: Optional[Dict[str, Any]] = Field(None, description="Complete reconstructed company profile if completed")


class BatchEnrichmentSummary(BaseModel):
    """Aggregate summary of a batch exhibitor enrichment execution."""

    total_requested: int = Field(default=0, description="Total number of exhibitor IDs received in request")
    total_processed: int = Field(default=0, description="Total number of unique exhibitors processed")
    successful: int = Field(default=0, description="Total number of exhibitors enriched successfully")
    failed: int = Field(default=0, description="Total number of exhibitors that failed")
    skipped_no_website: int = Field(default=0, description="Total number of exhibitors skipped due to no website")
    skipped_missing: int = Field(default=0, description="Total number of exhibitors skipped because not found in Agent 1")
    skipped_duplicates: int = Field(default=0, description="Total number of duplicate IDs skipped in batch")
    skipped_cancelled: int = Field(default=0, description="Total number of exhibitors skipped due to batch cancellation")
    results: List[Dict[str, Any]] = Field(default_factory=list, description="Per-exhibitor results preserving request order")
    errors: List[str] = Field(default_factory=list, description="List of error messages encountered")
    duration_seconds: float = Field(default=0.0, description="Wall-clock execution duration in seconds")


class RetryJobResult(BaseModel):
    """Result of an individual job retry evaluation or execution."""

    job_id: str = Field(..., description="Original failed job UUID")
    exhibitor_id: str = Field(..., description="Master exhibitor UUID")
    eligible: bool = Field(..., description="Whether job met retry criteria")
    status: str = Field(..., description="Outcome: RETRIED_SUCCESS, RETRIED_FAILED, SKIPPED_PERMANENT_FAILURE, SKIPPED_MAX_ATTEMPTS, SKIPPED_ACTIVE_JOB")
    attempts: int = Field(default=0, description="Cumulative attempt count")
    error: Optional[str] = Field(None, description="Failure reason if not successful")
    new_job_id: Optional[str] = Field(None, description="New job UUID created for retry if applicable")
    duration_seconds: float = Field(default=0.0, description="Duration of retry execution in seconds")


class RetryBatchSummary(BaseModel):
    """Aggregate summary of a batch retry execution."""

    total_failed_jobs: int = Field(default=0, description="Total failed jobs inspected")
    eligible_jobs: int = Field(default=0, description="Total jobs eligible for retry")
    ineligible_jobs: int = Field(default=0, description="Total jobs skipped due to permanent failure or max attempts")
    retried_jobs: int = Field(default=0, description="Total jobs attempted")
    successful_jobs: int = Field(default=0, description="Total retries that completed successfully")
    still_failed_jobs: int = Field(default=0, description="Total retries that failed again")
    results: List[Dict[str, Any]] = Field(default_factory=list, description="Per-job retry outcomes")
    errors: List[str] = Field(default_factory=list, description="Error messages encountered")
    duration_seconds: float = Field(default=0.0, description="Wall-clock duration in seconds")


_UNSET_WORKERS = object()


class WebsiteIntelligenceAgent:
    """
    Top-level application orchestrator for Agent 2.
    Seamlessly integrates:
    1. ExhibitorRetrieverService (Agent 1 read-only candidate retrieval)
    2. DomainCanonicalizer (URL pre-validation, redirect boundary, SSRF guardrails)
    3. BoundedWebsiteCrawler (bounded BFS web crawling)
    4. BusinessProfilePipeline (deterministic 7-subsystem extraction)
    5. IntelPersistenceCoordinator (transactional crawl telemetry & profile promotion)
    6. IntelRepositoryWriter (profile persistence and retrieval)
    """

    def __init__(
        self,
        retriever: Optional[ExhibitorRetrieverService] = None,
        canonicalizer: Optional[DomainCanonicalizer] = None,
        coordinator: Optional[IntelPersistenceCoordinator] = None,
        crawler: Optional[BoundedWebsiteCrawler] = None,
        repository_writer: Optional[IntelRepositoryWriter] = None,
        repository_reader: Optional[ExhibitorReaderRepository] = None,
        max_workers: Any = _UNSET_WORKERS,
        rate_limiter: Optional[OriginRateLimiter] = None,
    ):
        if max_workers is _UNSET_WORKERS:
            max_workers = get_enrichment_settings().batch_max_workers

        # Validate max_workers type and lower bound
        if not isinstance(max_workers, int) or isinstance(max_workers, bool):
            raise ValueError(f"max_workers must be an integer, got {type(max_workers).__name__}")
        if max_workers < 1:
            raise ValueError(f"max_workers must be greater than or equal to 1, got {max_workers}")

        # Protect connection pool capacity: separate pool limit from worker limit.
        # Workers acquire connections per operation (milliseconds) and hold zero connections
        # during crawling and extraction. However, to guarantee that concurrent snapshot commits
        # never exhaust the pool or exceed Neon limits, clamp effective workers to max_pool_size.
        db_settings = get_db_settings()
        max_pool_capacity = getattr(db_settings, "max_pool_size", 10) or 10
        if max_workers > max_pool_capacity:
            logger.warning(
                "Requested max_workers=%d exceeds database connection pool capacity (%d). "
                "Clamping effective max_workers to %d to protect pool safety.",
                max_workers,
                max_pool_capacity,
                max_pool_capacity,
            )
            self.max_workers = max_pool_capacity
        else:
            self.max_workers = max_workers

        logger.info(
            "WebsiteIntelligenceAgent initialized with effective max_workers=%d (pool max_size=%d)",
            self.max_workers,
            max_pool_capacity,
        )

        self.rate_limiter = rate_limiter or OriginRateLimiter()
        self.reader = repository_reader or ExhibitorReaderRepository()
        self.retriever = retriever or ExhibitorRetrieverService(repository=self.reader)
        self.canonicalizer = canonicalizer or DomainCanonicalizer()
        self.writer = repository_writer or IntelRepositoryWriter()
        self.crawler = crawler or BoundedWebsiteCrawler(
            canonicalizer=self.canonicalizer,
            rate_limiter=self.rate_limiter,
        )
        if crawler is not None and hasattr(crawler, "rate_limiter") and getattr(crawler, "rate_limiter") is None:
            crawler.rate_limiter = self.rate_limiter

        self.coordinator = coordinator or IntelPersistenceCoordinator(
            repository_writer=self.writer,
            crawler=self.crawler,
        )
        self._owns_canonicalizer = canonicalizer is None
        self._owns_crawler = crawler is None

    def close(self) -> None:
        """Closes underlying network sessions and connection resources."""
        if self._owns_canonicalizer and self.canonicalizer:
            try:
                self.canonicalizer.close()
            except Exception as exc:
                logger.debug("Error closing canonicalizer session: %s", exc)
        if self._owns_crawler and self.crawler and hasattr(self.crawler, "close"):
            try:
                self.crawler.close()
            except Exception as exc:
                logger.debug("Error closing crawler session: %s", exc)

    def __enter__(self) -> "WebsiteIntelligenceAgent":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _validate_id(self, val: Any, field_name: str = "UUID") -> str:
        """Validates that an ID is a non-empty string."""
        if not val or not isinstance(val, str) or not val.strip():
            raise InvalidTargetError(f"{field_name} must be a valid non-empty string.")
        return val.strip()

    def enrich_exhibitor(
        self,
        exhibitor_id: str,
        request_type: str = "NORMAL",
        operation_id: Optional[str] = None,
        worker_id: str = "worker-default",
        parent_job_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        override_website_url: Optional[str] = None,
        url_source: str = "agent1_exhibitor",
    ) -> Dict[str, Any]:
        """
        Executes end-to-end intelligence enrichment for a single master exhibitor.
        
        Workflow:
        1. Validates exhibitor UUID.
        2. Retrieves candidate exhibitor from Agent 1 (raises ExhibitorNotFoundError if missing).
        3. Checks if website exists; if missing, returns SKIPPED_NO_WEBSITE without creating DB job.
        4. Validates URL and canonicalizes origin using DomainCanonicalizer (enforcing SSRF checks).
        5. If domain invalid/blocked, creates/attaches job, records error, marks FAILED, and returns FAILED.
        6. Dispatches to IntelPersistenceCoordinator (crawling, extraction, monotonic persistence).
        7. Retrieves final persisted profile via get_latest_company_profile().
        8. Returns structured result dictionary.
        """
        clean_id = self._validate_id(exhibitor_id, "Exhibitor ID")

        # 1. Retrieve candidate exhibitor from Agent 1 (raises ExhibitorNotFoundError / InvalidTargetError)
        exhibitor: ExhibitorReadModel = self.retriever.retrieve_single(clean_id)

        # 2. Check website availability (or approved override URL from Website Discovery)
        effective_raw_url = (override_website_url or "").strip() if override_website_url else (
            exhibitor.target_url.strip() if exhibitor.has_website and exhibitor.target_url else ""
        )
        if not effective_raw_url:
            res = ExhibitorEnrichmentResult(
                exhibitor_id=clean_id,
                company_name=exhibitor.company_name,
                website_url=None,
                canonical_origin=None,
                status="SKIPPED_NO_WEBSITE",
                job_id=None,
                profile_id=None,
                pages_crawled=0,
                completeness_score=None,
                confidence_score=None,
                error="Exhibitor has no website URL provided.",
                profile=None,
            )
            return res.model_dump()

        raw_url = effective_raw_url

        # 3. Canonicalize domain & origin boundary
        canonical_res: CanonicalDomainResult = self.canonicalizer.canonicalize(raw_url)

        # 4. Handle blocked or invalid domain
        if not canonical_res.is_valid:
            error_msg = canonical_res.error_message or "Domain canonicalization failed or origin boundary prohibited."
            job_id: Optional[str] = None

            # Classify specific canonicalization failure outcome
            outcome = "NETWORK_UNREACHABLE"
            err_low = error_msg.lower()
            if any(t in err_low for t in ("timed out", "timeout", "readtimeout", "connecttimeout")):
                outcome = "TIMEOUT"
                error_code = "TIMEOUT"
            elif getattr(canonical_res, "tls_failure_reason", None) and canonical_res.tls_failure_reason.value != "NONE":
                outcome = "TLS_VERIFICATION_FAILED"
                error_code = "TLS_VERIFICATION_FAILED"
            elif any(t in err_low for t in ("dns", "getaddrinfo", "name or service not known")):
                outcome = "DNS_ERROR"
                error_code = "DNS_ERROR"
            elif any(t in err_low for t in ("unreachable", "refused", "reset")):
                outcome = "NETWORK_UNREACHABLE"
                error_code = "NETWORK_UNREACHABLE"
            else:
                error_code = "INVALID_OR_BLOCKED_DOMAIN"

            if self.writer:
                try:
                    fencing_token, _ = self.writer.create_or_attach_enrichment_job(
                        exhibitor_id=clean_id,
                        request_type=request_type,
                        operation_id=operation_id,
                        target_url=canonical_res.original_url or raw_url,
                        canonical_origin=canonical_res.canonical_origin or raw_url,
                        parent_job_id=parent_job_id,
                        config=config,
                    )
                    job_id = fencing_token.job_id
                    self.writer.record_enrichment_error(
                        job_id=job_id,
                        exhibitor_id=clean_id,
                        error_stage="CANONICALIZATION",
                        error_code=error_code,
                        error_message=error_msg,
                        retryable=False,
                    )
                    self.writer.update_job_status(
                        job_id=job_id,
                        status="FAILED",
                        error_summary=error_msg,
                    )
                except Exception as w_exc:
                    logger.warning("Could not persist canonicalization failure for exhibitor %s: %s", clean_id, w_exc)

            res = ExhibitorEnrichmentResult(
                exhibitor_id=clean_id,
                company_name=exhibitor.company_name,
                website_url=raw_url,
                canonical_origin=canonical_res.canonical_origin or None,
                status="FAILED",
                outcome=outcome,
                job_id=job_id,
                profile_id=None,
                pages_crawled=0,
                completeness_score=None,
                confidence_score=None,
                error=error_msg,
                profile=None,
            )
            return res.model_dump()

        # 5. Coordinate Crawling, Extraction, and Monotonic Persistence
        coord_kwargs: Dict[str, Any] = {
            "exhibitor_id": clean_id,
            "master_exhibitor_name": exhibitor.company_name,
            "target_url": canonical_res.final_url,
            "canonical_origin": canonical_res.canonical_origin,
            "request_type": request_type,
            "operation_id": operation_id,
            "worker_id": worker_id,
        }
        if parent_job_id is not None:
            coord_kwargs["parent_job_id"] = parent_job_id
        merged_config = dict(config or {})
        if getattr(exhibitor, "category", None):
            merged_config.setdefault("master_category", exhibitor.category)
        if override_website_url is not None or url_source != "agent1_exhibitor":
            merged_config.setdefault("url_source", url_source)
        if merged_config:
            coord_kwargs["config"] = merged_config

        coord_res = self.coordinator.coordinate_and_execute(**coord_kwargs)

        job_id = coord_res.get("job_id")
        profile_id = coord_res.get("profile_id")
        status = coord_res.get("status", "COMPLETED")
        outcome = coord_res.get("outcome")
        pages_crawled = coord_res.get("pages_crawled", 0)
        action = coord_res.get("action")
        error = coord_res.get("error")

        # 6. Retrieve latest profile only if a profile was successfully promoted
        profile: Optional[Dict[str, Any]] = None
        completeness_score: Optional[float] = None
        confidence_score: Optional[float] = None

        if status == "COMPLETED" and profile_id is not None:
            if self.writer:
                profile = self.writer.get_latest_company_profile(clean_id)
                if profile is None:
                    raise PersistenceIntegrityError(
                        f"Expected latest company profile for exhibitor '{clean_id}' was not found after completed finalization."
                    )
                profile_id = profile.get("id") or profile_id
                completeness_score = profile.get("completeness_score")
                confidence_score = profile.get("confidence_score")

        res = ExhibitorEnrichmentResult(
            exhibitor_id=clean_id,
            company_name=exhibitor.company_name,
            website_url=canonical_res.final_url or raw_url,
            canonical_origin=canonical_res.canonical_origin,
            status=status,
            outcome=outcome,
            job_id=job_id,
            profile_id=profile_id,
            pages_crawled=pages_crawled,
            completeness_score=completeness_score,
            confidence_score=confidence_score,
            error=error,
            action=action,
            profile=profile,
        )
        return res.model_dump()

    def enrich_batch(
        self,
        exhibitor_ids: List[str],
        request_type: str = "NORMAL",
        operation_id: Optional[str] = None,
        worker_id: str = "worker-batch",
        cancellation_token: Optional[Callable[[], bool]] = None,
        on_item_start: Optional[Callable[[str], None]] = None,
        on_item_complete: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> BatchEnrichmentSummary:
        """
        Executes bounded concurrent enrichment across a batch of exhibitor IDs.
        
        Guarantees:
        - Deduplication: Unique exhibitors enriched at most once.
        - Isolation: Failures in individual exhibitors do not abort other items.
        - Order preservation: Output results list matches the order of input IDs.
        - Bounded concurrency: Controlled ThreadPoolExecutor strictly respecting DB connection pool limits.
        - Accurate summary counts across successful, failed, skipped, and duplicate categories.
        """
        start_time = time.monotonic()

        if exhibitor_ids is None or not isinstance(exhibitor_ids, (list, tuple)):
            return BatchEnrichmentSummary(
                total_requested=0,
                total_processed=0,
                errors=["Invalid exhibitor_ids parameter: expected a list or sequence."],
                duration_seconds=round(time.monotonic() - start_time, 3),
            )

        total_requested = len(exhibitor_ids)
        if total_requested == 0:
            return BatchEnrichmentSummary(
                total_requested=0,
                total_processed=0,
                duration_seconds=round(time.monotonic() - start_time, 3),
            )

        # 1. Deduplicate while preserving first appearance
        unique_ids: List[str] = []
        seen = set()
        duplicate_count = 0
        for raw_id in exhibitor_ids:
            clean_id = str(raw_id).strip() if raw_id is not None else ""
            if not clean_id:
                continue
            if clean_id in seen:
                duplicate_count += 1
            else:
                seen.add(clean_id)
                unique_ids.append(clean_id)

        results_by_id: Dict[str, Dict[str, Any]] = {}

        # 2. Per-exhibitor execution wrapper providing strict error isolation
        def _process_single(eid: str) -> Dict[str, Any]:
            if on_item_start is not None:
                try:
                    on_item_start(eid)
                except Exception:
                    pass
            try:
                res = self.enrich_exhibitor(
                    exhibitor_id=eid,
                    request_type=request_type,
                    operation_id=operation_id,
                    worker_id=worker_id,
                )
            except ExhibitorNotFoundError as not_found_exc:
                res = ExhibitorEnrichmentResult(
                    exhibitor_id=eid,
                    status="SKIPPED_MISSING",
                    error=str(not_found_exc),
                ).model_dump()
            except InvalidTargetError as invalid_exc:
                res = ExhibitorEnrichmentResult(
                    exhibitor_id=eid,
                    status="FAILED",
                    error=str(invalid_exc),
                ).model_dump()
            except Exception as unhandled_exc:
                logger.error("Unhandled error enriching exhibitor %s in batch: %s", eid, unhandled_exc, exc_info=True)
                res = ExhibitorEnrichmentResult(
                    exhibitor_id=eid,
                    status="FAILED",
                    error=f"Enrichment failed: {unhandled_exc}",
                ).model_dump()
            if on_item_complete is not None:
                try:
                    on_item_complete(eid, res)
                except Exception:
                    pass
            return res

        # 3. Bounded concurrency execution
        num_workers = min(self.max_workers, max(1, len(unique_ids)))
        if num_workers <= 1 or len(unique_ids) <= 1:
            for eid in unique_ids:
                if cancellation_token and cancellation_token():
                    logger.info("Batch cancelled; skipping remaining exhibitor %s", eid)
                    results_by_id[eid] = ExhibitorEnrichmentResult(
                        exhibitor_id=eid,
                        status="SKIPPED_CANCELLED",
                        error="Batch execution cancelled by caller",
                    ).model_dump()
                    continue
                results_by_id[eid] = _process_single(eid)
        else:
            with ThreadPoolExecutor(max_workers=num_workers) as executor:
                future_to_id = {}
                for eid in unique_ids:
                    if cancellation_token and cancellation_token():
                        logger.info("Batch cancelled; skipping dispatch of exhibitor %s", eid)
                        results_by_id[eid] = ExhibitorEnrichmentResult(
                            exhibitor_id=eid,
                            status="SKIPPED_CANCELLED",
                            error="Batch execution cancelled by caller",
                        ).model_dump()
                    else:
                        future_to_id[executor.submit(_process_single, eid)] = eid

                for future in as_completed(future_to_id):
                    eid = future_to_id[future]
                    try:
                        results_by_id[eid] = future.result()
                    except Exception as fut_exc:
                        results_by_id[eid] = ExhibitorEnrichmentResult(
                            exhibitor_id=eid,
                            status="FAILED",
                            error=str(fut_exc),
                        ).model_dump()

        # 4. Aggregate metrics across unique runs
        successful_count = 0
        failed_count = 0
        skipped_no_website_count = 0
        skipped_missing_count = 0
        skipped_cancelled_count = 0
        errors: List[str] = []

        for eid in unique_ids:
            res = results_by_id.get(eid, {})
            status = res.get("status")
            if status in ("COMPLETED", "ATTACHED"):
                successful_count += 1
            elif status == "SKIPPED_NO_WEBSITE":
                skipped_no_website_count += 1
            elif status == "SKIPPED_MISSING":
                skipped_missing_count += 1
                errors.append(f"Exhibitor '{eid}' not found.")
            elif status == "SKIPPED_CANCELLED":
                skipped_cancelled_count += 1
            elif status == "FAILED":
                failed_count += 1
                err_msg = res.get("error") or "Unknown error"
                errors.append(f"Exhibitor '{eid}': {err_msg}")
            else:
                failed_count += 1
                errors.append(f"Exhibitor '{eid}': unexpected status '{status}'")

        # 5. Construct results list preserving exact input request ordering
        ordered_results: List[Dict[str, Any]] = []
        for raw_id in exhibitor_ids:
            clean_id = str(raw_id).strip() if raw_id is not None else ""
            if clean_id in results_by_id:
                ordered_results.append(results_by_id[clean_id])
            else:
                # Handle invalid empty/None IDs if provided in input
                err_res = ExhibitorEnrichmentResult(
                    exhibitor_id=str(raw_id),
                    status="FAILED",
                    error="Exhibitor ID must be a valid non-empty string.",
                ).model_dump()
                ordered_results.append(err_res)
                failed_count += 1
                errors.append(f"Exhibitor '{raw_id}': ID must be a valid non-empty string.")

        duration = round(time.monotonic() - start_time, 3)
        return BatchEnrichmentSummary(
            total_requested=total_requested,
            total_processed=len(unique_ids),
            successful=successful_count,
            failed=failed_count,
            skipped_no_website=skipped_no_website_count,
            skipped_missing=skipped_missing_count,
            skipped_duplicates=duplicate_count,
            skipped_cancelled=skipped_cancelled_count,
            results=ordered_results,
            errors=errors,
            duration_seconds=duration,
        )

    def enrich_scrape_job(
        self,
        scrape_job_id: str,
        require_website: bool = False,
        limit: Optional[int] = None,
        request_type: str = "NORMAL",
        operation_id: Optional[str] = None,
        worker_id: str = "worker-scrape-job",
    ) -> BatchEnrichmentSummary:
        """
        Retrieves all exhibitors discovered in a given Agent 1 scrape job and enriches them in batch.
        Uses the existing junction table retrieval in ExhibitorRetrieverService.
        """
        start_time = time.monotonic()
        clean_job_id = self._validate_id(scrape_job_id, "Scrape Job ID")

        # Query Agent 1 via existing read-only retriever
        retrieval_res = self.retriever.retrieve_by_scrape_job(
            job_id=clean_job_id,
            require_website=require_website,
            limit=limit,
        )

        if not retrieval_res.targets:
            return BatchEnrichmentSummary(
                total_requested=0,
                total_processed=0,
                successful=0,
                failed=0,
                skipped_no_website=0,
                skipped_missing=0,
                skipped_duplicates=0,
                results=[],
                errors=[f"No exhibitors found for scrape job '{clean_job_id}'."],
                duration_seconds=round(time.monotonic() - start_time, 3),
            )

        exhibitor_ids = [e.id for e in retrieval_res.targets]
        return self.enrich_batch(
            exhibitor_ids=exhibitor_ids,
            request_type=request_type,
            operation_id=operation_id,
            worker_id=worker_id,
        )

    def get_profile(self, exhibitor_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves the canonical latest intelligence profile for an exhibitor.
        Validates ID and verifies exhibitor existence in Agent 1.
        Returns None if exhibitor exists but has no enriched profile.
        """
        clean_id = self._validate_id(exhibitor_id, "Exhibitor ID")

        # Verify exhibitor existence in Agent 1 (raises ExhibitorNotFoundError if missing)
        self.retriever.retrieve_single(clean_id)

        if not self.writer:
            return None

        return self.writer.get_latest_company_profile(clean_id)

    def retry_failed_jobs(
        self,
        job_id: Optional[str] = None,
        max_attempts: int = 3,
        base_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
        dry_run: bool = False,
        time_func: Optional[Callable[[], float]] = None,
        sleep_func: Optional[Callable[[float], None]] = None,
        rand_func: Optional[Callable[[], float]] = None,
    ) -> RetryBatchSummary:
        """
        Controlled, bounded retry mechanism for failed enrichment jobs.

        Guarantees:
        - Only retries jobs whose failure is classified as RETRYABLE.
        - Skips permanent failures (e.g. SSRF denials, validation errors, invalid URLs).
        - Enforces max_attempts limit to prevent infinite loops.
        - Applies bounded exponential backoff with random jitter.
        - Does NOT hold database connections or transactions during backoff.
        - Revalidates job eligibility before dispatching retries.
        - Preserves existing job, telemetry, and profile history.
        - Error isolation: failure in retrying job A never aborts job B.
        """
        start_time = time.monotonic()
        _time_func = time_func or time.monotonic
        _sleep_func = sleep_func or time.sleep
        _rand_func = rand_func or random.random

        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or max_attempts < 1:
            raise ValueError(f"max_attempts must be an integer >= 1, got {max_attempts}")
        if base_backoff_seconds < 0.0:
            raise ValueError(f"base_backoff_seconds cannot be negative, got {base_backoff_seconds}")
        if max_backoff_seconds < base_backoff_seconds:
            raise ValueError("max_backoff_seconds must be >= base_backoff_seconds")

        clean_job_id = self._validate_id(job_id, "Job ID") if job_id else None

        failed_jobs = self.writer.get_failed_enrichment_jobs(job_id=clean_job_id)
        if clean_job_id and not failed_jobs:
            existing = self.writer.get_job_by_id(clean_job_id)
            if not existing:
                raise ExhibitorNotFoundError(f"Job {clean_job_id} not found")
            return RetryBatchSummary(
                total_failed_jobs=0,
                eligible_jobs=0,
                ineligible_jobs=0,
                results=[],
                errors=[f"Job {clean_job_id} exists but is not in FAILED status (status: {existing.get('status')})."],
                duration_seconds=round(time.monotonic() - start_time, 3),
            )

        total_failed = len(failed_jobs)
        eligible_count = 0
        ineligible_count = 0
        retried_count = 0
        successful_count = 0
        still_failed_count = 0
        results: List[Dict[str, Any]] = []
        errors: List[str] = []

        logger.info("Evaluating %d failed enrichment jobs for retry eligibility", total_failed)

        for job in failed_jobs:
            jid = str(job["id"])
            eid = str(job.get("exhibitor_id") or "")
            retry_attempt = int(job.get("retry_attempt") or 0)
            error_code = str(job.get("error_code") or "")
            retryable_flag = job.get("retryable")

            # 1. Deterministic error classification check
            if retryable_flag is False or not is_retryable(error_code=error_code):
                logger.info("Job %s (exhibitor %s) skipped: permanent failure (%s)", jid, eid, error_code)
                ineligible_count += 1
                results.append(RetryJobResult(
                    job_id=jid,
                    exhibitor_id=eid,
                    eligible=False,
                    status="SKIPPED_PERMANENT_FAILURE",
                    attempts=retry_attempt,
                    error=f"Permanent failure ({error_code}) cannot be retried",
                ).model_dump())
                continue

            # 2. Maximum attempts check
            if retry_attempt >= max_attempts:
                logger.info("Job %s (exhibitor %s) skipped: reached max attempts (%d/%d)", jid, eid, retry_attempt, max_attempts)
                ineligible_count += 1
                results.append(RetryJobResult(
                    job_id=jid,
                    exhibitor_id=eid,
                    eligible=False,
                    status="SKIPPED_MAX_ATTEMPTS",
                    attempts=retry_attempt,
                    error=f"Exceeded maximum retry attempts ({max_attempts})",
                ).model_dump())
                continue

            # 3. Dry-run inspection mode
            if dry_run:
                eligible_count += 1
                results.append(RetryJobResult(
                    job_id=jid,
                    exhibitor_id=eid,
                    eligible=True,
                    status="ELIGIBLE_DRY_RUN",
                    attempts=retry_attempt,
                ).model_dump())
                continue

            # 4. Exponential backoff with random jitter
            eligible_count += 1
            retried_count += 1
            next_attempt = retry_attempt + 1

            base_delay = min(max_backoff_seconds, base_backoff_seconds * (2 ** (next_attempt - 1)))
            jitter = _rand_func() * (0.25 * base_delay)
            total_delay = min(max_backoff_seconds, base_delay + jitter)

            if total_delay > 0.0:
                logger.info("Backoff wait for job %s: %.2fs (attempt %d)", jid, total_delay, next_attempt)
                _sleep_func(total_delay)

            # 5. Dispatch retry execution with error isolation
            op_start = _time_func()
            try:
                merged_config = dict(job.get("config") or {})
                merged_config["retry_attempt"] = next_attempt

                enrich_res = self.enrich_exhibitor(
                    exhibitor_id=eid,
                    request_type="NORMAL",
                    operation_id=f"retry-{jid}-attempt-{next_attempt}",
                    parent_job_id=jid,
                    config=merged_config,
                )
                duration = _time_func() - op_start
                status = enrich_res.get("status")
                if status == "COMPLETED":
                    successful_count += 1
                    res_status = "RETRIED_SUCCESS"
                else:
                    still_failed_count += 1
                    res_status = "RETRIED_FAILED"

                results.append(RetryJobResult(
                    job_id=jid,
                    exhibitor_id=eid,
                    eligible=True,
                    status=res_status,
                    attempts=next_attempt,
                    error=enrich_res.get("error"),
                    new_job_id=enrich_res.get("job_id"),
                    duration_seconds=round(duration, 3),
                ).model_dump())
            except Exception as retry_exc:
                duration = _time_func() - op_start
                still_failed_count += 1
                err_str = redact_sensitive_data(str(retry_exc))
                errors.append(f"Retry execution failure for job {jid}: {err_str}")
                results.append(RetryJobResult(
                    job_id=jid,
                    exhibitor_id=eid,
                    eligible=True,
                    status="RETRIED_FAILED",
                    attempts=next_attempt,
                    error=err_str,
                    duration_seconds=round(duration, 3),
                ).model_dump())

        return RetryBatchSummary(
            total_failed_jobs=total_failed,
            eligible_jobs=eligible_count,
            ineligible_jobs=ineligible_count,
            retried_jobs=retried_count,
            successful_jobs=successful_count,
            still_failed_jobs=still_failed_count,
            results=results,
            errors=errors,
            duration_seconds=round(time.monotonic() - start_time, 3),
        )

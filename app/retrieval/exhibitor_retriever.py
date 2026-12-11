"""
app/retrieval/exhibitor_retriever.py
Service coordinating exhibitor retrieval, batch deduplication,
and eligibility validation for website intelligence enrichment.
"""

import logging
from typing import List, Optional, Sequence, Union

from app.core.contracts import BatchRetrievalResult, ExhibitorReadModel, RetrievalFilter
from app.core.exceptions import ExhibitorNotFoundError, InvalidTargetError
from app.db.repository_reader import ExhibitorReaderRepository

logger = logging.getLogger(__name__)


class ExhibitorRetrieverService:
    """Coordinates retrieval of candidate exhibitors from Agent 1."""

    def __init__(self, repository: Optional[ExhibitorReaderRepository] = None):
        self.repository = repository or ExhibitorReaderRepository()

    def retrieve_single(self, exhibitor_id: str) -> ExhibitorReadModel:
        """
        Retrieves a single exhibitor by UUID.
        Raises ExhibitorNotFoundError if not found.
        """
        if not exhibitor_id or not isinstance(exhibitor_id, str):
            raise InvalidTargetError("Exhibitor UUID must be a valid non-empty string.")

        exhibitor = self.repository.get_exhibitor_by_id(exhibitor_id.strip())
        if not exhibitor:
            raise ExhibitorNotFoundError(f"Exhibitor with UUID '{exhibitor_id}' not found in exhibitor_scraper.")

        return exhibitor

    def retrieve_batch_by_ids(
        self,
        exhibitor_ids: Sequence[str],
        require_website: bool = True,
    ) -> BatchRetrievalResult:
        """
        Retrieves a batch of exhibitors by UUID list.
        Deduplicates inputs: enriches each unique exhibitor once while tracking stats.
        """
        result = BatchRetrievalResult(total_requested=len(exhibitor_ids))
        if not exhibitor_ids:
            return result

        # 1. Deduplicate input IDs
        unique_ids = []
        seen = set()
        for eid in exhibitor_ids:
            clean = str(eid).strip()
            if not clean:
                continue
            if clean in seen:
                result.skipped_duplicates += 1
            else:
                seen.add(clean)
                unique_ids.append(clean)

        if not unique_ids:
            return result

        # 2. Query repository without website filter first to accurately count skipped_no_website
        all_found = self.repository.get_exhibitors_by_ids(
            unique_ids,
            filter_criteria=RetrievalFilter(require_website=False),
        )
        found_map = {e.id: e for e in all_found}

        # 3. Classify each requested ID
        for eid in unique_ids:
            if eid not in found_map:
                result.skipped_missing += 1
                result.errors.append(f"Exhibitor UUID '{eid}' not found.")
                continue

            exhibitor = found_map[eid]
            if require_website and not exhibitor.has_website:
                result.skipped_no_website += 1
                continue

            result.targets.append(exhibitor)

        result.total_valid = len(result.targets)
        return result

    def retrieve_by_scrape_job(
        self,
        job_id: str,
        require_website: bool = True,
        limit: Optional[int] = None,
    ) -> BatchRetrievalResult:
        """
        Retrieves all exhibitors discovered in a given scrape job.
        Uses junction table scrape_job_exhibitors to capture all exhibitors at the event.
        """
        if not job_id or not isinstance(job_id, str):
            raise InvalidTargetError("Scrape Job UUID must be a valid non-empty string.")

        filter_criteria = RetrievalFilter(require_website=require_website, limit=limit)
        exhibitors = self.repository.get_exhibitors_by_scrape_job_id(job_id.strip(), filter_criteria)

        # Batch deduplication guard: Ensure no duplicated exhibitors in target list
        deduped_targets = []
        seen = set()
        skipped_dups = 0
        for e in exhibitors:
            if e.id in seen:
                skipped_dups += 1
            else:
                seen.add(e.id)
                deduped_targets.append(e)

        return BatchRetrievalResult(
            targets=deduped_targets,
            total_requested=len(exhibitors),
            total_valid=len(deduped_targets),
            skipped_duplicates=skipped_dups,
        )

    def retrieve_multi_jobs(
        self,
        job_ids: Sequence[str],
        require_website: bool = True,
    ) -> BatchRetrievalResult:
        """
        Batch deduplication across multiple scrape jobs:
        When the same exhibitor UUID appears across multiple scrape jobs,
        it is included ONCE in targets, while aggregating all source_job_ids.
        """
        result = BatchRetrievalResult(total_requested=0)
        aggregated_exhibitors = {}

        for jid in job_ids:
            clean_jid = str(jid).strip()
            if not clean_jid:
                continue

            job_result = self.retrieve_by_scrape_job(clean_jid, require_website=require_website)
            result.total_requested += job_result.total_requested

            for exh in job_result.targets:
                if exh.id in aggregated_exhibitors:
                    result.skipped_duplicates += 1
                    # Aggregate source job ID
                    existing = aggregated_exhibitors[exh.id]
                    if clean_jid not in existing.source_job_ids:
                        existing.source_job_ids.append(clean_jid)
                else:
                    if clean_jid not in exh.source_job_ids:
                        exh.source_job_ids.append(clean_jid)
                    aggregated_exhibitors[exh.id] = exh

        result.targets = list(aggregated_exhibitors.values())
        result.total_valid = len(result.targets)
        return result

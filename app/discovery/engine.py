"""
app/discovery/engine.py
Core orchestrator for Phase 7 Internal Website Discovery Engine.
Uses ONLY Agent 1 collected data and bounded website crawling (zero external search APIs).
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import logging
import os
from typing import List, Optional
from urllib.parse import urlsplit

from app.core.contracts import RetrievalFilter
from app.core.exceptions import ExhibitorNotFoundError
from app.crawler.config import CrawlLimits
from app.crawler.crawler import BoundedWebsiteCrawler
from app.db.repository_reader import ExhibitorReaderRepository
from app.discovery.internal_sources import InternalAgent1CandidateExtractor
from app.discovery.models import (
    CandidateClassification,
    CandidateSourceType,
    DiscoveryConfidenceBand,
    DiscoveryRecord,
    DiscoveryScoringConfig,
    DiscoveryStatus,
    EvaluatedCandidate,
    SearchCandidate,
)
from app.discovery.repository import WebsiteDiscoveryRepository
from app.discovery.validator import classify_domain_kind, is_website_missing_or_invalid, score_candidate

logger = logging.getLogger(__name__)


class WebsiteDiscoveryEngine:
    """
    Discovers, validates, scores, and persists official corporate websites
    for exhibitors with missing or invalid URLs using ONLY Agent 1 data.
    """

    def __init__(
        self,
        reader: Optional[ExhibitorReaderRepository] = None,
        repository: Optional[WebsiteDiscoveryRepository] = None,
        candidate_extractor: Optional[InternalAgent1CandidateExtractor] = None,
        crawler: Optional[BoundedWebsiteCrawler] = None,
        scoring_config: Optional[DiscoveryScoringConfig] = None,
        max_workers: Optional[int] = None,
    ):
        self.reader = reader or ExhibitorReaderRepository()
        self.repository = repository or WebsiteDiscoveryRepository()
        self.crawler = crawler or BoundedWebsiteCrawler(
            limits=CrawlLimits(max_pages=3, max_depth=1, max_crawl_duration_seconds=10.0, polite_delay_seconds=0.3)
        )
        self.candidate_extractor = candidate_extractor or InternalAgent1CandidateExtractor(
            reader=self.reader,
            detail_crawler=self.crawler,
        )
        self.scoring_config = scoring_config or DiscoveryScoringConfig()
        self.max_workers = max_workers or int(os.getenv("AGENT2_DISCOVERY_WORKERS", "2"))

    @staticmethod
    def _deduplicate_candidates(candidates: List[SearchCandidate]) -> List[SearchCandidate]:
        seen_domains = set()
        unique: List[SearchCandidate] = []
        for c in candidates:
            domain = (c.domain or urlsplit(c.url).hostname or "").lower().removeprefix("www.")
            if not domain or domain in seen_domains:
                continue
            seen_domains.add(domain)
            c.domain = domain
            unique.append(c)
        return unique

    def discover_for_exhibitor(
        self,
        exhibitor_id: str,
        force_rescan: bool = False,
        auto_approve_high_confidence: bool = False,
    ) -> DiscoveryRecord:
        exhibitor = self.reader.get_exhibitor_by_id(exhibitor_id)
        if not exhibitor:
            raise ExhibitorNotFoundError(f"Exhibitor '{exhibitor_id}' not found in Agent 1.")

        if not force_rescan:
            existing = self.repository.get_by_exhibitor_id(exhibitor_id)
            if existing and existing.discovery_status in (
                DiscoveryStatus.APPROVED,
                DiscoveryStatus.AUTO_APPROVED,
                DiscoveryStatus.PENDING_REVIEW,
                DiscoveryStatus.NO_DISCOVERABLE_WEBSITE,
            ):
                return existing

        raw_candidates, rejected_candidates, primary_email_cls = self.candidate_extractor.extract_candidates_with_diagnostics(exhibitor)
        candidates = self._deduplicate_candidates(raw_candidates)
        evaluated: List[EvaluatedCandidate] = []

        for cand in candidates:
            if classify_domain_kind(cand.domain) is not None:
                evaluated.append(score_candidate(exhibitor, cand, None, self.scoring_config))
                continue
            try:
                crawl_summary = self.crawler.crawl_company(cand.url, exhibitor_id=exhibitor.id)
            except Exception as crawl_exc:
                logger.debug("Candidate crawl failed for %s: %s", cand.url, crawl_exc)
                crawl_summary = None
            evaluated.append(score_candidate(exhibitor, cand, crawl_summary, self.scoring_config))

        official_sorted = sorted(
            [e for e in evaluated if e.classification == CandidateClassification.OFFICIAL_WEBSITE],
            key=lambda e: e.confidence_score,
            reverse=True,
        )
        best = official_sorted[0] if official_sorted else (evaluated[0] if evaluated else None)

        if not official_sorted or best is None or best.confidence_score == 0:
            rec = DiscoveryRecord(
                exhibitor_id=exhibitor.id,
                company_name=exhibitor.company_name,
                original_website=exhibitor.website,
                suggested_url=None,
                candidate_domain=None,
                confidence_score=0,
                confidence_band=DiscoveryConfidenceBand.NONE,
                discovery_status=DiscoveryStatus.NO_DISCOVERABLE_WEBSITE,
                decision_reason=best.reason if best else "No valid website candidate found in Agent 1 exhibitor data.",
                evidence_signals=best.evidence_signals if best else [],
                candidates=evaluated,
                candidate_source_type=best.source_type if best else None,
                email_classification=primary_email_cls,
                rejected_candidates=rejected_candidates,
            )
            return self.repository.upsert_record(rec)

        # Sibling matches must NEVER be auto-approved
        is_sibling_best = best.source_type == CandidateSourceType.SIBLING_WEBSITE
        if (
            auto_approve_high_confidence
            and not is_sibling_best
            and best.confidence_band == DiscoveryConfidenceBand.HIGH
            and best.mandatory_checks_passed
        ):
            status = DiscoveryStatus.AUTO_APPROVED
        else:
            status = DiscoveryStatus.PENDING_REVIEW

        rec = DiscoveryRecord(
            exhibitor_id=exhibitor.id,
            company_name=exhibitor.company_name,
            original_website=exhibitor.website,
            suggested_url=best.url,
            candidate_domain=best.domain,
            confidence_score=best.confidence_score,
            confidence_band=best.confidence_band,
            discovery_status=status,
            decision_reason=best.reason,
            evidence_signals=best.evidence_signals,
            candidates=evaluated,
            candidate_source_type=best.source_type,
            email_classification=primary_email_cls,
            rejected_candidates=rejected_candidates,
        )
        return self.repository.upsert_record(rec)

    def discover_batch(
        self,
        exhibitor_ids: Optional[List[str]] = None,
        scrape_job_id: Optional[str] = None,
        limit: int = 50,
        force_rescan: bool = False,
        auto_approve_high_confidence: bool = False,
    ) -> List[DiscoveryRecord]:
        target_ids: List[str] = []
        if exhibitor_ids:
            seen = set()
            for eid in exhibitor_ids:
                clean = str(eid).strip()
                if clean and clean not in seen:
                    seen.add(clean)
                    target_ids.append(clean)
        elif scrape_job_id:
            all_ex = self.reader.get_exhibitors_by_scrape_job_id(
                scrape_job_id,
                filter_criteria=RetrievalFilter(require_website=False),
            )
            target_ids = [e.id for e in all_ex if is_website_missing_or_invalid(e.website)]

        target_ids = target_ids[:limit]
        if not target_ids:
            return []

        results: List[DiscoveryRecord] = []
        workers = min(max(1, self.max_workers), len(target_ids))
        if workers == 1:
            for eid in target_ids:
                results.append(self.discover_for_exhibitor(eid, force_rescan, auto_approve_high_confidence))
            return results

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(self.discover_for_exhibitor, eid, force_rescan, auto_approve_high_confidence): eid
                for eid in target_ids
            }
            for fut in as_completed(futures):
                results.append(fut.result())
        return results

    def approve_candidate(
        self,
        discovery_id: str,
        selected_url: Optional[str] = None,
        reviewer_notes: Optional[str] = None,
    ) -> DiscoveryRecord:
        rec = self.repository.get_by_id(discovery_id)
        if not rec:
            raise ValueError(f"Discovery record '{discovery_id}' not found.")

        if rec.discovery_status in (DiscoveryStatus.REJECTED, DiscoveryStatus.NO_DISCOVERABLE_WEBSITE):
            raise ValueError(
                f"Cannot approve discovery record '{discovery_id}' in status '{rec.discovery_status.value}'; re-run discovery first."
            )

        approved_url = (selected_url or rec.suggested_url or "").strip()
        if not approved_url:
            raise ValueError("Cannot approve discovery record without a valid website URL.")

        if selected_url and rec.candidates:
            allowed_urls = {c.url.rstrip("/").lower() for c in rec.candidates if c.url}
            if rec.suggested_url:
                allowed_urls.add(rec.suggested_url.rstrip("/").lower())
            if approved_url.rstrip("/").lower() not in allowed_urls:
                raise ValueError("Selected URL does not belong to this exhibitor's evaluated candidates.")

        domain = (urlsplit(approved_url).hostname or "").lower().removeprefix("www.")
        if classify_domain_kind(domain) is not None:
            raise ValueError(f"Cannot approve third-party directory or social domain '{domain}' as official website.")

        if rec.discovery_status == DiscoveryStatus.APPROVED and rec.suggested_url == approved_url:
            return rec

        rec.suggested_url = approved_url
        rec.candidate_domain = domain
        rec.discovery_status = DiscoveryStatus.APPROVED
        rec.reviewed_at = datetime.now(timezone.utc)
        if reviewer_notes:
            rec.reviewer_notes = reviewer_notes
        return self.repository.upsert_record(rec)

    def reject_candidate(self, discovery_id: str, reviewer_notes: Optional[str] = None) -> DiscoveryRecord:
        rec = self.repository.get_by_id(discovery_id)
        if not rec:
            raise ValueError(f"Discovery record '{discovery_id}' not found.")
        rec.discovery_status = DiscoveryStatus.REJECTED
        rec.reviewed_at = datetime.now(timezone.utc)
        if reviewer_notes:
            rec.reviewer_notes = reviewer_notes
        return self.repository.upsert_record(rec)

    def mark_no_website(self, discovery_id: str, reviewer_notes: Optional[str] = None) -> DiscoveryRecord:
        rec = self.repository.get_by_id(discovery_id)
        if not rec:
            raise ValueError(f"Discovery record '{discovery_id}' not found.")
        rec.suggested_url = None
        rec.candidate_domain = None
        rec.discovery_status = DiscoveryStatus.NO_DISCOVERABLE_WEBSITE
        rec.reviewed_at = datetime.now(timezone.utc)
        if reviewer_notes:
            rec.reviewer_notes = reviewer_notes
        return self.repository.upsert_record(rec)

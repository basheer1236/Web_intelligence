"""
app/api/routes.py
FastAPI router defining the REST endpoints for Agent 2 Dashboard.
"""

import logging
from typing import Any, Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status as http_status
from fastapi.responses import StreamingResponse

from app.api.schemas import (
    AnalyzeUrlRequest,
    AnalyzeUrlResponse,
    BatchEnrichmentRequest,
    BatchEnrichmentResponse,
    BatchProgressResponse,
    CompanyProfileResponse,
    DashboardMetricsResponse,
    EnrichmentJobItem,
    EnrichmentJobListResponse,
    ExhibitorDetailResponse,
    ExhibitorListItem,
    ExhibitorListResponse,
    RecipeItem,
    ScrapeJobItem,
    StartEnrichmentRequest,
    StartEnrichmentResponse,
    TechnologyCatalogCategory,
)
from app.api.service import DashboardService
from app.core.exceptions import ExhibitorNotFoundError

logger = logging.getLogger("website_intel.api.routes")
router = APIRouter(prefix="/api", tags=["dashboard"])

# Global singleton or dependency injector for DashboardService
_service_instance: Optional[DashboardService] = None


def get_dashboard_service() -> DashboardService:
    global _service_instance
    if _service_instance is None:
        _service_instance = DashboardService()
    return _service_instance


def validate_uuid_param(val: str, name: str = "ID") -> str:
    """Validates UUID parameter string format."""
    try:
        parsed = uuid.UUID(val.strip())
        return str(parsed)
    except (ValueError, AttributeError) as exc:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {name} '{val}': must be a valid RFC 4122 UUID.",
        ) from exc


# ============================================================================
# Dashboard Metrics & Scrape Jobs
# ============================================================================

@router.get("/dashboard/metrics", response_model=DashboardMetricsResponse)
def get_metrics(
    scrape_job_id: Optional[str] = Query(None, description="Optional Scrape Job UUID to filter metrics"),
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve aggregate overview metrics across schemas, optionally filtered by scrape_job_id."""
    clean_job_id = None
    if scrape_job_id and scrape_job_id.strip():
        clean_job_id = validate_uuid_param(scrape_job_id, "Scrape Job ID")
    try:
        return service.get_dashboard_metrics(clean_job_id)
    except Exception as exc:
        logger.error(f"Error fetching dashboard metrics: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load dashboard metrics from database.",
        )


@router.get("/scrape-jobs", response_model=List[ScrapeJobItem])
def get_scrape_jobs(service: DashboardService = Depends(get_dashboard_service)):
    """Retrieve list of Agent 1 source scrape jobs."""
    try:
        return service.get_scrape_jobs()
    except Exception as exc:
        logger.error(f"Error fetching scrape jobs: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load scrape jobs.",
        )


@router.delete("/scrape-jobs/{scrape_job_id}")
def delete_scrape_job(
    scrape_job_id: str,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Permanently delete a scrape job and its orphan exhibitors across schemas."""
    clean_job_id = validate_uuid_param(scrape_job_id, "Scrape Job ID")
    try:
        res = service.delete_scrape_job(clean_job_id)
        return res
    except ValueError as ve:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=str(ve),
        )
    except Exception as exc:
        logger.error(f"Error deleting scrape job {clean_job_id}: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete scrape job: {exc}",
        )


# ============================================================================
# Exhibitors Explorer
# ============================================================================

@router.get("/exhibitors", response_model=ExhibitorListResponse)
def list_exhibitors(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    search: Optional[str] = Query(None, description="Search company name or website"),
    scrape_job_id: Optional[str] = Query(None, description="Filter by source scrape job UUID"),
    status: Optional[str] = Query(None, alias="status", description="Filter by enrichment status"),
    sort_by: str = Query("company_name", description="Field to sort by"),
    sort_dir: str = Query("asc", description="Sort direction (asc/desc)"),
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve a paginated list of Agent 1 exhibitors with current enrichment statuses."""
    if scrape_job_id:
        validate_uuid_param(scrape_job_id, "Scrape Job ID")

    try:
        items, total = service.get_exhibitors_paginated(
            page=page,
            page_size=page_size,
            search=search,
            scrape_job_id=scrape_job_id,
            status=status,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )
        total_pages = (total + page_size - 1) // page_size if total > 0 else 1
        return ExhibitorListResponse(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
    except Exception as exc:
        logger.error(f"Error listing exhibitors: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve exhibitors from database.",
        )


@router.get("/scrape-jobs/{scrape_job_id}/exhibitors", response_model=ExhibitorListResponse)
def list_exhibitors_by_scrape_job(
    scrape_job_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: Optional[str] = None,
    status: Optional[str] = Query(None, alias="status"),
    sort_by: str = Query("company_name"),
    sort_dir: str = Query("asc"),
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve paginated exhibitors for a specific scrape job."""
    clean_job_id = validate_uuid_param(scrape_job_id, "Scrape Job ID")
    return list_exhibitors(
        page=page,
        page_size=page_size,
        search=search,
        scrape_job_id=clean_job_id,
        status=status,
        sort_by=sort_by,
        sort_dir=sort_dir,
        service=service,
    )


@router.get("/exhibitors/{exhibitor_id}", response_model=ExhibitorDetailResponse)
def get_exhibitor(
    exhibitor_id: str,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve complete detail of a single exhibitor from Agent 1."""
    clean_id = validate_uuid_param(exhibitor_id, "Exhibitor ID")
    try:
        detail = service.get_exhibitor_detail(clean_id)
        if not detail:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Exhibitor '{clean_id}' not found in Agent 1 schema.",
            )
        return detail
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error fetching exhibitor {clean_id}: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch exhibitor detail.",
        )


@router.get("/exhibitors/{exhibitor_id}/enrichment-history", response_model=List[EnrichmentJobItem])
def get_enrichment_history(
    exhibitor_id: str,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve the complete enrichment execution history for an exhibitor."""
    clean_id = validate_uuid_param(exhibitor_id, "Exhibitor ID")
    try:
        return service.get_enrichment_history(clean_id)
    except Exception as exc:
        logger.error(f"Error fetching history for {clean_id}: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch enrichment history.",
        )


@router.get("/exhibitors/{exhibitor_id}/profile", response_model=CompanyProfileResponse)
def get_company_profile(
    exhibitor_id: str,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve the full persisted Agent 2 company profile for an exhibitor."""
    clean_id = validate_uuid_param(exhibitor_id, "Exhibitor ID")
    try:
        profile = service.get_company_profile(clean_id)
        if not profile:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"No enriched profile found for exhibitor '{clean_id}'.",
            )
        return profile
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error fetching profile for {clean_id}: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch company profile.",
        )


# ============================================================================
# Enrichment Execution & Dispatch
# ============================================================================

@router.post("/enrichments", response_model=StartEnrichmentResponse, status_code=http_status.HTTP_202_ACCEPTED)
def start_enrichment(
    req: StartEnrichmentRequest,
    service: DashboardService = Depends(get_dashboard_service),
):
    """
    Safely initiates Agent 2 enrichment against a single exhibitor.
    Validates presence, guards against duplicate active jobs, and returns 202 Accepted.
    """
    clean_id = validate_uuid_param(req.exhibitor_id, "Exhibitor ID")
    try:
        res = service.start_single_enrichment(clean_id)
        return res
    except ExhibitorNotFoundError as not_found:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail=str(not_found))
    except ValueError as val_err:
        raise HTTPException(status_code=http_status.HTTP_400_BAD_REQUEST, detail=str(val_err))
    except Exception as exc:
        logger.error(f"Failed starting enrichment for {clean_id}: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed initiating enrichment: {exc}",
        )


@router.post("/enrichments/batch", response_model=BatchEnrichmentResponse, status_code=http_status.HTTP_202_ACCEPTED)
def start_batch_enrichment(
    req: BatchEnrichmentRequest,
    service: DashboardService = Depends(get_dashboard_service),
):
    """
    Initiates batch enrichment for all eligible exhibitors from a source scrape job URL
    or an explicit list of exhibitor IDs.
    """
    clean_job_id = None
    if req.scrape_job_id and str(req.scrape_job_id).strip():
        clean_job_id = validate_uuid_param(str(req.scrape_job_id), "Scrape Job ID")

    clean_eids = []
    if req.exhibitor_ids:
        for eid in req.exhibitor_ids:
            clean_eids.append(validate_uuid_param(str(eid), "Exhibitor ID"))

    if not clean_job_id and not clean_eids:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="Either scrape_job_id or exhibitor_ids must be provided.",
        )

    try:
        res = service.start_batch_enrichment(
            scrape_job_id=clean_job_id,
            exhibitor_ids=clean_eids if clean_eids else None,
            status_filter=req.status_filter or "UNPROCESSED",
            limit=req.limit or 500,
        )
        return res
    except Exception as exc:
        logger.error(f"Failed initiating batch enrichment: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed initiating batch enrichment: {exc}",
        )



@router.get("/enrichments/batches/latest", response_model=Optional[BatchProgressResponse])
def get_latest_batch_progress(
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve real-time progress for the latest bulk enrichment batch."""
    return service.get_latest_batch_progress()


@router.get("/enrichments/batches/{batch_id}", response_model=BatchProgressResponse)
def get_batch_progress(
    batch_id: str,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve real-time per-exhibitor progress for a specific bulk enrichment batch."""
    clean_id = validate_uuid_param(batch_id, "Batch ID")
    prog = service.get_batch_progress(clean_id)
    if not prog:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Batch '{clean_id}' not found.",
        )
    return prog


@router.get("/enrichments/{job_id}", response_model=EnrichmentJobItem)
def get_enrichment_job_status(
    job_id: str,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Poll the real-time execution status and telemetry of an enrichment job."""
    clean_id = validate_uuid_param(job_id, "Job ID")
    try:
        job = service.get_enrichment_job(clean_id)
        if not job:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Enrichment job '{clean_id}' not found.",
            )
        return job
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"Error fetching job {clean_id}: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch job status.",
        )


# ============================================================================
# Extraction History, Technology Catalog, Ad-Hoc Studio Analysis & Recipes
# ============================================================================

@router.get("/enrichments", response_model=EnrichmentJobListResponse)
def list_enrichment_jobs(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    status: Optional[str] = Query(None, description="Filter by status (COMPLETED, FAILED, RUNNING, PENDING)"),
    search: Optional[str] = Query(None, description="Search company name or target URL"),
    service: DashboardService = Depends(get_dashboard_service),
):
    """Retrieve chronological log of all enrichment and extraction jobs."""
    try:
        items, total = service.get_enrichment_jobs_paginated(
            page=page,
            page_size=page_size,
            status=status,
            search=search,
        )
        total_pages = (total + page_size - 1) // page_size if total > 0 else 1
        return EnrichmentJobListResponse(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
    except Exception as exc:
        logger.error(f"Error listing enrichment jobs: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve enrichment jobs.",
        )


@router.get("/technologies/catalog", response_model=List[TechnologyCatalogCategory])
def get_technology_catalog(service: DashboardService = Depends(get_dashboard_service)):
    """Retrieve aggregated technology stack catalog grouped by category."""
    try:
        return service.get_technology_catalog()
    except Exception as exc:
        logger.error(f"Error fetching technology catalog: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve technology catalog.",
        )


@router.get("/recipes", response_model=List[RecipeItem])
def get_recipes(service: DashboardService = Depends(get_dashboard_service)):
    """Retrieve pre-configured scraping recipe templates."""
    try:
        return service.get_recipes()
    except Exception as exc:
        logger.error(f"Error fetching recipes: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve recipes.",
        )


@router.post("/analyze-url", response_model=AnalyzeUrlResponse)
def analyze_url(
    req: AnalyzeUrlRequest,
    service: DashboardService = Depends(get_dashboard_service),
):
    """
    Safely executes live ad-hoc crawling and deterministic intelligence extraction
    against a target website URL using Scrapling or legacy parser under full SSRF protection.
    """
    if not req.target_url or not req.target_url.strip():
        raise HTTPException(status_code=http_status.HTTP_400_BAD_REQUEST, detail="target_url is required.")
    try:
        return service.analyze_url(
            target_url=req.target_url,
            company_name=req.company_name,
            parser_name=req.parser or "scrapling",
        )
    except Exception as exc:
        logger.error(f"Error analyzing URL {req.target_url}: {exc}", exc_info=True)
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Analysis failed: {exc}",
        )


@router.get("/exports")
def export_dataset(
    format: str = Query("csv", description="Export format: csv or json"),
    dataset: str = Query("all", description="Dataset filter: all, enriched, or websites"),
    scrape_job_id: Optional[str] = Query(None, description="Optional Scrape Job UUID"),
    status: Optional[str] = Query(None, description="Optional enrichment status filter"),
    search: Optional[str] = Query(None, description="Optional search query"),
    limit: Optional[int] = Query(None, ge=1, le=50000, description="Optional maximum number of records to export"),
    service: DashboardService = Depends(get_dashboard_service),
):
    """Streams full dataset export (CSV or JSON) matching the active filters without crawling."""
    fmt = format.strip().lower()
    if fmt not in ("csv", "json"):
        raise HTTPException(status_code=http_status.HTTP_400_BAD_REQUEST, detail="format must be 'csv' or 'json'.")
    ds = dataset.strip().lower()
    if ds not in ("all", "enriched", "websites"):
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail="dataset must be 'all', 'enriched', or 'websites'.",
        )
    clean_job_id = _validate_uuid(scrape_job_id, "Scrape Job ID") if scrape_job_id and scrape_job_id.strip() else None
    media_type = "text/csv; charset=utf-8" if fmt == "csv" else "application/json"
    filename = f"agent2_{ds}_export.{fmt}"
    return StreamingResponse(
        service.stream_export(
            export_format=fmt,
            scrape_job_id=clean_job_id,
            status_filter=status,
            search=search,
            dataset=ds,
            limit=limit,
        ),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/discoveries")
def list_discoveries(
    status: Optional[str] = Query(None, description="Filter by discovery status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    service: DashboardService = Depends(get_dashboard_service),
):
    """Lists discovered website candidates and their review statuses."""
    return service.list_discoveries(status=status, page=page, page_size=page_size)


@router.post("/discoveries/run")
def run_discovery(
    payload: Dict[str, Any],
    service: DashboardService = Depends(get_dashboard_service),
):
    """Runs bounded website discovery for exhibitors with missing or invalid URLs."""
    return service.run_discovery(
        scrape_job_id=payload.get("scrape_job_id"),
        exhibitor_ids=payload.get("exhibitor_ids"),
        limit=int(payload.get("limit", 25)),
        force_rescan=bool(payload.get("force_rescan", False)),
        auto_approve_high_confidence=bool(payload.get("auto_approve_high_confidence", False)),
    )


@router.post("/discoveries/{discovery_id}/approve")
def approve_discovery(
    discovery_id: str,
    payload: Optional[Dict[str, Any]] = None,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Approves a discovered website URL and optionally dispatches enrichment."""
    body = payload or {}
    try:
        return service.approve_discovery(
            discovery_id=discovery_id,
            selected_url=body.get("selected_url"),
            reviewer_notes=body.get("reviewer_notes"),
            trigger_enrichment=bool(body.get("trigger_enrichment", True)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=http_status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/discoveries/{discovery_id}/reject")
def reject_discovery(
    discovery_id: str,
    payload: Optional[Dict[str, Any]] = None,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Rejects a discovered website candidate."""
    body = payload or {}
    try:
        return service.reject_discovery(discovery_id=discovery_id, reviewer_notes=body.get("reviewer_notes"))
    except ValueError as exc:
        raise HTTPException(status_code=http_status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/discoveries/{discovery_id}/no-website")
def mark_discovery_no_website(
    discovery_id: str,
    payload: Optional[Dict[str, Any]] = None,
    service: DashboardService = Depends(get_dashboard_service),
):
    """Marks an exhibitor as having no discoverable website."""
    body = payload or {}
    try:
        return service.mark_discovery_no_website(discovery_id=discovery_id, reviewer_notes=body.get("reviewer_notes"))
    except ValueError as exc:
        raise HTTPException(status_code=http_status.HTTP_400_BAD_REQUEST, detail=str(exc))


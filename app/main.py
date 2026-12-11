"""
app/main.py
Production CLI entry point for Agent 2: Website Intelligence Agent.
Provides operator commands for single-exhibitor enrichment, batch processing,
scrape-job enrichment, profile retrieval, and operational health checks.

Uses existing public orchestrator interfaces (WebsiteIntelligenceAgent)
without bypassing architecture, crawler security, or persistence boundaries.
"""

import argparse
from datetime import datetime, timezone
import json
import logging
import os
import re
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import uuid

from app.agent import BatchEnrichmentSummary, RetryBatchSummary, WebsiteIntelligenceAgent
from app.config import DatabaseRole, DatabaseSettings, get_db_settings
from app.core.exceptions import (
    ExhibitorNotFoundError,
    InvalidTargetError,
    PersistenceIntegrityError,
    WebsiteIntelError,
)
from app.db.connection import DatabaseManager, get_db_manager

# Exit code conventions
EXIT_SUCCESS = 0
EXIT_RUNTIME_FAILURE = 1
EXIT_INVALID_ARGUMENTS = 2
EXIT_RECORD_NOT_FOUND = 3

logger = logging.getLogger("website_intel.cli")


# ============================================================================
# Utilities & Sanitization
# ============================================================================

def sanitize_output(msg: str) -> str:
    """Masks database passwords, connection credentials, and tokens from CLI output."""
    if not msg:
        return ""
    # Mask password=... in connection strings or exception messages
    sanitized = re.sub(r"password=([^\s]+)", "password=***", msg, flags=re.IGNORECASE)
    # Mask postgresql://...:password@...
    sanitized = re.sub(r"(://[^:]+:)([^@]+)(@)", r"\1***\3", sanitized)
    # Mask Bearer tokens and API keys
    sanitized = re.sub(r"(Bearer\s+)([^\s]+)", r"\1***", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"(api[_-]?key[=:]\s*)([^\s]+)", r"\1***", sanitized, flags=re.IGNORECASE)
    return sanitized


def validate_uuid(val: Any, arg_name: str = "UUID") -> str:
    """Validates that an argument is a valid, non-empty RFC 4122 UUID string."""
    if not val or not isinstance(val, str) or not val.strip():
        raise ValueError(f"{arg_name} must be a valid non-empty UUID string.")
    clean = val.strip()
    try:
        parsed = uuid.UUID(clean)
        return str(parsed)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Invalid {arg_name} '{clean}': must be a valid UUID format.") from exc


# ============================================================================
# Command Handlers
# ============================================================================

def handle_enrich_single(
    args: argparse.Namespace,
    agent_factory: Optional[Callable[..., WebsiteIntelligenceAgent]] = None,
) -> int:
    """Handles the 'enrich-single' command."""
    try:
        clean_id = validate_uuid(args.exhibitor_id, "Exhibitor ID")
    except ValueError as val_err:
        print(f"Error: {val_err}", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS

    agent = agent_factory() if agent_factory else WebsiteIntelligenceAgent()
    try:
        result = agent.enrich_exhibitor(clean_id)
    except ExhibitorNotFoundError as not_found_err:
        print(f"Not Found: {not_found_err}", file=sys.stderr)
        return EXIT_RECORD_NOT_FOUND
    except InvalidTargetError as inv_err:
        print(f"Error: {inv_err}", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS
    except Exception as exc:
        print(f"Runtime Failure: {sanitize_output(str(exc))}", file=sys.stderr)
        return EXIT_RUNTIME_FAILURE
    finally:
        agent.close()

    status = result.get("status")
    if getattr(args, "json", False):
        print(json.dumps(result, indent=2, default=str))
    else:
        print("=" * 60)
        print("Website Intelligence Single Exhibitor Enrichment")
        print("=" * 60)
        print(f"Exhibitor ID:       {result.get('exhibitor_id')}")
        print(f"Company Name:       {result.get('company_name') or 'N/A'}")
        print(f"Status:             {status}")
        print(f"Website URL:        {result.get('website_url') or 'N/A'}")
        print(f"Canonical Origin:   {result.get('canonical_origin') or 'N/A'}")
        print(f"Job ID:             {result.get('job_id') or 'N/A'}")
        print(f"Profile ID:         {result.get('profile_id') or 'N/A'}")
        print(f"Pages Crawled:      {result.get('pages_crawled', 0)}")
        print(f"Completeness Score: {result.get('completeness_score') if result.get('completeness_score') is not None else 'N/A'}")
        print(f"Confidence Score:   {result.get('confidence_score') if result.get('confidence_score') is not None else 'N/A'}")
        if result.get("error"):
            print(f"Error Details:      {sanitize_output(str(result.get('error')))}")

    if status in ("COMPLETED", "SKIPPED_NO_WEBSITE", "ATTACHED"):
        return EXIT_SUCCESS
    return EXIT_RUNTIME_FAILURE


def handle_enrich_batch(
    args: argparse.Namespace,
    agent_factory: Optional[Callable[..., WebsiteIntelligenceAgent]] = None,
) -> int:
    """Handles the 'enrich-batch' command."""
    raw_ids: List[str] = getattr(args, "exhibitor_ids", []) or []
    if not raw_ids:
        print("Error: --exhibitor-ids must contain at least one exhibitor UUID.", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS

    clean_ids: List[str] = []
    for idx, raw_id in enumerate(raw_ids):
        try:
            clean_ids.append(validate_uuid(raw_id, f"Exhibitor ID at position {idx}"))
        except ValueError as val_err:
            print(f"Error: {val_err}", file=sys.stderr)
            return EXIT_INVALID_ARGUMENTS

    max_workers = getattr(args, "max_workers", 3) or 3
    agent = agent_factory() if agent_factory else WebsiteIntelligenceAgent(max_workers=max_workers)
    try:
        summary: BatchEnrichmentSummary = agent.enrich_batch(clean_ids)
    except Exception as exc:
        print(f"Batch Execution Failure: {sanitize_output(str(exc))}", file=sys.stderr)
        return EXIT_RUNTIME_FAILURE
    finally:
        agent.close()

    if getattr(args, "json", False):
        print(summary.model_dump_json(indent=2))
    else:
        print("=" * 60)
        print("Website Intelligence Batch Enrichment Summary")
        print("=" * 60)
        print(f"Total Requested:    {summary.total_requested}")
        print(f"Total Processed:    {summary.total_processed}")
        print(f"Successful:         {summary.successful}")
        print(f"Failed:             {summary.failed}")
        print(f"Skipped (No Web):   {summary.skipped_no_website}")
        print(f"Skipped (Missing):  {summary.skipped_missing}")
        print(f"Skipped (Duplicate):{summary.skipped_duplicates}")
        print(f"Duration:           {summary.duration_seconds:.2f}s")

        if summary.results:
            print("\nExhibitor Results:")
            for item in summary.results:
                eid = item.get("exhibitor_id")
                st = item.get("status")
                name = item.get("company_name") or ""
                err = item.get("error")
                err_str = f" - Error: {sanitize_output(str(err))}" if err else ""
                print(f"  [{st:<18}] {eid} {name}{err_str}")

    if summary.total_requested > 0 and summary.skipped_missing == summary.total_requested:
        return EXIT_RECORD_NOT_FOUND
    if summary.failed > 0:
        return EXIT_RUNTIME_FAILURE
    return EXIT_SUCCESS


def handle_enrich_scrape_job(
    args: argparse.Namespace,
    agent_factory: Optional[Callable[..., WebsiteIntelligenceAgent]] = None,
) -> int:
    """Handles the 'enrich-scrape-job' command."""
    try:
        clean_job_id = validate_uuid(args.scrape_job_id, "Scrape Job ID")
    except ValueError as val_err:
        print(f"Error: {val_err}", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS

    require_website = getattr(args, "require_website", False)
    limit = getattr(args, "limit", None)

    agent = agent_factory() if agent_factory else WebsiteIntelligenceAgent()
    try:
        summary: BatchEnrichmentSummary = agent.enrich_scrape_job(
            scrape_job_id=clean_job_id,
            require_website=require_website,
            limit=limit,
        )
    except InvalidTargetError as inv_err:
        print(f"Error: {inv_err}", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS
    except Exception as exc:
        print(f"Scrape Job Execution Failure: {sanitize_output(str(exc))}", file=sys.stderr)
        return EXIT_RUNTIME_FAILURE
    finally:
        agent.close()

    if getattr(args, "json", False):
        print(summary.model_dump_json(indent=2))
    else:
        print("=" * 60)
        print("Website Intelligence Scrape Job Enrichment Summary")
        print("=" * 60)
        print(f"Scrape Job ID:      {clean_job_id}")
        print(f"Total Targets:      {summary.total_requested}")
        print(f"Total Processed:    {summary.total_processed}")
        print(f"Successful:         {summary.successful}")
        print(f"Failed:             {summary.failed}")
        print(f"Skipped (No Web):   {summary.skipped_no_website}")
        print(f"Skipped (Missing):  {summary.skipped_missing}")
        print(f"Duration:           {summary.duration_seconds:.2f}s")

    if summary.total_requested == 0 and summary.errors:
        print(f"\nNotice: {summary.errors[0]}", file=sys.stderr)
        return EXIT_RECORD_NOT_FOUND
    if summary.failed > 0:
        return EXIT_RUNTIME_FAILURE
    return EXIT_SUCCESS


def handle_get_profile(
    args: argparse.Namespace,
    agent_factory: Optional[Callable[..., WebsiteIntelligenceAgent]] = None,
) -> int:
    """Handles the 'get-profile' command."""
    try:
        clean_id = validate_uuid(args.exhibitor_id, "Exhibitor ID")
    except ValueError as val_err:
        print(f"Error: {val_err}", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS

    agent = agent_factory() if agent_factory else WebsiteIntelligenceAgent()
    try:
        profile = agent.get_profile(clean_id)
    except ExhibitorNotFoundError as not_found_err:
        print(f"Not Found: {not_found_err}", file=sys.stderr)
        return EXIT_RECORD_NOT_FOUND
    except InvalidTargetError as inv_err:
        print(f"Error: {inv_err}", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS
    except Exception as exc:
        print(f"Profile Retrieval Failure: {sanitize_output(str(exc))}", file=sys.stderr)
        return EXIT_RUNTIME_FAILURE
    finally:
        agent.close()

    if profile is None:
        print(f"Not Found: No company intelligence profile exists for exhibitor '{clean_id}'.", file=sys.stderr)
        return EXIT_RECORD_NOT_FOUND

    if getattr(args, "json", False):
        print(json.dumps(profile, indent=2, default=str))
    else:
        print("=" * 60)
        print("Company Intelligence Profile")
        print("=" * 60)
        print(f"Profile ID:         {profile.get('id')}")
        print(f"Exhibitor ID:       {profile.get('exhibitor_id')}")
        print(f"Company Name:       {profile.get('company_name') or 'N/A'}")
        print(f"Version:            {profile.get('version_number')} (Latest: {profile.get('is_latest')})")
        print(f"Website URL:        {profile.get('final_website_url') or profile.get('canonical_origin') or 'N/A'}")
        print(f"Completeness Score: {profile.get('completeness_score', 0.0)}")
        print(f"Confidence Score:   {profile.get('confidence_score', 0.0)}")

        techs = profile.get("technologies") or []
        print(f"\nTechnologies ({len(techs)}):")
        for t in techs:
            tname = t.get("technology_name")
            cat = t.get("category")
            conf = t.get("confidence_score") or t.get("confidence")
            print(f"  - {tname} ({cat}) [confidence: {conf}]")

        products = profile.get("products") or []
        print(f"\nProducts & Offerings ({len(products)}):")
        for p in products:
            pname = p.get("product_name") or p.get("name")
            print(f"  - {pname}")

        contacts = profile.get("contacts") or []
        print(f"\nContacts ({len(contacts)}):")
        for c in contacts:
            ctype = c.get("contact_type")
            cval = c.get("contact_value")
            print(f"  - {ctype}: {cval}")

        locations = profile.get("locations") or []
        print(f"\nLocations ({len(locations)}):")
        for loc in locations:
            city = loc.get("city") or ""
            country = loc.get("country") or ""
            addr = loc.get("raw_address") or f"{city}, {country}".strip(", ")
            print(f"  - {addr}")

    return EXIT_SUCCESS


def handle_health_check(
    args: argparse.Namespace,
    db_manager: Optional[DatabaseManager] = None,
) -> int:
    """
    Performs read-only configuration and connectivity health checks.
    Never exposes passwords, tokens, or raw DSNs.
    """
    health_status: Dict[str, Any] = {
        "status": "HEALTHY",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "components": {},
    }
    is_healthy = True

    # 1. Configuration inspection
    try:
        settings: DatabaseSettings = get_db_settings()
        health_status["components"]["configuration"] = {
            "status": "OK",
            "host": settings.host,
            "database": settings.database,
            "user": settings.user,
            "sslmode": settings.sslmode,
            "readonly_schema": settings.readonly_schema,
        }
    except Exception as conf_err:
        is_healthy = False
        health_status["components"]["configuration"] = {
            "status": "FAIL",
            "error": sanitize_output(str(conf_err)),
        }

    # 2. Database read-only connectivity inspection
    manager = db_manager or get_db_manager()
    try:
        with manager.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_user, session_user, current_database(), version();")
                db_info = cur.fetchone()
                
                ssl_in_use = getattr(conn.pgconn, "ssl_in_use", False)
                
                # Check read-only accessibility of Agent 1 and Agent 2 schemas
                cur.execute("SELECT COUNT(*) as c FROM information_schema.tables WHERE table_schema = 'website_intel';")
                intel_tables = cur.fetchone()["c"]

                cur.execute(f"SELECT COUNT(*) as c FROM information_schema.tables WHERE table_schema = '{settings.readonly_schema}';")
                agent1_tables = cur.fetchone()["c"]

                health_status["components"]["database"] = {
                    "status": "OK",
                    "role": db_info["current_user"],
                    "database": db_info["current_database"],
                    "ssl_active": bool(ssl_in_use),
                    "website_intel_tables": intel_tables,
                    "agent1_tables_visible": agent1_tables,
                }
    except Exception as db_err:
        is_healthy = False
        health_status["components"]["database"] = {
            "status": "FAIL",
            "error": sanitize_output(str(db_err)),
        }

    if not is_healthy:
        health_status["status"] = "UNHEALTHY"

    if getattr(args, "json", False):
        print(json.dumps(health_status, indent=2))
    else:
        print("=" * 60)
        print("Website Intelligence Agent Health Check")
        print("=" * 60)
        print(f"Overall Status:     {health_status['status']}")
        conf_comp = health_status["components"].get("configuration", {})
        print(f"Configuration:      {conf_comp.get('status')} (host: {conf_comp.get('host')}, db: {conf_comp.get('database')})")
        db_comp = health_status["components"].get("database", {})
        if db_comp.get("status") == "OK":
            print(f"Database:           OK (user: {db_comp.get('role')}, ssl: {db_comp.get('ssl_active')})")
            print(f"Schema Visibility:  website_intel ({db_comp.get('website_intel_tables')} tables) | {settings.readonly_schema} ({db_comp.get('agent1_tables_visible')} tables)")
        else:
            print(f"Database:           FAIL ({sanitize_output(str(db_comp.get('error')))})")

    return EXIT_SUCCESS if is_healthy else EXIT_RUNTIME_FAILURE


def handle_retry_failed_jobs(
    args: argparse.Namespace,
    agent_factory: Optional[Callable[..., WebsiteIntelligenceAgent]] = None,
) -> int:
    """Handles the 'retry-failed-jobs' command."""
    clean_job_id = None
    if getattr(args, "job_id", None):
        try:
            clean_job_id = validate_uuid(args.job_id, "Job ID")
        except ValueError as val_err:
            print(f"Error: {val_err}", file=sys.stderr)
            return EXIT_INVALID_ARGUMENTS

    max_attempts = getattr(args, "max_attempts", 3) or 3
    if max_attempts < 1:
        print("Error: --max-attempts must be an integer >= 1", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS

    base_backoff = getattr(args, "base_backoff", 1.0)
    if base_backoff < 0.0:
        print("Error: --base-backoff cannot be negative", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS

    max_backoff = getattr(args, "max_backoff", 30.0)
    if max_backoff < base_backoff:
        print("Error: --max-backoff must be >= --base-backoff", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS

    dry_run = getattr(args, "dry_run", False)

    agent = agent_factory() if agent_factory else WebsiteIntelligenceAgent()
    try:
        summary: RetryBatchSummary = agent.retry_failed_jobs(
            job_id=clean_job_id,
            max_attempts=max_attempts,
            base_backoff_seconds=base_backoff,
            max_backoff_seconds=max_backoff,
            dry_run=dry_run,
        )
    except ExhibitorNotFoundError as not_found:
        print(f"Not Found: {not_found}", file=sys.stderr)
        return EXIT_RECORD_NOT_FOUND
    except (InvalidTargetError, ValueError) as inv_err:
        print(f"Error: {inv_err}", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS
    except Exception as exc:
        print(f"Runtime Failure: {sanitize_output(str(exc))}", file=sys.stderr)
        return EXIT_RUNTIME_FAILURE
    finally:
        agent.close()

    if getattr(args, "json", False):
        print(json.dumps(summary.model_dump(), indent=2, default=str))
    else:
        print("=" * 60)
        mode_str = "DRY-RUN INSPECTION" if dry_run else "RETRY EXECUTION"
        print(f"Enrichment Job Retry Summary ({mode_str})")
        print("=" * 60)
        print(f"Total Failed Jobs:  {summary.total_failed_jobs}")
        print(f"Eligible for Retry: {summary.eligible_jobs}")
        print(f"Ineligible/Skipped: {summary.ineligible_jobs}")
        if not dry_run:
            print(f"Retried Jobs:       {summary.retried_jobs}")
            print(f"Successful Retries: {summary.successful_jobs}")
            print(f"Still Failed:       {summary.still_failed_jobs}")
        print(f"Duration:           {summary.duration_seconds:.2f}s")
        print("-" * 60)
        for r in summary.results:
            jid = r.get("job_id", "")
            status = r.get("status", "")
            err = r.get("error") or ""
            print(f"  • Job {jid[:8]}... -> {status}" + (f" ({err})" if err else ""))

    if dry_run or summary.still_failed_jobs == 0:
        return EXIT_SUCCESS
    return EXIT_RUNTIME_FAILURE


def handle_status(
    args: argparse.Namespace,
    agent_factory: Optional[Callable[..., WebsiteIntelligenceAgent]] = None,
    db_manager: Optional[DatabaseManager] = None,
) -> int:
    """Handles the 'status' command for operational visibility."""
    job_id = getattr(args, "job_id", None)
    exhibitor_id = getattr(args, "exhibitor_id", None)

    clean_job_id = None
    if job_id:
        try:
            clean_job_id = validate_uuid(job_id, "Job ID")
        except ValueError as err:
            print(f"Error: {err}", file=sys.stderr)
            return EXIT_INVALID_ARGUMENTS

    clean_ex_id = None
    if exhibitor_id:
        try:
            clean_ex_id = validate_uuid(exhibitor_id, "Exhibitor ID")
        except ValueError as err:
            print(f"Error: {err}", file=sys.stderr)
            return EXIT_INVALID_ARGUMENTS

    mgr = db_manager or get_db_manager()
    status_data: Dict[str, Any] = {"timestamp": datetime.now(timezone.utc).isoformat()}

    try:
        with mgr.connection(DatabaseRole.RUNTIME) as conn:
            with conn.cursor() as cur:
                if clean_job_id:
                    cur.execute(
                        """
                        SELECT id, exhibitor_id, request_type, status, total_targets,
                               successfully_enriched, failed_enrichment, duration_seconds,
                               error_summary, request_sequence, target_url, canonical_origin,
                               worker_id, lease_token, lease_expires_at, created_at, finished_at,
                               COALESCE((config->>'retry_attempt')::int, 0) as retry_attempt
                        FROM website_intel.enrichment_jobs
                        WHERE id = %s;
                        """,
                        (clean_job_id,),
                    )
                    job_row = cur.fetchone()
                    if not job_row:
                        print(f"Job '{clean_job_id}' not found.", file=sys.stderr)
                        return EXIT_RECORD_NOT_FOUND
                    status_data["job"] = dict(job_row)
                elif clean_ex_id:
                    cur.execute(
                        """
                        SELECT id, request_type, status, error_summary, created_at, finished_at
                        FROM website_intel.enrichment_jobs
                        WHERE exhibitor_id = %s
                        ORDER BY created_at DESC
                        LIMIT 5;
                        """,
                        (clean_ex_id,),
                    )
                    status_data["jobs"] = [dict(r) for r in cur.fetchall()]
                else:
                    cur.execute(
                        """
                        SELECT status, COUNT(*) as count
                        FROM website_intel.enrichment_jobs
                        GROUP BY status;
                        """
                    )
                    status_data["job_counts"] = {r["status"]: r["count"] for r in cur.fetchall()}
    except Exception as exc:
        print(f"Status query error: {sanitize_output(str(exc))}", file=sys.stderr)
        return EXIT_RUNTIME_FAILURE

    if getattr(args, "json", False):
        print(json.dumps(status_data, indent=2, default=str))
    else:
        print("=" * 60)
        print("Website Intelligence Agent Operational Status")
        print("=" * 60)
        if "job" in status_data:
            j = status_data["job"]
            print(f"Job ID:          {j.get('id')}")
            print(f"Exhibitor ID:    {j.get('exhibitor_id')}")
            print(f"Status:          {j.get('status')}")
            print(f"Retry Attempt:   {j.get('retry_attempt')}")
            print(f"Created At:      {j.get('created_at')}")
            print(f"Finished At:     {j.get('finished_at')}")
            if j.get("error_summary"):
                print(f"Error Summary:   {j.get('error_summary')}")
        elif "job_counts" in status_data:
            print("Aggregate Enrichment Job Status Counts:")
            for st, cnt in status_data["job_counts"].items():
                print(f"  • {st:<16} : {cnt}")
        elif "jobs" in status_data:
            print(f"Recent Jobs for Exhibitor {clean_ex_id}:")
            for j in status_data["jobs"]:
                print(f"  • Job {str(j.get('id'))[:8]}... [{j.get('status')}] ({j.get('created_at')})")

    return EXIT_SUCCESS


def handle_dashboard(args: argparse.Namespace) -> int:
    """Handles the 'dashboard' command by launching uvicorn bound strictly to loopback."""
    host = (getattr(args, "host", "127.0.0.1") or "127.0.0.1").strip()
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"Error: Local-only mode blocks binding to '{host}'. Use 127.0.0.1 or localhost.",
            file=sys.stderr,
        )
        return EXIT_INVALID_ARGUMENTS
    try:
        import uvicorn
        from app.api.app import app as fastapi_app
        print(f"Starting Agent 2 Control Dashboard on http://{host}:{args.port}")
        uvicorn.run(fastapi_app, host=host, port=args.port, reload=getattr(args, "reload", False))
        return EXIT_SUCCESS
    except ImportError as imp_err:
        print(f"Error: uvicorn and fastapi must be installed to run the dashboard: {imp_err}", file=sys.stderr)
        return EXIT_RUNTIME_FAILURE
    except Exception as exc:
        print(f"Failed starting dashboard server: {exc}", file=sys.stderr)
        return EXIT_RUNTIME_FAILURE


# ============================================================================
# Argument Parser Construction
# ============================================================================

def build_parser() -> argparse.ArgumentParser:
    """Constructs the top-level argparse ArgumentParser for Agent 2 CLI."""
    parser = argparse.ArgumentParser(
        prog="website-intel",
        description="Universal Exhibitor Intelligence Platform — Agent 2: Website Intelligence Agent CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Available subcommands")

    # Command A: enrich-single
    p_single = subparsers.add_parser("enrich-single", help="Enrich a single master exhibitor by UUID")
    p_single.add_argument("--exhibitor-id", required=True, help="Stable UUID of the master exhibitor to enrich")
    p_single.add_argument("--json", action="store_true", help="Format output as JSON")

    # Command B: enrich-batch
    p_batch = subparsers.add_parser("enrich-batch", help="Enrich a bounded list of master exhibitors")
    p_batch.add_argument("--exhibitor-ids", nargs="+", required=True, help="One or more exhibitor UUIDs separated by spaces")
    p_batch.add_argument("--max-workers", type=int, default=3, help="Max concurrent workers (default: 3)")
    p_batch.add_argument("--json", action="store_true", help="Format output as JSON")

    # Command C: enrich-scrape-job
    p_scrape = subparsers.add_parser("enrich-scrape-job", help="Enrich all exhibitors discovered in an Agent 1 scrape job")
    p_scrape.add_argument("--scrape-job-id", required=True, help="Stable UUID of the Agent 1 scrape job")
    p_scrape.add_argument("--require-website", action="store_true", help="Pre-filter only targets with website present")
    p_scrape.add_argument("--limit", type=int, default=None, help="Optional max targets ceiling to enrich")
    p_scrape.add_argument("--json", action="store_true", help="Format output as JSON")

    # Command D: get-profile
    p_prof = subparsers.add_parser("get-profile", help="Retrieve an existing enriched company profile")
    p_prof.add_argument("--exhibitor-id", required=True, help="Stable UUID of the master exhibitor")
    p_prof.add_argument("--json", action="store_true", help="Format output as JSON")

    # Command E: health-check
    p_health = subparsers.add_parser("health-check", help="Run read-only configuration and connectivity diagnostics")
    p_health.add_argument("--json", action="store_true", help="Format output as JSON")

    # Command F: retry-failed-jobs
    p_retry = subparsers.add_parser("retry-failed-jobs", help="Controlled bounded retry of failed enrichment jobs")
    p_retry.add_argument("--job-id", help="Optional specific job UUID to retry")
    p_retry.add_argument("--max-attempts", type=int, default=3, help="Max retry attempts ceiling (default: 3)")
    p_retry.add_argument("--base-backoff", type=float, default=1.0, help="Initial backoff delay in seconds (default: 1.0)")
    p_retry.add_argument("--max-backoff", type=float, default=30.0, help="Max backoff ceiling in seconds (default: 30.0)")
    p_retry.add_argument("--dry-run", action="store_true", help="Inspect and display eligible jobs without executing retries")
    p_retry.add_argument("--json", action="store_true", help="Format output as JSON")

    # Command G: status
    p_stat = subparsers.add_parser("status", help="Read-only inspection of enrichment job status")
    p_stat.add_argument("--job-id", help="Inspect specific job by UUID")
    p_stat.add_argument("--exhibitor-id", help="Inspect recent jobs for specific exhibitor UUID")
    p_stat.add_argument("--json", action="store_true", help="Format output as JSON")

    # Command H: dashboard
    p_dash = subparsers.add_parser("dashboard", help="Start the interactive Agent 2 Control Dashboard web server")
    p_dash.add_argument("--host", default="127.0.0.1", help="Host interface to bind (default: 127.0.0.1)")
    p_dash.add_argument("--port", type=int, default=8000, help="Port to bind (default: 8000)")
    p_dash.add_argument("--reload", action="store_true", help="Enable auto-reload for development")

    return parser


# ============================================================================
# Main Entry Point
# ============================================================================

def main(
    argv: Optional[Sequence[str]] = None,
    agent_factory: Optional[Callable[..., WebsiteIntelligenceAgent]] = None,
    db_manager: Optional[DatabaseManager] = None,
) -> int:
    """Top-level CLI execution entry point."""
    parser = build_parser()
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    if not args.subcommand:
        parser.print_help(sys.stderr)
        return EXIT_INVALID_ARGUMENTS

    if args.subcommand == "enrich-single":
        return handle_enrich_single(args, agent_factory=agent_factory)
    elif args.subcommand == "enrich-batch":
        return handle_enrich_batch(args, agent_factory=agent_factory)
    elif args.subcommand == "enrich-scrape-job":
        return handle_enrich_scrape_job(args, agent_factory=agent_factory)
    elif args.subcommand == "get-profile":
        return handle_get_profile(args, agent_factory=agent_factory)
    elif args.subcommand == "health-check":
        return handle_health_check(args, db_manager=db_manager)
    elif args.subcommand == "retry-failed-jobs":
        return handle_retry_failed_jobs(args, agent_factory=agent_factory)
    elif args.subcommand == "status":
        return handle_status(args, agent_factory=agent_factory, db_manager=db_manager)
    elif args.subcommand == "dashboard":
        return handle_dashboard(args)
    else:
        print(f"Unknown subcommand '{args.subcommand}'", file=sys.stderr)
        return EXIT_INVALID_ARGUMENTS


if __name__ == "__main__":
    sys.exit(main())

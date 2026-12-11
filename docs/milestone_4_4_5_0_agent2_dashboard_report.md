# Milestone 4.4.5.0 — Agent 2 Interactive Control Dashboard Report

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Execution Timestamp:** 2026-11-12T11:30:00+05:30 to 2026-11-12T11:40:00+05:30  
**Database:** Neon Cloud PostgreSQL (`neondb`), User: `website_intel_app` (least privilege)  
**Deliverables:** FastAPI backend API, Single Page Application frontend, CLI `dashboard` command, test suite, and architecture documentation.  

---

## 1. Executive Summary

Milestone 4.4.5.0 delivers an interactive, production-ready operational dashboard and API service layer for Agent 2 (**Website Intelligence Agent**). 

The dashboard enables operators to:
1. View aggregate intelligence metrics across schemas (`exhibitor_scraper` and `website_intel`).
2. Search, filter, and paginate Agent 1 master exhibitor records using read-only database connections.
3. Inspect detailed exhibitor source data, historical enrichment jobs, and completed company profiles.
4. Safely trigger single-exhibitor Agent 2 enrichment with operator confirmation, duplicate active job guards, and real-time execution tracking.

No database credentials, internal secrets, or shell commands are exposed to the browser. All long-running web crawls run asynchronously in background execution pools without blocking HTTP requests.

---

## 2. Architecture & Stack Selection

### 2.1. Framework Selection & Rationale

| Component | Selected Stack | Rationale |
| :--- | :--- | :--- |
| **Backend API Framework** | **FastAPI 0.162.5** + **Uvicorn** | Asynchronous, type-safe validation via Pydantic v2, native integration with existing agent models, high throughput, and automated OpenAPI contract documentation. |
| **Frontend UI Architecture** | **Modern SPA** (Tailwind CSS + Vanilla JS) | **Zero build toolchain requirement** (no npm, webpack, or Node.js build dependencies required on the host), eliminating Windows path/permission/packaging fragility while delivering instant loading, responsive dark-mode styling, and reactive state management. |
| **Execution Dispatcher** | `concurrent.futures.ThreadPoolExecutor` | Asynchronous single-exhibitor dispatch. When an operator triggers `Start Agent 2`, the API immediately returns `202 Accepted` with the job ID, allowing the browser to poll status while crawling and extraction progress safely in the background. |
| **Database Connectivity** | `DatabaseManager` (`psycopg_pool`) | Reuses the existing connection pool (`POSTGRES_MAX_CONN=10`) under the least-privilege runtime role `website_intel_app`. |

### 2.2. End-to-End Data Flow

```mermaid
sequenceDiagram
    autonumber
    actor Operator as Operator (Browser)
    participant UI as Control Dashboard (SPA)
    participant API as FastAPI Backend (/api)
    participant Svc as DashboardService
    participant DB as Neon PostgreSQL (neondb)
    participant Worker as Background Worker (Thread)
    participant Agent as WebsiteIntelligenceAgent

    Note over Operator,DB: 1. Explorer & Inspection Phase
    Operator->>UI: Open Exhibitor Explorer
    UI->>API: GET /api/exhibitors?page=1&status=ALL
    API->>Svc: get_exhibitors_paginated()
    Svc->>DB: SELECT e.*, lj.status FROM exhibitor_scraper.exhibitors (Read-Only)
    DB-->>Svc: Rows + Total Count
    Svc-->>API: Paginated Results
    API-->>UI: ExhibitorListResponse (200 OK)
    UI-->>Operator: Render Paginated Table

    Note over Operator,Agent: 2. Single-Exhibitor Dispatch Phase
    Operator->>UI: Click "Start Agent 2" on Exhibitor
    UI-->>Operator: Display Confirmation Modal (UUID, Company, URL, Warning)
    Operator->>UI: Confirm "Start Agent 2"
    UI->>API: POST /api/enrichments { exhibitor_id }
    API->>Svc: start_single_enrichment(exhibitor_id)
    Svc->>DB: Check for duplicate active job (PENDING/RUNNING)
    Svc->>DB: create_or_attach_enrichment_job()
    DB-->>Svc: job_id
    Svc->>Worker: submit(agent.enrich_exhibitor, exhibitor_id)
    Svc-->>API: { job_id, status: "PENDING" }
    API-->>UI: 202 Accepted { job_id }
    
    Note over UI,Worker: 3. Telemetry & Execution Tracking
    UI-->>Operator: Open Execution Tracker Modal
    loop Every 2 Seconds
        UI->>API: GET /api/enrichments/{job_id}
        API->>DB: Query job status & crawled_pages count
        DB-->>API: Status (RUNNING/COMPLETED/FAILED)
        API-->>UI: EnrichmentJobItem
        UI-->>Operator: Update Telemetry Progress
    end
    Worker->>Agent: Execute 6-stage crawl & extraction
    Agent->>DB: Persist profile & child records
```

---

## 3. Implemented API Contract

All endpoints require valid RFC 4122 UUIDs and return structured JSON responses.

### 3.1. Endpoints Overview

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | Serves the main Single Page Application HTML. |
| `GET` | `/health` | Health check returning service status and version. |
| `GET` | `/api/dashboard/metrics` | Aggregate metrics (exhibitor counts, profiles, job status distribution). |
| `GET` | `/api/scrape-jobs` | List of all Agent 1 source scrape jobs. |
| `GET` | `/api/exhibitors` | Paginated search and filtering of Agent 1 exhibitors with Agent 2 status. |
| `GET` | `/api/scrape-jobs/{scrape_job_id}/exhibitors` | Exhibitors discovered in a specific scrape job. |
| `GET` | `/api/exhibitors/{exhibitor_id}` | Complete master record from `exhibitor_scraper.exhibitors`. |
| `GET` | `/api/exhibitors/{exhibitor_id}/enrichment-history` | Execution history of all enrichment jobs for this exhibitor. |
| `GET` | `/api/exhibitors/{exhibitor_id}/profile` | Persisted company profile with child entities (tech stacks, contacts, locations). |
| `POST` | `/api/enrichments` | Dispatches asynchronous single-exhibitor enrichment. Returns `202 Accepted`. |
| `GET` | `/api/enrichments/{job_id}` | Polls real-time execution status, duration, crawled page count, and errors. |

### 3.2. Example Request & Response Payloads

#### `POST /api/enrichments` (Initiate Enrichment)
**Request:**
```json
{
  "exhibitor_id": "3fb3fedf-11c8-47b8-b27d-3ee53314f555"
}
```
**Response (`202 Accepted`):**
```json
{
  "job_id": "d0e14a51-9f22-48a3-b998-12e094f06121",
  "exhibitor_id": "3fb3fedf-11c8-47b8-b27d-3ee53314f555",
  "company_name": "Arbes Tools Pvt Ltd",
  "status": "PENDING",
  "message": "Enrichment dispatched successfully to background execution pool."
}
```

#### Duplicate Active Job Guard Response:
If an exhibitor is already running or pending, the endpoint prevents duplicate dispatch and returns the existing job:
```json
{
  "job_id": "d0e14a51-9f22-48a3-b998-12e094f06121",
  "exhibitor_id": "3fb3fedf-11c8-47b8-b27d-3ee53314f555",
  "company_name": "Arbes Tools Pvt Ltd",
  "status": "RUNNING",
  "message": "Enrichment already actively running or pending for this exhibitor."
}
```

---

## 4. Security & Operational Boundaries

1. **Agent 1 Schema Isolation:**
   - The API connects using the `website_intel_app` database role.
   - `exhibitor_scraper` permissions are strictly `SELECT`. All mutation attempts (`INSERT`, `UPDATE`, `DELETE`, `DROP`) are blocked by PostgreSQL grants and application-level assertions (`_assert_read_only`).
2. **No Direct Browser-to-Database Exposure:**
   - The browser never receives database credentials, connection strings, or direct SQL capabilities.
   - All database interaction occurs through typed Pydantic models in the FastAPI service layer.
3. **Crawler Guardrails Preserved:**
   - `SafeDNSAdapter` enforces DNS pinning and blocks DNS rebinding.
   - SSRF guardrails block RFC 1918 private subnets, loopbacks (`127.0.0.1`), link-local IPs, and cloud metadata endpoints.
   - Rate limiting and politeness delays (0.5s per origin) remain strictly enforced.
4. **No Arbitrary Shell Execution:**
   - The browser cannot trigger shell commands or CLI processes. Dispatches invoke python methods directly within isolated thread pools.
5. **Atomic Lease Fencing:**
   - Background execution preserves `claim_specific_job_lease` with `FOR UPDATE SKIP LOCKED`.

---

## 5. File Inventory

| Path | Change Type | Description |
| :--- | :--- | :--- |
| `app/api/__init__.py` | **Created** | Package initialization for API module. |
| `app/api/schemas.py` | **Created** | Pydantic v2 schemas for requests, responses, pagination, and telemetry. |
| `app/api/service.py` | **Created** | Service layer with database queries, duplicate guards, and background dispatch. |
| `app/api/routes.py` | **Created** | FastAPI router endpoints with UUID validation and HTTP error handling. |
| `app/api/app.py` | **Created** | FastAPI application factory, CORS, static file mounting, lifespan handler. |
| `app/static/index.html` | **Created** | Responsive SaaS dashboard Single Page Application. |
| `app/static/css/app.css` | **Created** | Dashboard styling, scrollbar, and status pulse animation rules. |
| `app/static/js/app.js` | **Created** | Frontend controller for state, API polling, filters, and modals. |
| `app/main.py` | **Modified** | Added `dashboard` CLI subcommand (`--host`, `--port`, `--reload`). |
| `requirements.txt` | **Modified** | Added `fastapi>=0.110.0`, `uvicorn>=0.28.0`, and `httpx>=0.27.0`. |
| `tests/test_api.py` | **Created** | 17 unit and integration tests covering endpoints, pagination, and error cases. |
| `tests/test_cli.py` | **Modified** | Added test verifying `dashboard` CLI subcommand invocation. |
| `docs/milestone_4_4_5_0_agent2_dashboard_report.md` | **Created** | Architecture documentation, API contract, and operational instructions. |

---

## 6. Verification & Test Results

### 6.1. API & CLI Test Suites

```powershell
cd C:\Users\RDGCC\website-intelligence-agent
$env:PYTHONPATH='.'
.\.venv\Scripts\python -m pytest tests/test_api.py tests/test_cli.py -v
```

**Results:**
- `tests/test_api.py`: **17 passed** in 0.50s.
  - `test_health_check` & `test_root_serves_html_dashboard`
  - `test_get_dashboard_metrics` & `test_get_scrape_jobs`
  - `test_list_exhibitors_paginated` & `test_list_exhibitors_filtering`
  - `test_list_exhibitors_invalid_scrape_job_uuid`
  - `test_get_exhibitor_detail_success`, `test_get_exhibitor_detail_not_found`, `test_get_exhibitor_detail_invalid_uuid`
  - `test_get_enrichment_history` & `test_get_company_profile`
  - `test_start_enrichment_dispatch_success`
  - `test_start_enrichment_duplicate_active_guard`
  - `test_start_enrichment_not_found` & `test_start_enrichment_missing_website`
  - `test_get_enrichment_job_status`
- `tests/test_cli.py`: **27 passed** in 0.44s.
- **Combined:** **44 passed, 0 failed in 0.94s**.

---

## 7. Local Startup Instructions

To start the dashboard locally:

### Option A: Using the Agent 2 CLI
```powershell
cd C:\Users\RDGCC\website-intelligence-agent
$env:PYTHONPATH='.'
.\.venv\Scripts\python -m app.main dashboard --host 127.0.0.1 --port 8000
```

### Option B: Using Uvicorn Directly
```powershell
cd C:\Users\RDGCC\website-intelligence-agent
$env:PYTHONPATH='.'
.\.venv\Scripts\python -m uvicorn app.api.app:app --host 127.0.0.1 --port 8000 --reload
```

Once running, navigate to:
- **Interactive UI:** `http://127.0.0.1:8000/`
- **Swagger API Docs:** `http://127.0.0.1:8000/docs`
- **ReDoc API Docs:** `http://127.0.0.1:8000/redoc`

---

## 8. Known Limitations & Next Steps

1. **Extraction Confidence Bug Remediation:**  
   As documented in Milestone 4.4.4.9F, 14 Pilot 2 jobs failed due to accessing `.confidence` on `ExtractedValue[str]` instead of `.evidence.heuristic_score`. When triggered from the UI, jobs encountering this error will report the exact failure message honestly in the Execution Tracker without crashing the API or worker thread. Remediation of this extraction calculation defect will be performed in a separate targeted milestone.
2. **Telemetry Validation Boundary:**  
   Sub-page timeout placeholder (`http_status=0`) schema validation will be updated in the crawler recorder.
3. **Single-Exhibitor Focus:**  
   The UI currently supports single-exhibitor on-demand enrichment (`Start Agent 2`). Batch execution remains available via CLI (`enrich-batch`) and can be exposed to the UI in a subsequent milestone.

---

## 9. Production Hotfix — UUID & Status Shadowing Resolution

During initial live browser access against Neon PostgreSQL, two runtime issues were identified and resolved:

### 1. Pydantic v2 `ResponseValidationError` on UUID types
- **Root Cause:** Psycopg 3 parses PostgreSQL `uuid` database columns as Python `uuid.UUID` objects. Pydantic v2 schemas expected `str` strictly on response models (`ScrapeJobItem`, `ExhibitorListItem`, etc.).
- **Fix:** 
  1. Updated [`app/api/schemas.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/api/schemas.py) to declare ID fields as `Union[str, UUID]`, allowing seamless JSON serialization.
  2. Updated [`app/api/service.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/api/service.py) SQL queries to cast UUID keys with `::text` (`e.id::text AS id`, etc.) for defense-in-depth.

### 2. FastAPI `status` Parameter Variable Shadowing
- **Root Cause:** In [`app/api/routes.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/api/routes.py), the query parameter `status: Optional[str] = Query(None, ...)` shadowed `from fastapi import status`. When an internal error occurred, accessing `status.HTTP_500_INTERNAL_SERVER_ERROR` raised `AttributeError: 'NoneType' object has no attribute 'HTTP_500_INTERNAL_SERVER_ERROR'`.
- **Fix:**
  1. Aliased the FastAPI status module import as `from fastapi import status as http_status`.
  2. Renamed query parameters to `status_filter: Optional[str] = Query(None, alias="status", ...)` in `list_exhibitors()` and `list_exhibitors_by_scrape_job()`.

### 3. WebsiteIntelligenceAgent Initialization Parameter
- **Root Cause:** In [`app/api/service.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/api/service.py), `start_single_enrichment()` instantiated `WebsiteIntelligenceAgent(db_manager=self.db_manager)`. `WebsiteIntelligenceAgent.__init__()` uses global singleton connection managers and does not accept `db_manager` as a keyword argument, raising `TypeError: WebsiteIntelligenceAgent.__init__() got an unexpected keyword argument 'db_manager'`.
- **Fix:** Removed the unexpected `db_manager` keyword argument, calling `WebsiteIntelligenceAgent()` directly for both pre-registration and background thread execution.

### Verification
- Executed live API test script querying Neon PostgreSQL:
  - `GET /api/dashboard/metrics` -> **200 OK** (455 exhibitors, 402 with websites, 18 enriched profiles)
  - `GET /api/scrape-jobs` -> **200 OK** (1 scrape job returned with string ID)
  - `GET /api/exhibitors?page=1&page_size=5` -> **200 OK** (5 exhibitors returned)
  - `GET /api/exhibitors/{id}` -> **200 OK**
  - `GET /api/exhibitors/{id}/enrichment-history` -> **200 OK**
  - `POST /api/enrichments` -> **202 Accepted** (properly pre-registers and dispatches background crawl)
- Full test suite passed: **632 passed in 102.16s**.

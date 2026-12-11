# Milestone 4.4.4.7A — Gate 6: End-to-End Workflow Architecture & Readiness Review

**Audit Date:** 2026-11-10 / 2026-11-11  
**Project:** Agent 2 — Website Intelligence Agent  
**Platform:** Universal Exhibitor Intelligence Platform  
**Target Environment:** Neon PostgreSQL 18.6 (`neondb` on AWS `us-east-2`)  
**Scope:** Read-Only Architectural Inspection & End-to-End Integration Readiness Review

---

## 1. Executive Summary

Milestone 4.4.4.7A conducts an exhaustive, read-only architectural and implementation-readiness review of Agent 2 (Website Intelligence Agent). This review bridges the successful isolated component milestones (Phases 1–4, Gate 3 migration, and Gate 4/5 live verification) to the unified, production-grade end-to-end operational pipeline.

### High-Level Verdict
- **Core Subsystems Maturity:** High. The four foundational pillars of Agent 2—(1) Agent 1 read-only exhibitor retrieval, (2) security-hardened SSRF-protected bounded crawler, (3) deterministic 7-subsystem intelligence extraction pipeline, and (4) transactional monotonic persistence coordinator—are fully implemented, unit-tested (439 passing tests), and proven against live Neon PostgreSQL (Gate 5 passed 100% green across all 8 phases).
- **Integration Status:** **Fragmented at the Orchestration Boundary**. While `IntelPersistenceCoordinator` unifies crawling, extraction, and persistence (Steps 4–11), the pipeline is **not yet connected end-to-end**:
  1. No top-level runner exists to ingest exhibitors from `ExhibitorRetrieverService`, invoke pre-flight canonicalization, and pass them into `IntelPersistenceCoordinator`.
  2. There is no batch/worker daemon to drive multi-exhibitor enrichment from scrape jobs.
  3. There is no unified client or CLI entry point allowing an operator or upstream service to run an end-to-end enrichment and retrieve enriched profiles.
- **Architectural Integrity:** Excellent. Zero LLM calls exist in Agent 2 (100% deterministic, hybrid-ready, zero API token cost). Least-privilege role boundaries (`website_intel_app` vs `website_intel_migration`) are strictly enforced.

---

## 2. Current Architecture

```
                    AGENT 1 (exhibitor_scraper)
                               │ (Read-Only)
                     [ExhibitorReaderRepository]
                               │
                   [ExhibitorRetrieverService]
                               │
               ┌───────────────┴───────────────┐
               │    [INTEGRATION GAP 1]        │
               │ Top-Level Service / CLI Entry │
               └───────────────┬───────────────┘
                               │
            ┌──────────────────┴──────────────────┐
            ▼                                     ▼
[DomainCanonicalizer] & [URLGuardrails]  [EnrichmentJob Coordinator]
  (SafeSession, DNS Resolver, SSRF)      (create_or_attach_enrichment_job)
            │                                     │
            └──────────────────┬──────────────────┘
                               ▼
                   [BoundedWebsiteCrawler]
                (Robots.txt, URLFrontier,
              SafeSession, PageClassifier)
                               │
                     List[PageArtifact]
                               ▼
                  [BusinessProfilePipeline]
                ┌──────────────┼──────────────┐
         Metadata    Technologies   Contacts/Locations   Offerings
            │              │               │                 │
            └──────────────┼───────────────┴─────────────────┘
                           ▼
          [UnifiedBusinessIntelligenceResult]
                           ▼
            [IntelPersistenceCoordinator]
              (Fenced Telemetry Persistence - Tx 2)
              (Monotonic Profile Promotion - Tx 3)
              (Scoped Snapshot Synchronization)
                           ▼
                  [IntelRepositoryWriter]
                           │
             ┌─────────────┴─────────────┐
             ▼                           ▼
  [website_intel Schema]    [Exhibitor Read-Back JOIN]
  (Profiles, Products,      (get_company_profile)
   Industries, Locations,
   Contacts, Tech, Telemetry)
```

### Key Architectural Strengths
1. **Zero LLM Dependency:** 100% deterministic rule-based, regex, heuristic, and signature-driven pipeline. High speed, predictable execution, zero recurring model inference costs.
2. **True Fencing & Monotonic Versioning:** Leases, tokens, worker fencing, and sequence checks prevent stale workers from clobbering recent data.
3. **Defense-in-Depth Security:** Every HTTP request passes through `SafeSession` with custom DNS resolution, loopback/private/link-local IP blocking, redirect hop validation, and 5MB streaming size caps.
4. **Least Privilege Database Access:** Runtime operations use `website_intel_app`, which holds strictly DML permissions on Agent 2 tables and read-only `SELECT` on Agent 1 tables.

---

## 3. Actual Repository Module Map

| Module Path | Primary Class / Functions | Architectural Responsibility | Current Status |
| :--- | :--- | :--- | :--- |
| `app/config.py` | `DatabaseSettings`, `EnrichmentSettings`, `DatabaseRole` | Pydantic v2 configuration, environment loader, dual-role connection factory | **Production Ready** |
| `app/core/contracts.py` | `ExhibitorReadModel`, `BatchRetrievalResult`, `RetrievalFilter` | Typed contracts for Agent 1 exhibitor data | **Production Ready** |
| `app/core/exceptions.py` | `WebsiteIntelError`, `FencingError`, `SecurityError`, etc. | Strict custom exception hierarchy | **Production Ready** |
| `app/core/security/dns_resolver.py` | `SecureDNSResolver` | Custom DNS resolution blocking private/link-local/cloud metadata IPs | **Production Ready** |
| `app/core/security/domain_canonicalizer.py` | `DomainCanonicalizer` | Apex/www normalization, redirect tracing, canonical origin isolation | **Production Ready** |
| `app/core/security/safe_session.py` | `SafeSession`, `SafeHTTPAdapter` | Security-hardened Requests session with per-hop IP verification and streaming size caps | **Production Ready** |
| `app/core/security/url_guardrails.py` | `URLGuardrails` | Static URL syntax and scheme validation | **Production Ready** |
| `app/crawler/crawler.py` | `BoundedWebsiteCrawler` | Breadth-first bounded crawler (depth $\le 2$, pages $\le 10$, duration $\le 45$s) emitting `PageArtifact`s | **Production Ready** |
| `app/crawler/classifier.py` | `DeterministicPageClassifier` | Multi-signal URL/HTML page classification into 13 categories | **Production Ready** |
| `app/crawler/url_frontier.py` | `URLFrontier` | Priority queue, deduplication, trap mitigation, pagination bounding | **Production Ready** |
| `app/crawler/robots.py` | `RobotsTxtManager` | Safe robots.txt fetcher, parser, and policy evaluator | **Production Ready** |
| `app/crawler/html_extractor.py` | `DeterministicHTMLExtractor` | Safe streaming HTML parser extracting title, meta tags, links, text snippets | **Production Ready** |
| `app/intelligence/models.py` | `PageArtifact`, `UnifiedBusinessIntelligenceResult`, `CompanyProfile` | Complete Pydantic contract suite for Phase 4 extraction | **Production Ready** |
| `app/intelligence/pipeline.py` | `BusinessProfilePipeline` | Pure in-memory deterministic extraction pipeline coordinating all 7 extractors | **Production Ready** |
| `app/intelligence/extractors/*` | `MetadataExtractor`, `TechnologyExtractor`, `ContactExtractor`, `LocationExtractor`, `OfferingExtractor`, `LegalNameNormalizer` | Deterministic extractors with isolated failure boundaries | **Production Ready** |
| `app/intelligence/orchestrator.py` | `IntelPersistenceCoordinator` | Coordinates crawler, extraction pipeline, and transactional persistence (Tx 1, Tx 2, Tx 3) | **Core Coordinator Implemented; Top-level Agent Missing** |
| `app/db/connection.py` | `DatabaseManager`, `ConnectionPool` | Dual-pool manager (runtime pool + migration pool) using Psycopg 3 | **Production Ready** |
| `app/db/contracts.py` | `ProfileFinalizationRequest`, `JobFencingToken`, `CrawlTelemetryBatch` | Typed database persistence contracts | **Production Ready** |
| `app/db/repository_reader.py` | `ExhibitorReaderRepository` | Read-only SQL repository querying Agent 1 tables (`exhibitor_scraper`) | **Production Ready** |
| `app/db/repository_writer.py` | `IntelRepositoryWriter` | High-integrity transactional persistence layer for `website_intel` | **Production Ready (Verified Gate 5)** |
| `app/retrieval/exhibitor_retriever.py` | `ExhibitorRetrieverService` | Service coordinating candidate exhibitor retrieval and batch deduplication | **Implemented, Not Wired to Agent** |

---

## 4. End-to-End Workflow Status Matrix

The requested 12-step operational workflow was audited against actual repository source code:

| Step | Workflow Stage | Responsible Class / Function | Tests Validating Step | Current Status | Integration Gap / Notes |
| :---: | :--- | :--- | :--- | :---: | :--- |
| **1** | Retrieve eligible exhibitors from Agent 1 | `ExhibitorRetrieverService.retrieve_single()`, `retrieve_by_scrape_job()` | `tests/test_retriever_service.py`, `tests/test_repository_reader.py` | **IMPLEMENTED BUT NOT INTEGRATED** | Works perfectly as a standalone service, but is not called by `IntelPersistenceCoordinator` or any top-level agent entry point. |
| **2** | Validate & normalize exhibitor website | `DomainCanonicalizer.canonicalize()`, `URLGuardrails.validate_url()` | `tests/test_security_core.py`, `tests/test_crawler.py` | **IMPLEMENTED AND INTEGRATED** | Integrated inside `BoundedWebsiteCrawler.crawl_company()`. However, `IntelPersistenceCoordinator` expects `canonical_origin` pre-computed by caller. |
| **3** | Apply domain security & SSRF protections | `SafeSession`, `SafeHTTPAdapter`, `SecureDNSResolver` | `tests/test_security_core.py` | **IMPLEMENTED AND INTEGRATED** | 100% integrated into crawler network requests. Blocks all private/cloud metadata IPs and enforces 5MB caps. |
| **4** | Crawl eligible website pages | `BoundedWebsiteCrawler.crawl_company()` | `tests/test_crawler.py` | **IMPLEMENTED AND INTEGRATED** | Fully integrated with `IntelPersistenceCoordinator` via `crawler.crawl_company(target_url)`. |
| **5** | Classify crawled pages | `DeterministicPageClassifier.classify()` | `tests/test_crawler.py` | **IMPLEMENTED AND INTEGRATED** | Runs synchronously on each crawled page before emitting `PageArtifact`. |
| **6** | Extract website metadata & identity | `MetadataExtractor`, `LegalNameNormalizer` | `tests/test_milestone4_1.py`, `tests/test_milestone4_4_extraction.py` | **IMPLEMENTED AND INTEGRATED** | Fully integrated in `BusinessProfilePipeline.run_from_artifacts()`. |
| **7** | Detect technologies & evidence | `TechnologyExtractor`, `TECHNOLOGY_REGISTRY` | `tests/test_milestone4_2.py`, `tests/test_milestone4_4_extraction.py` | **IMPLEMENTED AND INTEGRATED** | Fully integrated in `BusinessProfilePipeline.run_from_artifacts()`. |
| **8** | Extract contacts, locations, products, industries | `ContactExtractor`, `LocationExtractor`, `OfferingExtractor`, `pipeline.py` | `tests/test_milestone4_3_contacts.py`, `tests/test_milestone4_3_locations.py` | **IMPLEMENTED AND INTEGRATED** | Fully integrated with failure-isolation boundaries in `BusinessProfilePipeline`. |
| **9** | Construct unified company profile | `BusinessProfilePipeline.run_from_artifacts()` | `tests/test_milestone4_4_pipeline.py` | **IMPLEMENTED AND INTEGRATED** | Produces `UnifiedBusinessIntelligenceResult` consumed by `IntelPersistenceCoordinator`. |
| **10** | Persist profile via persistence coordinator | `IntelPersistenceCoordinator._build_finalization_request()`, `IntelRepositoryWriter` | `tests/test_persistence_integration.py`, Gate 5 live test | **IMPLEMENTED AND INTEGRATED** | Monotonic promotion, JSONB packaging, and child snapshot syncs verified live in Neon. |
| **11** | Update job lifecycle & worker lease state | `IntelRepositoryWriter.claim_job_lease()`, `update_job_status()` | `tests/test_persistence_integration.py`, Gate 5 live test | **IMPLEMENTED AND INTEGRATED** | Lifecycle transitions (`PENDING` $\rightarrow$ `RUNNING` $\rightarrow$ `COMPLETED`/`FAILED`) fully operational. |
| **12** | Retrieve completed intelligence profile | `IntelRepositoryWriter.get_company_profile()`, `get_latest_company_profile()` | `tests/test_live_persistence_contract.py`, Gate 5 live test | **IMPLEMENTED BUT NOT INTEGRATED** | Repository reader queries exist and join Agent 1 `company_name`, but lack an end-to-end client service / CLI query command. |

---

## 5. Data Flow and Contract Review

### 1. Exhibitor Retrieval to Crawler
- **Producer:** `ExhibitorRetrieverService` $\rightarrow$ returns `ExhibitorReadModel` (`id`, `company_name`, `website`, `normalized_website`).
- **Consumer:** `BoundedWebsiteCrawler.crawl_company(target_url, exhibitor_id)`.
- **Contract Compatibility:** **Compatible**. The crawler accepts `target_url` and optional `exhibitor_id`. However, callers currently must manually map `exhibitor.website` or `exhibitor.normalized_website` into `target_url`.

### 2. Crawler to Extraction Pipeline
- **Producer:** `BoundedWebsiteCrawler` $\rightarrow$ returns `CrawlJobSummary` containing `artifacts: List[PageArtifact]`.
- **Consumer:** `BusinessProfilePipeline.run_from_artifacts(artifacts, master_exhibitor_name, target_url)`.
- **Contract Compatibility:** **Perfect**. `PageArtifact` matches the exact schema expected by all 7 extractors (url, content, headers, classification, content_hash, depth).

### 3. Extraction Pipeline to Persistence Coordinator
- **Producer:** `BusinessProfilePipeline` $\rightarrow$ returns `UnifiedBusinessIntelligenceResult`.
- **Consumer:** `IntelPersistenceCoordinator._build_finalization_request()` $\rightarrow$ constructs `ProfileFinalizationRequest`.
- **Contract Compatibility:** **Fully Aligned**.
  - `master_exhibitor_name` is passed immutably to `company_name`.
  - Identity fields are mapped to `declared_name` and `legal_name`.
  - Products, services, and solutions map to `OfferingItem`.
  - Contacts map to `ContactItem`.
  - Physical locations map to `LocationItem`.
  - Technologies map to `TechnologyStackItem`.
  - Extractor failure statuses are mapped to `None` (preserve prior snapshots on duplicate retries) or `[]` (clear snapshot when extractor succeeded with zero items).

### 4. Persistence Coordinator to Canonical Neon Schema
- **Producer:** `ProfileFinalizationRequest`.
- **Consumer:** `IntelRepositoryWriter.finalize_and_promote_profile()`.
- **Contract Compatibility:** **Fully Verified in Gate 5**.
  - `company_profiles`: No non-existent columns. Overview, markets, and industries packaged into `business_overview JSONB`, `target_markets JSONB`, `industries_served JSONB`. `completeness_score` mapped from `metadata_completeness`.
  - `technology_stacks`: Aligned to canonical columns `confidence`, `version`, `detection_method`, `evidence_snippet`, `evidence_history`, `detected_at`.
  - Array parameters in `company_industries` and `company_locations`: Fixed in Milestone 4.4.4.6C using `NOT (vertical_id = ANY(%s))` and `NOT (raw_address = ANY(%s))`.

### 5. Profile Retrieval
- **Producer:** `IntelRepositoryWriter.get_company_profile()` and `get_latest_company_profile()`.
- **Implementation:** Executes `LEFT JOIN exhibitor_scraper.exhibitors e ON cp.exhibitor_id = e.id` to retrieve authoritative `company_name`, unpacks `business_overview JSONB`, and queries child tables for complete reconstructed intelligence.
- **Contract Compatibility:** **Verified**. Clean dictionary format matching downstream consumption needs.

---

## 6. Persistence Integration Assessment

### Transaction Boundaries & Fencing
The persistence layer strictly partitions database mutations across three distinct, fenced transactions:
1. **Tx 1 — Job Coordination & Lease Acquisition:**
   - Atomically creates a new job (`PENDING`) or attaches concurrent requests (`ATTACHED_RUNNING`).
   - Claims worker lease with `lease_expires_at` timestamp. Prevents duplicate concurrent crawls of the same exhibitor.
2. **Tx 2 — Crawl Telemetry Persistence:**
   - Persists all crawled pages into `website_intel.crawled_pages` under worker lease fencing.
   - Prevents unleased workers from polluting crawl telemetry.
3. **Tx 3 — Monotonic Profile Promotion & Snapshot Synchronization:**
   - Atomic transaction that verifies the lease token and worker identity.
   - Increments `version_number` and atomically sets `is_latest = TRUE` on the new profile while clearing `is_latest` on older profiles.
   - Executes scoped synchronization on child tables (`company_products`, `company_industries`, `company_locations`, `company_contacts`).
   - Merges technology evidence without erasing history.
   - Atomically marks the job as `COMPLETED`.

---

## 7. Job Lifecycle and Reliability Assessment

### State Machine Lifecycle
```
[NEW REQUEST]
     │
     ▼
  PENDING  ────────────────────────┐ (Worker claim)
     │                             ▼
     │                          RUNNING
     │                             │
     ├─────────────────────────────┼──────────────────────────────┐
     ▼                             ▼                              ▼
 COMPLETED                      FAILED                     QUEUED_FORCED
 (Normal promotion)      (Unrecoverable error)       (Forced refresh while busy)
```

### Reliability & Resilience Safeguards
1. **Stale-Worker Lease Fencing:** If worker A's lease expires (or network partition occurs) and worker B claims the job, worker A's subsequent write attempt is rejected with `FencingError`. Zero data corruption.
2. **Idempotency on Duplicate Retries:** Repeated execution with identical sequence numbers updates existing records in place via `ON CONFLICT DO UPDATE`.
3. **Failure Isolation:** Partial extraction failures (e.g., location extractor encounters malformed address block) do not fail the pipeline. The pipeline emits `PipelineExecutionStatus.PARTIAL_SUCCESS` and continues.
4. **Controlled Transaction Rollback:** Any database query failure during profile promotion automatically rolls back the entire transaction, leaving zero orphan records.
5. **Recovery from Mid-Crawl Crash:** Jobs abandoned in `RUNNING` state naturally expire when `lease_expires_at` is reached, allowing another worker to reclaim them.

---

## 8. Security Review

Agent 2 enforces an exhaustive, defense-in-depth security posture designed specifically for crawling untrusted web targets:

1. **SSRF Safeguards (`SafeSession`, `SecureDNSResolver`):**
   - Blocks IPv4 private ranges (RFC 1918: `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`).
   - Blocks Loopback (`127.0.0.0/8`, `::1`).
   - Blocks Link-Local & Cloud Metadata (`169.254.169.254`, `fe80::/10`).
   - Blocks Multicast & Carrier-Grade NAT (`224.0.0.0/4`, `100.64.0.0/10`).
   - Validates every individual redirect hop. DNS is re-resolved for every redirect destination.
2. **DNS Rebinding Protection:** IP address pinned and re-verified at connection establishment.
3. **Resource Ceilings & DoS Mitigation:**
   - Streaming response size capped at `5MB` (`max_body_bytes`). Prevents memory exhaustion / compression bombs.
   - Per-request connect timeout: `5.0s`, read timeout: `10.0s`.
   - Global crawl deadline per company: `45.0s`.
   - Max crawl depth: `2` hops. Max pages per domain: `10`.
4. **Header Sanitization:** Sensitive authentication headers (`Set-Cookie`, `Authorization`, `Cookie`, `X-Api-Key`) are stripped before storing `PageArtifact`s.
5. **Database Role Isolation:** Runtime application process runs strictly as `website_intel_app`. It cannot execute DDL, drop tables, or mutate Agent 1 data.

---

## 9. Performance and Cost Review

1. **Inference Cost: \$0.00:** Agent 2 relies 100% on deterministic algorithms, regex heuristics, structural HTML parsing, and rule-based registries. No OpenRouter, OpenAI, or Gemini tokens are consumed during scraping, crawling, or profile extraction.
2. **Network Efficiency:** Bounded breadth-first search restricts crawling to high-value pages (`HOME`, `ABOUT`, `PRODUCTS`, `CONTACT`). Non-HTML resources (images, PDFs, binary downloads) are filtered out at the URL frontier before fetching.
3. **Database Performance:**
   - Connection pooling via Psycopg 3 (`min_pool_size=1`, `max_pool_size=10`).
   - Batch insert statements with PostgreSQL array bindings (`ANY(%s)`).
   - Indexed lookups across `exhibitor_id`, `job_id`, `profile_id`, and `is_latest`.

---

## 10. Gate 5 Audit Clarifications

The user requested clarification on two specific aspects of the Gate 5 execution report:

### Clarification 1: Job Status Transitions (`COMPLETED` vs. `FAILED`)
- **Question:** Did the `COMPLETED` and subsequent `FAILED` job transitions refer to separate test scenarios or the same job?
- **Finding & Evidence:**
  - They referred to the **same synthetic test job** (`33400e7e-d628-4238-9b67-0875c7de6358`).
  - **Reason:** Gate 5 was an integration smoke test designed to exercise all state transition functions against live PostgreSQL without creating dozens of separate database records. In Phase 2, the job successfully transitioned to `COMPLETED` upon profile finalization. Later, in Phase 6 (Controlled Error Handling), the test explicitly validated `writer.update_job_status(job_id, status='FAILED')` to prove that the database permits the failure transition and records `error_summary`.
  - **Production Implication:** In production execution, `COMPLETED` and `FAILED` are mutually exclusive terminal states. A job will never transition to `FAILED` after being marked `COMPLETED`.

### Clarification 2: Use of Migration Role for Master-Record Cleanup
- **Question:** Why was the migration role used for master-record cleanup, and does normal application execution remain restricted to `website_intel_app`?
- **Finding & Evidence:**
  - **Reason:** As proven in Gate 4 and enforced by Migration 002, the runtime role `website_intel_app` was intentionally denied `DELETE` privileges on master tables (`enrichment_jobs`, `company_profiles`, `technology_stacks`, `crawled_pages`, `enrichment_errors`, `enrichment_subscribers`). This least-privilege boundary prevents an application worker from ever purging audit logs, historical profiles, or job records.
  - Therefore, during Gate 5 post-test cleanup, child snapshot records were deleted using `website_intel_app`, but purging the synthetic test master records strictly required `DatabaseRole.MIGRATION` (`website_intel_migration`).
  - **Production Implication:** During normal production application execution, `website_intel_migration` is **never** used. 100% of runtime operations (reading Agent 1, creating jobs, claiming leases, inserting profiles, syncing snapshots) run exclusively under `website_intel_app`.

---

## 11. Identified Gaps and Risks

Before Agent 2 can run as an autonomous, end-to-end service, the following gaps must be addressed:

### Gap 1 (High Priority): Missing Top-Level Application Orchestrator / Entry Point
- **Description:** Currently, there is no high-level service (e.g., `WebsiteIntelligenceAgent` or `EnrichmentOrchestrator`) that connects `ExhibitorRetrieverService` with `DomainCanonicalizer` and `IntelPersistenceCoordinator`.
- **Impact:** An operator cannot trigger enrichment by exhibitor UUID, scrape job ID, or batch request without writing custom orchestration code.

### Gap 2 (High Priority): Missing Canonical Origin Pre-computation in Coordinator
- **Description:** `IntelPersistenceCoordinator.coordinate_and_execute()` currently accepts `canonical_origin` as an external input parameter rather than resolving it dynamically via `DomainCanonicalizer`. If a caller passes a raw URL, the canonical origin might be missing or unnormalized.
- **Impact:** Canonical origin calculation should happen automatically inside the top-level agent pipeline before job creation.

### Gap 3 (Medium Priority): Missing End-to-End CLI / Runner Script
- **Description:** The repository has no CLI entry point (e.g., `python -m app.cli` or `main.py`) for running single-exhibitor enrichment, batch job processing, or profile inspection.
- **Impact:** Testing and production operation require programmatic Python scripts rather than standard CLI invocations.

### Gap 4 (Low Priority): Telemetry Archiving Strategy
- **Description:** `crawled_pages` stores full text snippets for each crawl. Over hundreds of thousands of exhibitors, this table will grow rapidly. The migration schema includes `crawled_pages_historical_archive`, but automated background archiving is not yet scheduled.

---

## 12. Prioritized Implementation Roadmap

To transition Agent 2 into a complete, operational end-to-end application, we propose the following phased implementation:

### Phase 1: Top-Level Agent Orchestrator (`WebsiteIntelligenceAgent`)
- **Objective:** Create `app/agent.py` encapsulating the complete pipeline:
  1. Retrieve exhibitor from Agent 1 by UUID or batch filter.
  2. Perform pre-flight domain validation and canonicalization.
  3. Execute `IntelPersistenceCoordinator.coordinate_and_execute()`.
  4. Return enriched `CompanyProfile` or error report.
- **Modules Involved:** `app/agent.py`, `app/retrieval/exhibitor_retriever.py`, `app/intelligence/orchestrator.py`.
- **Database Access:** Standard runtime role (`website_intel_app`). Zero DDL or migration required.

### Phase 2: Batch & Scrape-Job Worker Service
- **Objective:** Support bulk processing of all exhibitors belonging to an Agent 1 `scrape_job_id` with rate-limiting, error isolation, and concurrency controls.
- **Modules Involved:** `app/worker.py` or `app/batch_processor.py`.
- **Database Access:** Runtime role only.

### Phase 3: Application CLI and Inspection Tooling
- **Objective:** Provide a command-line interface (`main.py` / `python -m app.cli`) supporting:
  - `enrich --exhibitor-id <UUID>`
  - `enrich --scrape-job-id <UUID>`
  - `profile get <UUID>`
  - `health` (checks DB, Agent 1 schema, and network)
- **Modules Involved:** `app/cli.py`, `main.py`.

---

## 13. Recommended Next Milestone

### **Milestone 4.4.4.7B — End-to-End Agent Orchestrator Implementation (`WebsiteIntelligenceAgent`)**

Implement the unified `WebsiteIntelligenceAgent` class in `app/agent.py` and write comprehensive unit/mock integration tests validating the seamless flow from Agent 1 retrieval through crawl, extraction, persistence, and profile read-back.

---

## 14. Explicit Acceptance Criteria for Milestone 4.4.4.7B

1. **Unified Class:** Implement `WebsiteIntelligenceAgent` with:
   - `enrich_exhibitor(exhibitor_id: str) -> Dict[str, Any]`
   - `enrich_batch(exhibitor_ids: List[str]) -> BatchEnrichmentSummary`
   - `enrich_scrape_job(scrape_job_id: str) -> BatchEnrichmentSummary`
   - `get_profile(exhibitor_id: str) -> Optional[Dict[str, Any]]`
2. **Automated Pipeline Binding:** `enrich_exhibitor()` must automatically:
   - Fetch exhibitor via `ExhibitorRetrieverService`.
   - Validate and canonicalize domain via `DomainCanonicalizer`.
   - Delegate execution to `IntelPersistenceCoordinator`.
   - Retrieve and return the final persisted profile via `get_latest_company_profile()`.
3. **Graceful Handling of Edge Cases:**
   - Exhibitor with no website $\rightarrow$ records `skipped_no_website` without creating database jobs.
   - Exhibitor not found in Agent 1 $\rightarrow$ raises `ExhibitorNotFoundError`.
   - Website domain invalid or SSRF-blocked $\rightarrow$ records controlled error and transitions job to `FAILED`.
4. **Zero Regressions:** All 439 existing unit tests must continue to pass.
5. **No Database Migrations:** No changes to Neon PostgreSQL DDL, schema, or permissions.

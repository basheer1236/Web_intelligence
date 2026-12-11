# Milestone 4.4.5.1 — Resilient Website Access & TLS Recovery Report

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**System:** Universal Exhibitor Intelligence Platform — Agent 2  
**Database:** Neon Cloud PostgreSQL (`neondb`), User: `website_intel_app`  
**Milestone:** 4.4.5.1 — Resilient Website Access & TLS Recovery  
**Execution Timestamp:** 2026-11-16T13:24:00+05:30  
**Scope:** Configurable robots.txt policy, secure apex/`www` TLS hostname mismatch recovery, crawler outcome classification, and security invariant verification.

---

## 1. Executive Summary

Milestone 4.4.5.1 remediated two significant access failure modes encountered when crawling real-world B2B trade show exhibitors:
1. **Robots.txt Refusal Failures:** Public exhibitor websites (e.g. `https://www.asinternational.co`) whose web servers return HTTP 406 Not Acceptable, 404, or non-401/403 4xx statuses on `/robots.txt` were previously treated as hard access blocks, causing the crawl to complete with 0 pages.
2. **TLS Certificate Hostname Mismatch:** Legitimate exhibitor domains where the certificate covers the apex domain (e.g. `abcintl.co.in`) but lacks the `www.` Subject Alternative Name (or vice-versa) were previously rejected during canonicalization.

**Core Achievement:** Both issues have been remediated with **zero reduction in security posture**:
- **Zero Insecure TLS:** `verify=False` is strictly prohibited and never dispatched.
- **Strict Hostname Verification:** Certificates are validated with `CERT_REQUIRED` against certifi trust roots and SNI for the exact target hostname.
- **Scoped Apex/WWW Equivalence:** Hostname recovery is attempted **only** for strictly interchangeable apex <-> `www` pairs; arbitrary subdomains and third-party redirects remain strictly rejected.
- **Accurate Outcome Classification:** Jobs completing with zero pages are no longer represented as successful profiles.

---

## 2. Mandatory Pre-Implementation Audit Findings

Before modifying any code, a complete architecture audit was executed:

| Architectural Component | Existing Implementation | Identified Gaps | Milestone 4.4.5.1 Remediation |
| :--- | :--- | :--- | :--- |
| **Robots.txt Retrieval** | `RobotsTxtManager` in `app/crawler/robots.py` | Treated HTTP 406 and other non-404 4xx as fail-closed; lacked centralized policy configuration; lacked cross-crawl cache. | Introduced `RobotsPolicy`, RFC 9309-compliant 4xx handling (HTTP 406 treated as unavailable/permissive), and bounded `RobotsDecisionCache`. |
| **TLS & Hostname Validation** | `DomainCanonicalizer` in `app/core/security/domain_canonicalizer.py` | Aborted on any TLS exception; dropped legitimate exhibitors with apex/`www` SAN mismatches. | Implemented `classify_tls_error()` and secure apex/`www` alternative recovery with full TLS verification preserved. |
| **Crawler Telemetry & Outcomes** | `BoundedWebsiteCrawler` & `IntelPersistenceCoordinator` | Promoted empty profiles to `website_intel.company_profiles` when 0 pages were crawled. | Defined `EnrichmentOutcome` enum; halted pipeline on 0 pages without profile promotion; updated job outcome to `NO_PAGES_CRAWLED` or `BLOCKED_BY_ROBOTS`. |
| **SafeDNSAdapter & Pinning** | `SafeDNSAdapter` in `safe_adapter.py` | Strict IP pinning, private/reserved IP rejection, socket peer verification. | **100% Preserved**. All alternative hostname requests route through `SafeSession` and `SafeDNSAdapter`. |
| **Lease Fencing & Persistence** | `IntelRepositoryWriter` & `orchestrator.py` | Fencing tokens, sequence validation, monotonic profile promotion. | **100% Preserved**. Zero changes to database lease fencing or Agent 1 schema contracts. |

---

## 3. Files Inspected and Modified

| File Path | Component | Type of Change | Key Modifications |
| :--- | :--- | :--- | :--- |
| `app/crawler/config.py` | Crawler Configuration | **Modified** | Introduced `RobotsPolicy` model with granular flags (`allow_on_4xx`, `deny_on_401`, `deny_on_403`, `deny_on_5xx`, `deny_on_timeout`, cache limits) and integrated into `CrawlLimits`. |
| `app/crawler/robots.py` | Robots.txt Policy Manager | **Modified** | Implemented `RobotsDecisionCache`, RFC 9309-compliant 4xx evaluation, rate-limiter integration, and granular status/reason recording. |
| `app/core/security/domain_canonicalizer.py` | Domain Canonicalization | **Modified** | Implemented `TLSFailureReason`, `classify_tls_error()`, `is_apex_domain()`, and secure apex/`www` alternative recovery with `verify=True`. |
| `app/core/contracts.py` | Core Data Contracts | **Modified** | Defined `EnrichmentOutcome` enum (`SUCCESS`, `PARTIAL_SUCCESS`, `NO_PAGES_CRAWLED`, `BLOCKED_BY_ROBOTS`, `ROBOTS_UNAVAILABLE_4XX`, `TLS_VERIFICATION_FAILED`, `NETWORK_UNREACHABLE`, `EXTRACTION_FAILED`). |
| `app/crawler/models.py` | Crawler Models | **Modified** | Added `outcome: Optional[str]` to `CrawlJobSummary`. |
| `app/crawler/crawler.py` | Bounded Website Crawler | **Modified** | Attached `RobotsDecisionCache` to crawler instance and classified preliminary crawl outcome. |
| `app/intelligence/orchestrator.py` | Persistence Orchestrator | **Modified** | Prevented empty profile promotion when `persisted_page_count == 0`; classified job outcomes into `EnrichmentOutcome` categories. |
| `app/agent.py` | Application Orchestrator | **Modified** | Added `outcome` to `ExhibitorEnrichmentResult`; mapped canonicalization and crawl outcomes; guarded against missing profile lookups on 0-page runs. |
| `tests/test_milestone4_4_5_1_resilience.py` | Test Suite | **Created** | Comprehensive 25-test suite covering Robots policy, TLS recovery, outcome classification, and security invariants. |
| `tests/test_milestone4_4_4_9d_pilot.py` | Regression Tests | **Modified** | Isolated mock in `test_unrelated_domain_redirect_rejection` to prevent external network calls. |

---

## 4. Robots.txt Policy Decision Matrix

| Response from `/robots.txt` | Policy Setting Checked | Resulting Manager Status | Crawl Authorization | Decision Rationale & Telemetry |
| :--- | :--- | :--- | :--- | :--- |
| **HTTP 200 OK** | `respect_robots_txt=True` | `PARSED` | Determined by `RobotFileParser.can_fetch()` | Parsed rules evaluated deterministically. Allowed paths proceed; disallowed paths abort with `BLOCKED_BY_ROBOTS`. |
| **HTTP 404 / 410** | `allow_on_4xx=True` | `NOT_FOUND` | **Allowed** | RFC 9309: Resource does not exist; access is unrestricted. |
| **HTTP 406 Not Acceptable** | `allow_on_4xx=True` | `UNAVAILABLE_PERMISSIVE_4XX` | **Allowed** | RFC 9309: Unnegotiable resource treated as unavailable. Rescues SME exhibitors like `asinternational.co`. |
| **HTTP 401 Unauthorized** | `deny_on_401=True` | `FORBIDDEN` | **Denied** | Conservative policy: Server explicitly requires credentials. |
| **HTTP 403 Forbidden** | `deny_on_403=True` | `FORBIDDEN` | **Denied** | Conservative policy: Server explicitly forbids bot access. |
| **HTTP 500 / 502 / 503** | `deny_on_5xx=True` | `HTTP_5xx` | **Denied** | RFC 9309: Server error treats robots as temporarily unreachable; fail closed. |
| **DNS Resolution Failure** | `deny_on_timeout=True` | `FETCH_FAILED` | **Denied** | Unresolvable domain fails closed. |
| **TCP / HTTP Timeout** | `deny_on_timeout=True` | `TIMEOUT` | **Denied** | Request deadline exceeded fails closed. |
| **Malformed Rules / HTML** | RFC 9309 parser | `PARSED` or `MALFORMED` | **Allowed** | RFC 9309 Section 2.2.1: Unparseable lines ignored; permissive fallback. |
| **Robots Disabled** | `respect_robots_txt=False` | `DISABLED` | **Allowed** | Global bypass permitted only if explicitly configured. |

---

## 5. TLS Recovery Decision Flow

```mermaid
flowchart TD
    A["Incoming Exhibitor Website URL<br>(e.g. https://www.abcintl.co.in)"] --> B["URL Pre-flight Validation<br>(validate_url)"]
    B --> C["Dispatch Primary Request via SafeSession<br>(verify=True, SNI=www.abcintl.co.in)"]
    
    C -->|Handshake Succeeds| D["Extract Canonical Origin & Follow Redirects"]
    D --> E["Validate Origin Boundary<br>(_validate_origin_transition)"]
    E -->|Valid Boundary| F["Return Valid CanonicalDomainResult<br>(outcome=NONE)"]
    
    C -->|Handshake Fails| G["Classify TLS Failure Reason<br>(classify_tls_error)"]
    
    G -->|Expired Certificate| H["Classify as EXPIRED_CERTIFICATE<br>Outcome: RECOVERY_INELIGIBLE (Fail Closed)"]
    G -->|Untrusted / Self-signed CA| I["Classify as UNTRUSTED_CA<br>Outcome: RECOVERY_INELIGIBLE (Fail Closed)"]
    G -->|Chain Failure / Handshake| J["Classify as CHAIN_FAILURE / HANDSHAKE_ERROR<br>Outcome: RECOVERY_INELIGIBLE (Fail Closed)"]
    
    G -->|Certificate Hostname Mismatch| K{"Is Hostname Eligible Apex/WWW?<br>(_get_apex_www_alternative)"}
    
    K -->|No: Arbitrary Subdomain e.g. portal.domain.com| L["Reject Alternative<br>Outcome: RECOVERY_INELIGIBLE (Fail Closed)"]
    K -->|Yes: www.abcintl.co.in -> abcintl.co.in| M["Derive Alternative URL<br>https://abcintl.co.in"]
    
    M --> N["Dispatch Alternative Request via SafeSession<br>(verify=True, SNI=abcintl.co.in)"]
    N -->|Alternative Fails| O["Record RECOVERY_FAILED<br>Fail Closed with Detailed Diagnostic"]
    N -->|Alternative Succeeds| P["Verify Terminal Host within Permitted Boundary"]
    P --> Q["Return Valid CanonicalDomainResult<br>recovery_outcome=RECOVERED_APEX_WWW<br>original_hostname=www.abcintl.co.in<br>attempted_alternative=abcintl.co.in"]
```

---

## 6. Security Invariants Preserved

Every security invariant specified in Milestone 4.4.5.1 Section 4 was strictly preserved:

1. **`verify=False` is NEVER used:** Verified via static analysis and automated unit test `test_verify_false_is_never_passed`. Every outbound request is dispatched with `verify=True` using the system/certifi CA bundle.
2. **No Insecure SSL Context:** `ssl.CERT_REQUIRED` is enforced on all connections.
3. **Strict Hostname Verification:** Full SNI and certificate subject verification are preserved on every attempt.
4. **No Downgrades to HTTP:** Any attempt to redirect or downgrade from HTTPS to HTTP is blocked by `BlockedRedirectError`.
5. **No Weakening of DNS Pinning or SSRF Protection:** Every alternative hostname is resolved through `SafeDNSAdapter` and verified against private, loopback, carrier-grade NAT, and cloud metadata ranges (`169.254.169.254`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `::1`).
6. **No Arbitrary Subdomain Expansion:** Recovery is restricted strictly to registered apex domains and their `www.` counterpart. Arbitrary subdomains (`admin.*`, `portal.*`, `shop.*`) are permanently excluded from recovery.

---

## 7. Automated Test Evidence

### 7.1. Focused Milestone 4.4.5.1 Tests (`test_milestone4_4_5_1_resilience.py`)
- **Total Tests:** 25
- **Passed:** 25 (100%)
- **Failed:** 0
- **Execution Duration:** 0.32s

```text
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_http_200_allow_rule PASSED [  4%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_http_200_disallow_rule PASSED [  8%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_http_404_permissive PASSED [ 12%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_http_406_permissive_under_rfc9309 PASSED [ 16%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_http_401_conservative_denial PASSED [ 20%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_http_403_conservative_denial PASSED [ 24%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_http_5xx_server_error_fail_closed[500] PASSED [ 28%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_http_5xx_server_error_fail_closed[503] PASSED [ 32%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_dns_failure_fail_closed PASSED [ 36%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_timeout_fail_closed PASSED [ 40%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_malformed_syntax_rfc_fallback PASSED [ 44%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_bounded_cache_reuse_and_expiration PASSED [ 48%]
tests/test_milestone4_4_5_1_resilience.py::TestRobotsPolicyManager::test_robots_rate_limiter_integration PASSED [ 52%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_apex_to_www_hostname_mismatch_recovery PASSED [ 56%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_www_to_apex_hostname_mismatch_recovery PASSED [ 60%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_expired_certificate_rejection_no_recovery PASSED [ 64%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_self_signed_certificate_rejection PASSED [ 68%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_untrusted_ca_rejection PASSED [ 72%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_arbitrary_subdomain_rejection_from_recovery PASSED [ 76%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_unrelated_redirect_rejection PASSED [ 80%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_https_to_http_downgrade_rejected PASSED [ 84%]
tests/test_milestone4_4_5_1_resilience.py::TestSecureTLSHostnameRecovery::test_verify_false_is_never_passed PASSED [ 88%]
tests/test_milestone4_4_5_1_resilience.py::TestCrawlerOutcomeClassification::test_zero_pages_crawled_outcome_classification PASSED [ 92%]
tests/test_milestone4_4_5_1_resilience.py::TestCrawlerOutcomeClassification::test_robots_blocked_outcome_classification PASSED [ 96%]
tests/test_milestone4_4_5_1_resilience.py::TestCrawlerOutcomeClassification::test_successful_crawl_with_pages_promotes_profile PASSED [100%]
============================== 25 passed in 0.32s ==============================
```

### 7.2. Full Project Regression Test Suite
- **Total Tests Collected:** 657
- **Passed:** 657 (100%)
- **Failed:** 0
- **Skipped / Deselected:** 0
- **Duration:** 116.01s (~1.9 minutes)

```text
================= 657 passed, 1 warning in 116.01s (0:01:56) ==================
```

---

## 8. Database and Agent 1 Immutability Verification

- **Agent 1 (`exhibitor_scraper`):** 0 writes, 0 schema changes, 0 modified rows. Agent 1 tables remain strictly read-only.
- **Pilot 1 & Pilot 2 Database Records:** Untouched. No historical rows modified or deleted.
- **Production Migrations:** Zero DDL or migrations executed. The existing Neon PostgreSQL schema definition was verified as fully capable of representing all job outcomes without schema mutation.
- **Live Enrichment:** **No live enrichment was executed.** All testing was performed using mocked network adapters and isolated database transactions.

---

## 9. Known Limitations and Unresolved Risks

1. **Third-Party Subdomains Outside Apex/WWW:** If an exhibitor hosts their corporate website on a dedicated subdomain like `in.example.com` while their certificate is issued strictly for `example.com`, recovery is deliberately prohibited to prevent boundary expansion attacks.
2. **Expired Certificates on Both Apex & WWW:** If an SME exhibitor lets their TLS certificate expire across both hostnames, the website will fail closed with `TLSFailureReason.EXPIRED_CERTIFICATE` and outcome `TLS_VERIFICATION_FAILED`. In accordance with enterprise security invariants, expired certificates are never accepted.
3. **Sites Blocking Both Head and Get on Robots.txt:** If a web server responds with HTTP 403 or 401 across all robots requests, the crawler respectfully aborts crawling per conservative politeness policies.

---

## 10. Confirmation of Invariants & Completion Gate

> [!IMPORTANT]
> **Completion Gate Statement:**  
> Implementation of Milestone 4.4.5.1 is complete. All 25 newly authored security/regression tests and the full project regression test suite have been executed and passed.  
> **No live enrichment was executed during this milestone.** The system is now awaiting explicit operator approval before initiating any controlled live validation.

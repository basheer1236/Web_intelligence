# AGENT 2 — PHASE 1: READ-ONLY DATA QUALITY VALIDATION AUDIT

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Audit Mode:** STRICT READ-ONLY (zero code edits, zero DB writes, zero migrations, zero bulk crawls)  
**Audit Date:** 2026-12-10

---

## 1. Executive Summary

A comprehensive, read-only data quality validation audit was conducted against Agent 2's live PostgreSQL `website_intel` database (`1,174` total profiles; `1,102` latest production profiles), `exhibitor_scraper` source links, `app/intelligence/quality/assessor.py`, crawler error diagnostics, and FastAPI read endpoints.

- **Overall Acceptance Status:** **PARTIAL**
- **Strong Foundations (`PASS`):**
  - Referential integrity with Agent 1 is intact (`0` orphan profiles; `0` duplicate `is_latest=TRUE` rows across real exhibitors).
  - Source evidence provenance for structured contacts (`8,051 / 8,051` = `100%`) and products (`1,307 / 1,307` = `100%`, `0` duplicates) is complete on latest profiles.
  - Read API (`GET /api/exhibitors/{id}/profile`) returns top-level `team_verification_*`, `data_quality`, `technical_issues`, and `manual_review_reasons`.
- **Key Data Quality & Diagnostic Gaps (`FAIL` / `PARTIAL`):**
  1. **P1 (`FAIL`):** All `16` persisted `people` records across `8` production profiles are pre-Phase 14.2 false positives / blog & review authors (`Anonym`, `admin`, `antesco-admin`, `indiaprinters.in`, `True Colors`, `Birchall Marketing`, `mehta`, `Paul`, `Pallav Khurana`), and `0 / 1,102` existing latest profiles have `team_verification_status` persisted.
  2. **P1 (`PARTIAL`):** `summary_250` (`63.1%`), `company_industries` (`12.1%`), `company_products` (`17.2%`), and `company_locations` (`16.9%`) leave substantial coverage gaps in historical production rows.
  3. **P2 (`PARTIAL`):** `DataQualityAssessor.assess()` emits `LEADERSHIP_NOT_FOUND` when `team_verification_status="MANUAL_CHECK_REQUIRED"` even if legacy `people` exist (`38a36e88-50e0-4523-a774-60ddfb113b40` has `7` people yet `manual_review_reasons` includes `LEADERSHIP_NOT_FOUND`).
  4. **P2 (`PARTIAL`):** `domain_canonicalizer.py` labeled a 3.0s read timeout (`f936cfe5-43e6-4fe8-944a-7b2621c5fdce`) as `TLS_VERIFICATION_FAILED` in `enrichment_errors`.
  5. **P2 (`PARTIAL`):** `565 / 1,102` (`51.3%`) latest profiles have `declared_name` missing/empty, and `9` `canonical_origin` groups (`29` profiles) share domains across distinct Agent 1 `exhibitor_id`s.

---

## 2. Database Inventory (`website_intel`)

| Table | Purpose | Row Count | Notes |
|---|---|---:|---|
| `company_profiles` | Versioned company profiles (`is_latest` + JSONB) | 1,174 | `1,102` latest, `72` historical |
| `company_contacts` | Normalized emails, phones, social links | 8,389 | `8,051` on latest profiles |
| `company_industries` | Classified industry verticals | 232 | `133` latest profiles covered |
| `company_locations` | Physical addresses | 247 | `186` latest profiles covered |
| `company_products` | Extracted products & services | 1,352 | `1,307` on latest profiles |
| `technology_stacks` | Detected technologies & categories | 1,809 | `801` latest profiles covered |
| `crawled_pages` | Page-level crawl telemetry | 12,236 | `uq_crawled_pages_job_url` |
| `enrichment_jobs` | Job state, leases, fencing | 1,532 | `1,223 COMPLETED`, `309 FAILED` |
| `enrichment_errors` | Stage/code error logs | 309 | 1 per failed job |
| `enrichment_subscribers` | Batch/caller operation tracking | 2,294 | — |
| `schema_migrations` | Applied migration versions | 4 | — |
| `crawled_pages_historical_archive` | Archive table | 0 | Empty |
| `technology_stacks_historical_archive` | Archive table | 0 | Empty |

- **Integrity Checks (`company_profiles`):**
  - `unique_exhibitors`: `1,103` (`1,102` real exhibitors with `is_latest=TRUE` + `1` synthetic test exhibitor `00000000-0000-4000-a000-000000000001` with `2` historical `is_latest=FALSE` rows).
  - `dup_latest_exhibitors`: `0`
  - `missing_website` (`final_website_url` null/empty): `0`
  - `missing_bo` / `malformed_bo`: `0`
  - `missing_declared_name`: `565 / 1,102` (`51.3%`)

---

## 3. Company Identity Validation

- **Orphan Profiles:** `0` (`exhibitor_id` matches `exhibitor_scraper.exhibitors.id` for 100% of `company_profiles`).
- **Shared `canonical_origin` Groups:** `9` origins shared across `29` distinct `exhibitor_id`s (e.g., `https://dilinmacca.com.vn` -> `20827aad-fd4f-40da-ae51-35d4e36546c5`, `3a0ba55e-c251-4b4c-9598-92c386c312fe`; `https://haswanihandicrafts.com` -> 3 IDs; `https://labtopinstruments.com` -> 2 IDs).
- **Name Mismatch (`declared_name` vs Agent 1 `company_name`):** `367 / 537` non-null `declared_name` rows (`68.3%`) differ from Agent 1 `company_name` (often HTML `<title>` taglines vs legal name).
- **Acceptance Status:** **PARTIAL** (UUID isolation is `PASS`, but `declared_name` quality and shared-domain disambiguation need review).

---

## 4. Business Intelligence Validation (Denominator = `1,102` Latest Profiles)

| Field / Table | Populated Profiles | Coverage % | Evidence Completeness | Quality Notes |
|---|---:|---:|---|---|
| `summary_250` (`business_overview`) | 695 | 63.1% | N/A (JSONB text) | `69` profiles have `< 40` char summaries |
| `company_industries` | 133 | 12.1% | — | `87.9%` missing industry |
| `company_products` | 189 | 17.2% | `1,307 / 1,307` (`100%`) | `0` duplicate product names per profile |
| `technology_stacks` | 801 | 72.7% | — | Strongest non-contact signal |
| `company_locations` | 186 | 16.9% | — | `83.1%` missing structured address |
| `company_contacts` (`EMAIL`) | 718 | 65.2% | `8,051 / 8,051` (`100%` all contacts) | Evidence present on 100% of contacts |
| `company_contacts` (`PHONE`) | 785 | 71.2% | `8,051 / 8,051` (`100%` all contacts) | Evidence present on 100% of contacts |

- **Acceptance Status:** **PARTIAL** (evidence provenance is `PASS`, but industry/product/location coverage on historical rows is low).

---

## 5. Contact and Leadership Validation

- **Persisted `people` in Production (`is_latest=TRUE`):** `8 / 1,102` profiles (`0.73%`), `16` total people (`0` missing `source_url`, `0` missing `evidence_history`, `0` `carried_forward`).
- **Real-World Accuracy of Existing Persisted `people`:** **0 / 16 (`0.0%`)** are verified company executives/founders — all `16` were extracted prior to Phase 14.2/14.4 (`Anonym`, `admin`, `antesco-admin`, `indiaprinters.in`, `True Colors`, `mehta`, `Birchall Marketing`, `Paul`, `Pallav Khurana`, and 6 product reviewers).
- **Persisted `team_verification_status`:** `0 / 1,102` profiles have `team_verification_status` persisted in PostgreSQL (`service.py` defaults to `MANUAL_CHECK_REQUIRED` on read).
- **Acceptance Status:** **FAIL** (for existing pre-14.2 production rows; Phase 14.4 code is implemented & tested, but production rows have not been re-enriched).

---

## 6. Data Quality Assessor Audit (`app/intelligence/quality/assessor.py`)

- **Completeness vs Verification Confidence:** Calculated independently (`completeness_score = (verified + 0.5 * partial) / 10`; `verification_confidence = verified / 10`).
- **Observed Defects:**
  1. When `people` is non-empty (`7` legacy records) and `team_verification_status == "MANUAL_CHECK_REQUIRED"`, `assessor.py:163` falls through to `LEADERSHIP_NOT_FOUND` instead of `LEADERSHIP_UNVERIFIED` / `AMBIGUOUS_PERSON_ROLE`.
  2. `STALE` and `NOT_APPLICABLE` are defined in `FIELD_STATES` (`assessor.py:11-21`), but `assess()` never emits `STALE` or `NOT_APPLICABLE`.
- **Acceptance Status:** **PARTIAL**.

---

## 7. Technical Diagnostics Audit

- Standardized codes (`SSL_ERROR`, `DNS_ERROR`, `TIMEOUT`, `ROBOTS_BLOCKED`, `HTTP_401/403/404/429/5XX`, `CAPTCHA_DETECTED`, `ANTI_BOT_DETECTED`, `LOGIN_REQUIRED`, `INVALID_URL`, `RENDERING_FAILURE`, `UNKNOWN_FAILURE`) are implemented in `app/core/error_classifier.py` and `app/crawler/crawler.py`.
- **Observed Production Defect in Historical `enrichment_errors`:** `f936cfe5-43e6-4fe8-944a-7b2621c5fdce` recorded `Read timed out. (read timeout=3.0)` with `error_code = 'TLS_VERIFICATION_FAILED'` (`error_stage = 'CANONICALIZATION'`), misclassifying a canonicalization read timeout as a TLS error.
- **Acceptance Status:** **PARTIAL**.

---

## 8. API Consistency Audit

- `GET /api/exhibitors/4c552069-8ee3-44d9-a166-b9da25ec43ab/profile` -> `200`, matching DB counts (`69` contacts, `4` products, `0` people, `completeness_score=0.85`, `verification_confidence=0.8`).
- `GET /api/exhibitors/38a36e88-50e0-4523-a774-60ddfb113b40/profile` -> `200`, returning `7` legacy people, `7` contacts, `3` products, and dynamically computed `data_quality` (`PARTIAL`, `0.7`).
- `GET /api/exports?format=json&limit=2` -> `200` (`4,845,615` bytes — `limit` parameter is not capping streaming export size; exports full filtered dataset).
- **Acceptance Status:** **PARTIAL**.

---

## 9. Representative Record Findings (UUIDs Only)

| Category | Exhibitor UUID | Persisted State (DB) | API / Evidence Consistency | Real-World Assessment |
|---|---|---|---|---|
| Complete | `4c552069-8ee3-44d9-a166-b9da25ec43ab` | 4 prods, 1 ind, 69 contacts, 1 loc, 4 techs | Consistent (`200`, `PARTIAL` due to 0 people) | Rich business/contact data; no public team extracted |
| Rich Partial | `8c20ecb8-c3ad-41c7-8a04-30b9cb9f6b61` | 8 prods, 1 ind, 22 contacts, 1 loc, 3 techs | Consistent | Strong product/contact evidence |
| Legacy People | `38a36e88-50e0-4523-a774-60ddfb113b40` | 7 people, 7 contacts, 3 prods | Consistent (`source_url` & `evidence` present) | All 7 are pre-14.2 product review authors (`Anonym`, etc.) |
| Failed (Timeout) | `f936cfe5-43e6-4fe8-944a-7b2621c5fdce` | Job `FAILED`, `TLS_VERIFICATION_FAILED` | Read timeout mislabeled as TLS error | Site timed out at `3.0s` canonicalization |
| Failed (Reset) | `d9e8067e-06a8-4577-90dd-438696945628` | Job `FAILED`, `NETWORK_UNREACHABLE` | Consistent (`ConnectionResetError 10054`) | Remote host closed connection |
| Failed (Redirect) | `ccfd1abf-e9cb-4d8c-805a-03ffdfda41a7` | Job `FAILED`, `INVALID_OR_BLOCKED_DOMAIN` | Consistent (cross-domain redirect rejected) | SSRF/origin guardrail worked as designed |
| Missing Website | `c947d2b8-9dec-4138-aff2-efb6c9b0ad53` | Agent 1 `website=NULL` | Correctly skipped (`0` profiles) | Eligible for Phase 7.2 internal discovery |
| Synthetic Orphan | `00000000-0000-4000-a000-000000000001` | 2 historical rows, `0` `is_latest=TRUE` | Synthetic test artifact only | Leftover from prior test fixture |

---

## 10. Critical Issues (P0 / P1 / P2 / P3)

- **P0:** None in code (people carry-forward is fixed in Stage 1), **but** `100% (16/16)` of `people` currently stored in production `website_intel.company_profiles` are stale pre-14.2 false positives.
- **P1:** `0 / 1,102` production profiles have persisted `team_verification_status`; industry (`12.1%`), products (`17.2%`), and locations (`16.9%`) have low historical coverage.
- **P2:** `assessor.py` emits `LEADERSHIP_NOT_FOUND` when unverified legacy `people` exist; `domain_canonicalizer.py` mislabels canonicalization read timeouts as `TLS_VERIFICATION_FAILED`; `GET /api/exports` ignores `limit=2`; `565` profiles lack `declared_name`; `9` domains are shared across `29` `exhibitor_id`s.
- **P3:** `STALE` and `NOT_APPLICABLE` field states are unused in `DataQualityAssessor.assess()`; synthetic exhibitor `00000000-0000-4000-a000-000000000001` has 2 leftover `is_latest=FALSE` rows.

---

## 11. Data Quality Metrics Summary

- Denominator for all coverage metrics: **`1,102` latest production profiles** (`SELECT COUNT(*) FROM website_intel.company_profiles WHERE is_latest = TRUE`).
- Summary (`63.1%`), Industry (`12.1%`), Products (`17.2%`), Locations (`16.9%`), Tech (`72.7%`), Email (`65.2%`), Phone (`71.2%`), Contacts with evidence (`100.0%` of `8,051`), Products with evidence (`100.0%` of `1,307`), Verified production leadership (`0.0%` of `16` legacy rows).

---

## 12. Recommended Remediation Plan

1. Fix `assessor.py` to emit `LEADERSHIP_UNVERIFIED` (not `LEADERSHIP_NOT_FOUND`) when `people` is non-empty and `team_verification_status == "MANUAL_CHECK_REQUIRED"`, and implement `STALE` freshness checks.
2. Fix `domain_canonicalizer.py` timeout classification so `ReadTimeout` maps to `TIMEOUT` instead of `TLS_VERIFICATION_FAILED`.
3. Honor `limit` query parameter in `GET /api/exports` for bounded sampling by Agent 3.
4. Run a controlled, operator-approved re-enrichment batch on the `8` profiles with stale pre-14.2 `people` (and subsequently across the `1,102` backlog) so `people` and `team_verification_status` reflect Phase 14.4 accuracy.

---

## 13. Overall Acceptance Status

- **Status:** **PARTIAL** — Database referential integrity, contact/product evidence provenance, and API schemas are solid (`PASS`), while existing production `people` rows (`16/16` pre-14.2 false positives), `0/1,102` persisted `team_verification_status`, and minor assessor/timeout/export bugs require remediation before Agent 3 relies on production `website_intel` records.

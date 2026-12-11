# AGENT 2 — STAGE 2: READ-ONLY DEMO READINESS REPORT

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Date:** 2026-12-11  
**Assessment Mode:** Strictly Read-Only (restored codebase; zero files, code, tests, schemas, or production records modified)

---

## Verdict

**`2. PARTIALLY — Works with limitations.`**

Agent 2 starts cleanly on `127.0.0.1`, connects to PostgreSQL (`exhibitor_scraper` read-only + `website_intel` runtime), serves real company profiles and streaming CSV/JSON exports, and renders the dashboard in Chromium with zero JavaScript console or page errors. However, **6 specific UI/UX and data-coverage limitations** exist in the restored state that prevent an unconditional `YES — Fully demo-ready` verdict.

---

## 1. Evidence Summary by Verification Method

| Area | Code Inspection | Automated Tests | Live Browser / HTTP Verification |
|---|---|---|---|
| **Database & Agent 1 Integration** | `ExhibitorReaderRepository._assert_read_only()` blocks SQL writes (`repository_reader.py:27-57`) | `test_api.py` + Phase 2.4 `814/814` baseline | `health-check` HEALTHY; live DB counts: `13,338` Agent 1 exhibitors, `3,111` with websites, `797` enriched profiles |
| **API & Exports** | `routes.py` + `service.py` (`CompanyProfileResponse`, `stream_export`) | `22/22` in `test_api.py` | All 8 live endpoints tested on `127.0.0.1:8012` (`200` for valid, `404` missing, `400` bad UUID, `JSON`/`CSV` exports) |
| **Data Quality & Freshness** | `assessor.py` + `service.py` (`last_ok_crawl` subquery, `apply_freshness`) | `18/18` in `test_phase2_dq_remediation.py` + `test_phase2_3_freshness_correction.py` | `GET /profile` returns `data_quality.field_states` (`10` fields) + `team_verification_status`; **not rendered in UI** |
| **Security Controls** | `app/core/security/` + `main.py:583-586` (`127.0.0.1` loopback guard) | `89/89` in `test_security_core.py` | Server bound strictly to `127.0.0.1` |
| **Dashboard UI (Restored)** | `app/static/index.html` + `app/static/js/app.js` | N/A (no browser tests in repo) | Playwright Chromium (`1440x900` & `390x844`): `0` console errors, `0` page errors, `15` explorer rows, `0` mobile overflow |

---

## 2. Live API Verification (`http://127.0.0.1:8012`)

| Endpoint | HTTP Status | Latency | Observed Live Response |
|---|---:|---:|---|
| `GET /health` | `200` | `1265.0 ms` | Healthy |
| `GET /api/dashboard/metrics` | `200` | `2356.1 ms` | `agent1: 13338`, `websites: 3111`, `enriched: 797`, `completed: 845`, `failed: 232` |
| `GET /api/exhibitors?page=1&page_size=20` | `200` | `1388.1 ms` | Paginated real exhibitor rows |
| `GET /api/exhibitors/8c20ecb8-c3ad-41c7-8a04-30b9cb9f6b61/profile` (`AIROX`) | `200` | `3117.5 ms` | `team_verification_status: "MANUAL_CHECK_REQUIRED"`, `10` `data_quality.field_states`, `14` contacts, `3` techs, `8` products |
| `GET /api/exhibitors/00000000-0000-4000-8000-000000000099/profile` | `404` | `1600.2 ms` | Not found error |
| `GET /api/exhibitors/not-a-uuid/profile` | `400` | `2.9 ms` | UUID validation error |
| `GET /api/exports?format=json&dataset=enriched&limit=3` | `200` | `3562.8 ms` | Valid JSON array (`2` records) |
| `GET /api/exports?format=csv&dataset=all&limit=3` | `200` | `3047.6 ms` | Valid CSV (`4` lines: header + `3` rows) |

---

## 3. Live Browser Verification (Playwright Chromium)

- **Desktop (`1440x900`):**
  - Overview Dashboard (`stage2_overview_desktop.png`): Renders live metrics (`13,338` Total Exhibitors, `3,111` With Websites, `797` Enriched Profiles, `0` Active Jobs, `845` Success Count, `232` Failed/Issues) and `Recent Extraction Activity` table.
  - Exhibitor Explorer & Search (`stage2_explorer_desktop.png`): Loads `15` rows per page; typing `"AIROX"` filters the table to `1` matching record.
  - Company Dossier Drawer (`stage2_dossier_desktop.png`): Opens slide-over drawer with `Overview`, `Tech Stack`, `Contacts`, `Locations`, `Offerings`, and `Crawl Telemetry` tabs.
  - Exports View (`stage2_exports_desktop.png`): Renders dataset radio buttons and JSON/CSV format buttons.
- **Mobile (`390x844`):**
  - `mobile_horizontal_overflow: false` (no unintended horizontal overflow).
- **Errors:** `console_errors: []`, `page_errors: []`.

---

## 4. Automated Test Results (Restored State)

Ran targeted suites on the restored repository (`pytest` exit code `0`):
- `tests/test_api.py` (`22`), `tests/test_phase2_dq_remediation.py` (`10`), `tests/test_phase2_3_freshness_correction.py` (`8`), `tests/test_security_core.py` (`89`): **129 passed, 0 failed** in `4.53s`.

---

## 5. Confirmed Limitations in Restored State

1. **Data Quality & Freshness Not Rendered in UI (`app/static/js/app.js` / `index.html`):** Although `GET /api/exhibitors/{id}/profile` returns `data_quality.field_states`, `last_crawled_at`, `manual_review_reasons`, and `technical_issues`, the dossier UI does not display field-level quality states, stale/missing indicators, or manual-review reasons.
2. **Unsafe Leadership UI Fallback (`app/static/js/app.js:1788`):** If `profile.team_verification_status` is absent and `people.length > 0`, `app.js` falls back to `"VERIFIED"` instead of `"MANUAL_CHECK_REQUIRED"`.
3. **Export Centre Dataset Mismatch (`index.html:655-671` vs `service.py:1787-1789`):** Live browser inspection confirmed the Export radio buttons submit `all`, `contacts`, or `technologies`, whereas `DashboardService.stream_export()` only filters `websites` and `enriched` (so `contacts` and `technologies` silently fall back to `all`).
4. **Missing Explorer Filters & UUID Search (`index.html`, `routes.py`, `service.py`):** Exhibitor Explorer has no `has_website` or `data_quality` filter, and `search` does not match Exhibitor UUIDs.
5. **No Dedicated Demo Startup Script:** Starting the demo requires running `.venv\Scripts\python.exe -m app.main dashboard --host 127.0.0.1 --port 8000` manually.
6. **Remote DB Latency (`1.3s–3.5s` per API call):** Queries against Neon PostgreSQL take ~1.3–3.5s, so presenters must allow a short loading pause after typing in search or opening a dossier.

---

## 6. Next Step

Awaiting your approval on whether to:
- Present the demo as-is with these documented limitations, **or**
- Authorize targeted fixes for items 1–5 above.

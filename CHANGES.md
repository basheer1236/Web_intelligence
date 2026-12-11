# Frontend Redesign & Hardening Changes (Milestone 4.4.5.1)

## 1. Visual Direction & Design Tokens
- **Palette:** Implemented near-black layered surfaces (`#090a0d`, `#111318`, `#181b22`, `#21252f`) with 1px borders at 8%–14% white opacity.
- **Accent System:** Centralized single Emerald accent (`--accent: #10b981; --accent-hover: #059669; --accent-subtle: rgba(16, 185, 129, 0.12)`) as CSS custom properties in `app/static/css/app.css` for easy swapping.
- **Lighting & Atmosphere:** Subtle hero radial glow (`.hero-glow`) and faint top-edge highlight (`box-shadow: inset 0 1px 0 0 rgba(255, 255, 255, 0.05)`).
- **Typography:** Upgraded font stack to Inter (UI) and JetBrains Mono (data/IDs/telemetry), enforcing WCAG AA contrast (minimum 4.5:1) and eliminating sub-11px labels.
- **Animations:** Subtle 150–220ms transitions for drawer slide-overs, pulse rings, and shimmering loading skeletons, with full `prefers-reduced-motion` compliance.

---

## 2. Layout & UX Enhancements
- **App Shell:**
  - Collapsible sidebar with toggleable icon-rail mode and live engine connectivity badge.
  - Sticky top header featuring a Global Command Palette (`Ctrl+K` / `Cmd+K`) to jump to views or exhibitors.
- **Overview View (Bento Grid):**
  - Hero KPI row: Total exhibitors, with websites (and % of cohort), enriched profiles, and calculated extraction success rate.
  - Segmented pipeline execution bar visualizing Pending / Running / Completed / Failed distributions.
  - Live activity feed with relative timestamps ("2m ago"), status pills, and track action.
  - Illustrated empty state and retry button on load errors.
- **Exhibitor Explorer:**
  - Sticky filter bar: search input with quick clear, segmented status chips, scrape job dropdown, and "Has Website" filter.
  - Sortable table columns with clickable headers and `aria-sort` indicators.
  - Row selection checkboxes with an animated bulk action bar ("Start Agent 2 for N selected") with client-side concurrency limiter.
  - Cleaner row design with company initials avatar, clean short domain link, relative timestamps, and primary "Enrich" button (disabled if already RUNNING).
  - Page-size selector (15, 25, 50, 100) and keyboard-navigable pagination.
- **Slide-Over Drawers (Replaced Centered Modals):**
  - Right-side slide-over drawer for Exhibitor Details and Company Intelligence Profile.
  - Interactive SVG circular score gauges for Completeness and Confidence scores.
  - Tabbed dossier: Overview, Tech Stack (with confidence bars), Contacts (with 1-click clipboard copy), and Crawl Telemetry.
  - Removed misleading fallback defaults ("Corporation", "B2B", "Global", "India") in favor of honest "Not detected" status.
- **Execution Tracker & Stepper:**
  - Stepped progression tracker: Queued &rarr; Crawling &rarr; Extracting &rarr; Completed / Failed.
  - Client-side elapsed time ticker and pages-crawled count.
  - Actionable error box with a direct "Retry Enrichment" button.
- **Toast Notifications:**
  - Replaced all blocking browser `window.alert()` calls with an auto-dismissing, stackable toast notification system.
- **Routing & State Persistence:**
  - URL hash routing (`#overview`, `#explorer`, `#architecture`) supporting browser back/forward and refresh.

---

## 3. Bug Fixes & Security Hardening
- **XSS Prevention:** Sanitized all dynamic strings, database attributes, and error messages via `escapeHtml()`.
- **Event Delegation:** Replaced quote-escaped inline `onclick` string handlers with `data-*` attributes and global event delegation.
- **Link Hardening:** Added `rel="noopener noreferrer"` to all external website and source links.
- **Race Condition Guard:** Implemented a request ID counter in `loadExhibitors()` to drop stale responses during fast typing or rapid filter switching.
- **Concurrency Guard:** Automatically disabled "Start Agent 2" and displayed "Running..." if an exhibitor already has a RUNNING job.
- **Memory & Polling Cleanup:** Cleaned up active interval timers upon closing the execution tracker.

---

## 4. Stubbed / Future Backend Milestones
- `// TODO: backend`: Add native `has_website=true|false` query filter to `GET /api/exhibitors` (currently filtered client-side on fetched pages).
- `// TODO: backend`: Add native bulk dispatch endpoint `POST /api/enrichments/batch` (currently orchestrated via client-side concurrency pool).

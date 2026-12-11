/**
 * app/static/js/app.js
 * Agent 2: Website Intelligence Dashboard Controller
 * SimpleScraper UI Reference Implementation
 */

// Global Application State
const state = {
  currentView: "intelligence",
  metrics: null,
  scrapeJobs: [],
  selectedScrapeJobId: "",
  exhibitors: {
    items: [],
    total: 0,
    page: 1,
    pageSize: 15,
    totalPages: 1,
    search: "",
    status: "",
    loading: false,
  },
  selectedExhibitorIds: new Set(),
  technologies: [],
  selectedTechCategory: "ALL",
  history: {
    items: [],
    total: 0,
    page: 1,
    pageSize: 20,
    status: "ALL",
  },
  recipes: [],
  selectedProfile: null,
  activeDossierTab: "overview",
  exportFormat: "json",
};

// ============================================================================
// Initialization & Lifecycle
// ============================================================================

document.addEventListener("DOMContentLoaded", () => {
  initRouting();
  initSidebar();
  initHeaderControls();
  initExhibitorExplorer();
  initTechnologyCatalog();
  initHistoryView();
  initRecipes();
  initExports();
  initDossierDrawer();

  // Initial load
  loadScrapeJobs();
  loadOverviewMetrics();
  loadLatestBatchProgress();
});

// ============================================================================
// Hash Routing & View Navigation (Streamlined Core Views)
// ============================================================================

function initRouting() {
  const handleHashChange = () => {
    const rawHash = window.location.hash.replace("#", "") || "intelligence";
    if (rawHash.startsWith("profile/")) {
      const id = rawHash.replace("profile/", "");
      switchView("intelligence", false);
      openDossier(id);
    } else {
      switchView(rawHash, false);
    }
  };

  window.addEventListener("hashchange", handleHashChange);
  handleHashChange();
}

function switchView(viewName, updateHash = true) {
  const validViews = [
    "overview",
    "intelligence",
    "technologies",
    "history",
    "recipes",
    "exports",
    "settings",
  ];
  const targetView = validViews.includes(viewName) ? viewName : "intelligence";
  state.currentView = targetView;

  if (updateHash) {
    window.location.hash = targetView;
  }

  // Update Navigation Active State
  document.querySelectorAll(".nav-item").forEach((btn) => {
    if (btn.getAttribute("data-view") === targetView) {
      btn.classList.add("active");
    } else {
      btn.classList.remove("active");
    }
  });

  // Toggle View Panels
  document.querySelectorAll(".view-panel").forEach((panel) => {
    if (panel.id === `view-${targetView}`) {
      panel.classList.remove("hidden");
    } else {
      panel.classList.add("hidden");
    }
  });

  // Update Header Titles
  updateHeader(targetView);

  // Lazy Load Data for View
  if (targetView === "overview") {
    loadOverviewMetrics();
  } else if (targetView === "intelligence") {
    loadExhibitors();
  } else if (targetView === "technologies") {
    loadTechnologies();
  } else if (targetView === "history") {
    loadHistory();
  } else if (targetView === "recipes") {
    loadRecipes();
  }
}

function updateHeader(viewName) {
  const titles = {
    overview: { title: "Overview Dashboard", subtitle: "Aggregate metrics and recent scraping intelligence" },
    intelligence: { title: "Website Intelligence Directory", subtitle: "Searchable directory of companies, contacts, and lead profiles" },
    technologies: { title: "Technology Stack Intelligence", subtitle: "Detected CMS, frameworks, web servers, and analytics" },
    history: { title: "Extraction & Crawl History", subtitle: "Audit log of all enrichment executions and diagnostic traces" },
    recipes: { title: "Saved Extraction Recipes", subtitle: "Production scraping templates for directories and corporate leads" },
    exports: { title: "Exports Hub", subtitle: "Download structured JSON and CSV datasets" },
    settings: { title: "System Settings", subtitle: "Runtime configuration, SSRF policies, and Neon DB isolation" },
  };

  const header = titles[viewName] || titles.intelligence;
  const titleEl = document.getElementById("header-title");
  const subEl = document.getElementById("header-subtitle");
  if (titleEl) titleEl.textContent = header.title;
  if (subEl) subEl.textContent = header.subtitle;
}

// ============================================================================
// Sidebar & Header Controls
// ============================================================================

function initSidebar() {
  const toggleBtn = document.getElementById("sidebar-toggle-btn");
  const sidebar = document.getElementById("sidebar");
  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener("click", () => {
      sidebar.classList.toggle("w-64");
      sidebar.classList.toggle("w-16");
      document.querySelectorAll(".sidebar-text").forEach((el) => {
        el.classList.toggle("hidden");
      });
    });
  }

  // Navigation Click Handler
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const view = btn.getAttribute("data-view");
      if (view) switchView(view);
    });
  });
}

function initHeaderControls() {
  const jobFilter = document.getElementById("scrape-job-filter");
  if (jobFilter) {
    jobFilter.addEventListener("change", (e) => {
      state.selectedScrapeJobId = e.target.value;
      updateScrapeUrlSummary();
      if (state.currentView === "overview") {
        loadOverviewMetrics();
      } else if (state.currentView === "intelligence") {
        state.exhibitors.page = 1;
        state.selectedExhibitorIds.clear();
        updateBatchSelectionUI();
        loadExhibitors();
      }
    });
  }

  // Delete Exhibitor List Button Listeners
  const headerDeleteBtn = document.getElementById("btn-delete-job-header");
  const bannerDeleteBtn = document.getElementById("btn-delete-selected-job");
  headerDeleteBtn?.addEventListener("click", openDeleteJobModal);
  bannerDeleteBtn?.addEventListener("click", openDeleteJobModal);

  // Modal Control Listeners
  document.getElementById("btn-cancel-delete-job")?.addEventListener("click", closeDeleteJobModal);
  document.getElementById("delete-job-backdrop")?.addEventListener("click", closeDeleteJobModal);
  document.getElementById("btn-confirm-delete-job")?.addEventListener("click", executeDeleteSelectedJob);
}

function updateScrapeUrlSummary() {
  const summaryEl = document.getElementById("scrape-url-summary");
  const badgeEl = document.getElementById("btn-scrape-all-badge");
  const bannerDeleteBtn = document.getElementById("btn-delete-selected-job");
  const headerDeleteBtn = document.getElementById("btn-delete-job-header");
  const selectedJob = state.scrapeJobs.find((j) => j.id === state.selectedScrapeJobId);

  if (selectedJob) {
    if (summaryEl) {
      const cleanUrl = selectedJob.source_url || "Selected Event";
      summaryEl.textContent = `Target Source URL: ${cleanUrl} (${selectedJob.records_saved} total records).`;
    }
    if (badgeEl) {
      badgeEl.textContent = `${selectedJob.records_saved} records`;
    }
    bannerDeleteBtn?.classList.remove("hidden");
    headerDeleteBtn?.classList.remove("hidden");
  } else {
    if (summaryEl) {
      summaryEl.textContent = "Select a source URL above to batch scrape all its exhibitors with 1 click.";
    }
    if (badgeEl) {
      badgeEl.textContent = "All Global";
    }
    bannerDeleteBtn?.classList.add("hidden");
    headerDeleteBtn?.classList.add("hidden");
  }
}

function openDeleteJobModal() {
  const selectedJob = state.scrapeJobs.find((j) => j.id === state.selectedScrapeJobId);
  if (!selectedJob) {
    showToast("Please select a specific exhibitor list from the dropdown first.", "error");
    return;
  }
  const modal = document.getElementById("delete-job-modal");
  const urlEl = document.getElementById("delete-modal-url");
  const countEl = document.getElementById("delete-modal-count");
  if (urlEl) urlEl.textContent = selectedJob.source_url || "Unknown Event URL";
  if (countEl) countEl.textContent = `${selectedJob.records_saved || 0} exhibitors`;
  modal?.classList.remove("hidden");
}

function closeDeleteJobModal() {
  const modal = document.getElementById("delete-job-modal");
  modal?.classList.add("hidden");
}

async function executeDeleteSelectedJob() {
  const jobId = state.selectedScrapeJobId;
  if (!jobId) {
    showToast("No exhibitor list selected to delete.", "error");
    return;
  }
  const confirmBtn = document.getElementById("btn-confirm-delete-job");
  const origContent = confirmBtn ? confirmBtn.innerHTML : "";
  if (confirmBtn) {
    confirmBtn.disabled = true;
    confirmBtn.innerHTML = `<span>Deleting...</span>`;
  }
  try {
    const res = await fetch(`/api/scrape-jobs/${encodeURIComponent(jobId)}`, {
      method: "DELETE",
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Failed to delete exhibitor list");
    }
    const data = await res.json();
    showToast(`Exhibitor list deleted! (${data.orphan_exhibitors_deleted || 0} records removed)`, "success");
    closeDeleteJobModal();

    // Reset selection and reload lists
    state.selectedScrapeJobId = "";
    await loadScrapeJobs();
    if (state.currentView === "overview") {
      loadOverviewMetrics();
    } else if (state.currentView === "intelligence") {
      state.exhibitors.page = 1;
      state.selectedExhibitorIds.clear();
      updateBatchSelectionUI();
      loadExhibitors();
    }
  } catch (err) {
    showToast(`Delete failed: ${err.message}`, "error");
  } finally {
    if (confirmBtn) {
      confirmBtn.disabled = false;
      confirmBtn.innerHTML = origContent;
    }
  }
}

// ============================================================================
// VIEW 1: OVERVIEW CONTROLLER
// ============================================================================

async function loadScrapeJobs() {
  try {
    const res = await fetch("/api/scrape-jobs");
    if (!res.ok) return;
    state.scrapeJobs = await res.json();
    const select = document.getElementById("scrape-job-filter");
    if (select) {
      select.innerHTML = '<option value="">All Scrape Jobs (Global)</option>';
      state.scrapeJobs.forEach((job) => {
        const opt = document.createElement("option");
        opt.value = job.id;
        const urlShort = job.source_url ? job.source_url.replace(/^https?:\/\//, "").slice(0, 32) : "Job " + job.id.slice(0, 8);
        opt.textContent = `${urlShort} (${job.records_saved} records)`;
        select.appendChild(opt);
      });

      // Default to first scrape job if available
      if (state.scrapeJobs.length > 0 && !state.selectedScrapeJobId) {
        state.selectedScrapeJobId = state.scrapeJobs[0].id;
        select.value = state.selectedScrapeJobId;
        updateScrapeUrlSummary();
      }
    }
  } catch (err) {
    console.error("Failed to load scrape jobs:", err);
  }
}

let metricsPollInFlight = false;

async function loadOverviewMetrics() {
  if (metricsPollInFlight) return;
  metricsPollInFlight = true;
  try {
    let url = "/api/dashboard/metrics";
    if (state.selectedScrapeJobId) {
      url += `?scrape_job_id=${encodeURIComponent(state.selectedScrapeJobId)}`;
    }
    const res = await fetch(url);
    if (!res.ok) throw new Error("Failed loading metrics");
    const data = await res.json();
    state.metrics = data;

    renderMetric("metric-total-exhibitors", data.total_agent1_exhibitors);
    renderMetric("metric-with-websites", data.total_with_websites);
    renderMetric("metric-enriched-profiles", data.total_enriched_profiles);
    renderMetric("metric-running-jobs", data.running_enrichments || 0);
    renderMetric("metric-completed-jobs", data.completed_enrichments);
    renderMetric("metric-failed-jobs", data.failed_enrichments || 0);

    renderLiveEnrichmentBar(data);
    renderRecentActivity(data.recent_activity || []);
    syncMetricsAutoPolling(data);
  } catch (err) {
    console.error("Metrics load error:", err);
  } finally {
    metricsPollInFlight = false;
  }
}

let batchPollTimer = null;
let batchPollInFlight = false;
let activeBatchId = null;

async function loadLatestBatchProgress() {
  try {
    const res = await fetch("/api/enrichments/batches/latest");
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.batch_id) {
      activeBatchId = data.batch_id;
      renderBulkBatchProgress(data);
      if (data.is_active) {
        startBatchProgressPolling(data.batch_id, false);
      }
    }
  } catch (_err) {
    // Keep UI unaffected if no batch exists
  }
}

function startBatchProgressPolling(batchId, fetchImmediately = true) {
  if (!batchId) return;
  activeBatchId = batchId;
  if (batchPollTimer) {
    clearInterval(batchPollTimer);
    batchPollTimer = null;
  }
  if (fetchImmediately) {
    pollBatchProgress(batchId);
  }
  batchPollTimer = setInterval(() => {
    if (document.visibilityState === "visible" && activeBatchId === batchId) {
      pollBatchProgress(batchId);
    }
  }, 1000);
}

async function pollBatchProgress(batchId) {
  if (batchPollInFlight) return;
  batchPollInFlight = true;
  try {
    const res = await fetch(`/api/enrichments/batches/${encodeURIComponent(batchId)}`);
    if (!res.ok) return;
    const data = await res.json();
    renderBulkBatchProgress(data);

    if (!data.is_active) {
      if (batchPollTimer) {
        clearInterval(batchPollTimer);
        batchPollTimer = null;
      }
      loadOverviewMetrics();
      if (typeof loadExhibitors === "function") {
        loadExhibitors();
      }
    }
  } catch (_err) {
    // Preserve current progress display on temporary network failure
  } finally {
    batchPollInFlight = false;
  }
}

function _formatBatchTime(isoStr) {
  if (!isoStr) return "—";
  try {
    return new Date(isoStr).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch (_e) {
    return "—";
  }
}

function renderBulkBatchProgress(data) {
  const card = document.getElementById("bulk-batch-progress-card");
  if (!card || !data) return;
  card.classList.remove("hidden");

  const setTxt = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.textContent = String(val);
  };
  setTxt("bulk-count-total", data.total ?? 0);
  setTxt("bulk-count-completed", data.completed ?? 0);
  setTxt("bulk-count-running", data.running ?? 0);
  setTxt("bulk-count-pending", data.pending ?? 0);
  setTxt("bulk-count-failed", data.failed ?? 0);
  setTxt("bulk-batch-percent", `${data.progress_percent ?? 0}%`);

  const fill = document.getElementById("bulk-batch-progress-fill");
  if (fill) {
    const pct = data.progress_percent ?? 0;
    fill.style.width = `${data.is_active ? Math.max(pct, 4) : pct}%`;
  }

  const badge = document.getElementById("bulk-batch-status-badge");
  const dot = document.getElementById("bulk-batch-dot");
  const banner = document.getElementById("bulk-batch-complete-banner");
  if (data.is_active) {
    if (badge) {
      badge.className = "ss-badge ss-badge-info text-[11px]";
      badge.textContent = "Running";
    }
    if (dot) dot.classList.remove("hidden");
    if (banner) banner.classList.add("hidden");
  } else {
    if (dot) dot.classList.add("hidden");
    const hasFail = (data.failed || 0) > 0;
    if (badge) {
      badge.className = hasFail ? "ss-badge ss-badge-warning text-[11px]" : "ss-badge ss-badge-success text-[11px]";
      badge.textContent = hasFail ? "Completed with Failures" : "Completed";
    }
    if (banner) {
      banner.className = hasFail
        ? "px-3.5 py-2.5 rounded-lg text-xs font-medium border border-amber-200 bg-amber-50 text-amber-800"
        : "px-3.5 py-2.5 rounded-lg text-xs font-medium border border-emerald-200 bg-emerald-50 text-emerald-800";
      banner.textContent = `Batch finished: ${data.completed} completed, ${data.failed} failed out of ${data.total} exhibitors.`;
      banner.classList.remove("hidden");
    }
  }

  const latestEl = document.getElementById("bulk-batch-latest");
  if (latestEl) {
    if (data.latest_processed) {
      const lp = data.latest_processed;
      latestEl.textContent = `Latest processed: ${lp.company_name} (${lp.status})`;
    } else if (data.is_active) {
      latestEl.textContent = `Processing ${data.running || 0} running, ${data.pending || 0} pending...`;
    } else {
      latestEl.textContent = "Batch execution complete.";
    }
  }

  const tbody = document.getElementById("bulk-batch-items-tbody");
  if (tbody) {
    const items = Array.isArray(data.items) ? data.items : [];
    const statusOrder = { RUNNING: 0, PENDING: 1, FAILED: 2, COMPLETED: 3 };
    const sorted = [...items].sort((a, b) => (statusOrder[a.status] ?? 9) - (statusOrder[b.status] ?? 9));
    tbody.innerHTML = sorted
      .slice(0, 100)
      .map((it) => {
        const badgeMap = {
          PENDING: '<span class="ss-badge ss-badge-neutral text-[10px]">Pending</span>',
          RUNNING: '<span class="ss-badge ss-badge-info text-[10px]">Running</span>',
          COMPLETED: '<span class="ss-badge ss-badge-success text-[10px]">Completed</span>',
          FAILED: '<span class="ss-badge ss-badge-danger text-[10px]">Failed</span>',
        };
        const stBadge = badgeMap[it.status] || escapeHtml(it.status || "");
        let host = it.website_url || "—";
        try {
          if (it.website_url) host = new URL(it.website_url).hostname;
        } catch (_e) {}
        const detail = it.error_summary ? escapeHtml(String(it.error_summary).slice(0, 90)) : (it.status === "COMPLETED" ? "Enriched" : "—");
        return `
          <tr class="border-t border-[#f3f4f6] text-xs">
            <td class="px-3 py-2 font-medium text-[#111318]">${escapeHtml(it.company_name || "")}</td>
            <td class="px-3 py-2 font-mono text-[11px] text-[#6b7280]">${escapeHtml(host)}</td>
            <td class="px-3 py-2">${stBadge}</td>
            <td class="px-3 py-2 font-mono text-[11px] text-[#6b7280]">${_formatBatchTime(it.started_at)}</td>
            <td class="px-3 py-2 font-mono text-[11px] text-[#6b7280]">${_formatBatchTime(it.completed_at)}</td>
            <td class="px-3 py-2 text-[11px] text-[#6b7280] max-w-xs truncate" title="${escapeHtml(it.error_summary || "")}">${detail}</td>
          </tr>
        `;
      })
      .join("");
  }
}

let metricsPollTimer = null;

function syncMetricsAutoPolling(data) {
  const activeCount =
    (data.running_enrichments || 0) +
    (data.pending_enrichments || 0) +
    ((data.active_enrichments && data.active_enrichments.length) || 0);

  if (activeCount > 0 && !metricsPollTimer) {
    metricsPollTimer = setInterval(() => {
      if (document.visibilityState === "visible") {
        loadOverviewMetrics();
      }
    }, 3000);
  } else if (activeCount === 0 && metricsPollTimer) {
    clearInterval(metricsPollTimer);
    metricsPollTimer = null;
  }
}

function renderLiveEnrichmentBar(data) {
  const bar = document.getElementById("live-enrichment-bar");
  const badge = document.getElementById("live-enrichment-badge");
  const summary = document.getElementById("live-enrichment-summary");
  const fill = document.getElementById("live-enrichment-progress-fill");
  const targetsEl = document.getElementById("live-enrichment-targets");
  if (!bar || !badge || !summary || !fill || !targetsEl) return;

  const activeList = Array.isArray(data.active_enrichments) ? data.active_enrichments : [];
  const runningCount = data.running_enrichments || 0;
  const pendingCount = data.pending_enrichments || 0;
  const hasActive = runningCount > 0 || pendingCount > 0 || activeList.length > 0;

  if (!hasActive) {
    bar.classList.add("hidden");
    targetsEl.innerHTML = "";
    return;
  }

  bar.classList.remove("hidden");

  const badgeParts = [];
  if (runningCount > 0) badgeParts.push(`${runningCount} running`);
  if (pendingCount > 0) badgeParts.push(`${pendingCount} queued`);
  if (badgeParts.length === 0) badgeParts.push(`${activeList.length} active`);
  badge.textContent = badgeParts.join(" · ");

  const totalTargets = Math.max(
    data.total_with_websites || 0,
    (data.completed_enrichments || 0) + (data.failed_enrichments || 0) + runningCount + pendingCount
  );
  const doneTargets = (data.completed_enrichments || 0) + (data.failed_enrichments || 0);
  const pct = totalTargets > 0 ? Math.min(100, Math.round((doneTargets / totalTargets) * 100)) : 0;

  summary.textContent = `${doneTargets.toLocaleString()} / ${totalTargets.toLocaleString()} targets (${pct}%)`;
  fill.style.width = `${Math.max(pct, runningCount > 0 ? 4 : 0)}%`;

  if (activeList.length === 0) {
    targetsEl.innerHTML = `<span class="text-xs text-[#6b7280]">Workers active — waiting for next target telemetry...</span>`;
    return;
  }

  targetsEl.innerHTML = activeList
    .slice(0, 6)
    .map((job) => {
      const name = escapeHtml(job.company_name || "Direct URL Target");
      const rawUrl = job.target_url || "";
      let host = rawUrl;
      try {
        if (rawUrl) host = new URL(rawUrl).hostname;
      } catch (_) {}
      const elapsed = typeof job.elapsed_seconds === "number" ? `${job.elapsed_seconds}s` : "...";
      const isRunning = job.status === "RUNNING";
      const pillClass = isRunning
        ? "bg-white border-[#93c5fd] text-[#1e3a8a]"
        : "bg-[#f9fafb] border-[#e5e7eb] text-[#4b5563]";
      const dotClass = isRunning ? "bg-[#2563eb]" : "bg-[#9ca3af]";

      return `
        <div class="inline-flex items-center gap-2 px-2.5 py-1 rounded-md border text-xs ${pillClass}">
          <span class="w-1.5 h-1.5 rounded-full ${dotClass}"></span>
          <span class="font-medium truncate max-w-[180px]" title="${name}">${name}</span>
          ${host ? `<span class="text-[11px] text-[#6b7280] font-mono truncate max-w-[160px]" title="${escapeHtml(rawUrl)}">${escapeHtml(host)}</span>` : ""}
          <span class="text-[11px] font-mono text-[#2563eb]">${elapsed}</span>
        </div>
      `;
    })
    .join("");
}

function renderMetric(elementId, val) {
  const el = document.getElementById(elementId);
  if (el) {
    el.textContent = typeof val === "number" ? val.toLocaleString() : (val || "0");
  }
}

function renderRecentActivity(jobs) {
  const tbody = document.getElementById("overview-activity-tbody");
  if (!tbody) return;

  if (!jobs || jobs.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="7" class="ss-table-td text-center py-8 text-[#6b7280]">
          No recent extraction jobs recorded. Select a URL in Website Intelligence to start!
        </td>
      </tr>
    `;
    return;
  }

  tbody.innerHTML = jobs
    .map((j, idx) => {
      const company = escapeHtml(j.company_name || "Direct URL Target");
      const duration = j.duration_seconds ? `${j.duration_seconds}s` : "-";
      const statusBadge = getStatusBadge(j.status);
      const time = j.created_at ? formatTimeAgo(j.created_at) : "-";

      return `
        <tr class="ss-table-tr">
          <td class="ss-table-td font-mono text-[#9ca3af]">${idx + 1}</td>
          <td class="ss-table-td font-medium text-[#111318]">${company}</td>
          <td class="ss-table-td"><span class="ss-badge ss-badge-neutral text-[11px]">Scrapling 0.5.1</span></td>
          <td class="ss-table-td">${statusBadge}</td>
          <td class="ss-table-td font-mono text-[#6b7280]">${duration}</td>
          <td class="ss-table-td text-[#6b7280] text-xs">${time}</td>
          <td class="ss-table-td text-right">
            ${
              j.exhibitor_id
                ? `<button onclick="openDossier('${j.exhibitor_id}')" class="ss-btn-secondary ss-btn-sm">View Dossier</button>`
                : `<span class="text-[#9ca3af] text-xs">-</span>`
            }
          </td>
        </tr>
      `;
    })
    .join("");
}

// ============================================================================
// VIEW 2: WEBSITE INTELLIGENCE (PRIMARY DIRECTORY VIEW)
// ============================================================================

function initExhibitorExplorer() {
  const searchInput = document.getElementById("explorer-search-input");
  if (searchInput) {
    let debounce = null;
    searchInput.addEventListener("input", (e) => {
      clearTimeout(debounce);
      debounce = setTimeout(() => {
        state.exhibitors.search = e.target.value.trim();
        state.exhibitors.page = 1;
        loadExhibitors();
      }, 300);
    });
  }

  // Quick Status Filter Pills (All, Unprocessed, Completed, Running, Failed)
  document.querySelectorAll(".status-filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll(".status-filter-pill").forEach((p) => {
        p.className = "status-filter-pill ss-badge ss-badge-neutral px-3 py-1 cursor-pointer font-medium";
      });
      pill.className = "status-filter-pill ss-badge ss-badge-brand px-3 py-1 cursor-pointer font-semibold";
      state.exhibitors.status = pill.getAttribute("data-status") || "";
      state.exhibitors.page = 1;
      loadExhibitors();
    });
  });

  // Batch Scrape from Selected URL Button
  const scrapeAllBtn = document.getElementById("btn-scrape-all-url");
  if (scrapeAllBtn) {
    scrapeAllBtn.addEventListener("click", async () => {
      if (!state.selectedScrapeJobId) {
        showToast("Please select a specific scrape job source URL first.", "error");
        return;
      }
      scrapeAllBtn.disabled = true;
      scrapeAllBtn.innerHTML = `<span class="ss-dot ss-dot-neutral ss-pulse-brand"></span> Dispatching...`;

      try {
        const res = await fetch("/api/enrichments/batch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            scrape_job_id: state.selectedScrapeJobId,
            status_filter: "UNPROCESSED",
            limit: 500,
          }),
        });

        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Batch dispatch failed");

        showToast(data.message || `Dispatched ${data.dispatched_count} exhibitors!`, "success");
        if (data.batch_id) {
          startBatchProgressPolling(data.batch_id, true);
        } else {
          loadOverviewMetrics();
        }
      } catch (err) {
        showToast(`Batch dispatch error: ${err.message}`, "error");
      } finally {
        scrapeAllBtn.disabled = false;
        scrapeAllBtn.innerHTML = `
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z"/></svg>
          <span>Scrape All Exhibitors From This URL</span>
          <span id="btn-scrape-all-badge" class="ml-1 bg-white/20 text-white px-1.5 py-0.5 rounded font-mono text-[10px]">Active</span>
        `;
        updateScrapeUrlSummary();
      }
    });
  }

  // Select All Checkbox Handler
  const selectAllCb = document.getElementById("cb-select-all");
  if (selectAllCb) {
    selectAllCb.addEventListener("change", (e) => {
      const checked = e.target.checked;
      document.querySelectorAll(".exhibitor-row-cb").forEach((cb) => {
        cb.checked = checked;
        const id = cb.getAttribute("data-id");
        if (checked && id) {
          state.selectedExhibitorIds.add(id);
        } else if (!checked && id) {
          state.selectedExhibitorIds.delete(id);
        }
      });
      updateBatchSelectionUI();
    });
  }

  // Deselect All Button
  const deselectBtn = document.getElementById("btn-deselect-all");
  if (deselectBtn) {
    deselectBtn.addEventListener("click", () => {
      state.selectedExhibitorIds.clear();
      if (selectAllCb) selectAllCb.checked = false;
      document.querySelectorAll(".exhibitor-row-cb").forEach((cb) => (cb.checked = false));
      updateBatchSelectionUI();
    });
  }

  // Scrape Selected Exhibitors Button
  const scrapeSelectedBtn = document.getElementById("btn-scrape-selected");
  if (scrapeSelectedBtn) {
    scrapeSelectedBtn.addEventListener("click", async () => {
      const ids = Array.from(state.selectedExhibitorIds);
      if (ids.length === 0) return;

      scrapeSelectedBtn.disabled = true;
      scrapeSelectedBtn.textContent = `Scraping ${ids.length} selected...`;

      try {
        const res = await fetch("/api/enrichments/batch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            exhibitor_ids: ids,
            limit: 500,
          }),
        });

        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Dispatch failed");

        showToast(`Dispatched ${ids.length} selected exhibitors!`, "success");
        state.selectedExhibitorIds.clear();
        updateBatchSelectionUI();
        if (data.batch_id) {
          startBatchProgressPolling(data.batch_id, true);
        } else {
          loadOverviewMetrics();
        }
      } catch (err) {
        showToast(`Dispatch failed: ${err.message}`, "error");
      } finally {
        scrapeSelectedBtn.disabled = false;
        scrapeSelectedBtn.textContent = "Scrape Selected Exhibitors";
      }
    });
  }

  // Pagination buttons
  const prevBtn = document.getElementById("btn-page-prev");
  const nextBtn = document.getElementById("btn-page-next");
  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      if (state.exhibitors.page > 1) {
        state.exhibitors.page--;
        loadExhibitors();
      }
    });
  }
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      if (state.exhibitors.page < state.exhibitors.totalPages) {
        state.exhibitors.page++;
        loadExhibitors();
      }
    });
  }

  const refreshBtn = document.getElementById("btn-refresh-explorer");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => loadExhibitors());
  }
}

function updateBatchSelectionUI() {
  const bar = document.getElementById("batch-selection-bar");
  const countEl = document.getElementById("batch-selection-count");
  const count = state.selectedExhibitorIds.size;

  if (count > 0) {
    if (bar) bar.classList.remove("hidden");
    if (countEl) countEl.textContent = `${count} exhibitor${count > 1 ? "s" : ""} selected`;
  } else {
    if (bar) bar.classList.add("hidden");
  }
}

async function loadExhibitors() {
  const tbody = document.getElementById("explorer-tbody");
  if (tbody) {
    tbody.innerHTML = `
      <tr>
        <td colspan="8" class="ss-table-td text-center py-12 text-[#6b7280]">
          <div class="inline-flex items-center gap-2">
            <span class="ss-dot ss-dot-brand ss-pulse-brand"></span>
            Loading exhibitors from database...
          </div>
        </td>
      </tr>
    `;
  }

  try {
    const params = new URLSearchParams({
      page: state.exhibitors.page,
      page_size: state.exhibitors.pageSize,
    });
    if (state.exhibitors.search) params.append("search", state.exhibitors.search);
    if (state.exhibitors.status) params.append("status", state.exhibitors.status);
    if (state.selectedScrapeJobId) params.append("scrape_job_id", state.selectedScrapeJobId);

    const res = await fetch(`/api/exhibitors?${params.toString()}`);
    if (!res.ok) throw new Error("Failed to load exhibitors");
    const data = await res.json();

    state.exhibitors.items = data.items || [];
    state.exhibitors.total = data.total || 0;
    state.exhibitors.totalPages = data.total_pages || 1;

    renderExhibitorsTable();
  } catch (err) {
    console.error("Exhibitor list error:", err);
    if (tbody) {
      tbody.innerHTML = `
        <tr>
          <td colspan="8" class="ss-table-td text-center py-8 text-[#dc2626]">
            Failed to load exhibitors from database. Please verify connection.
          </td>
        </tr>
      `;
    }
  }
}

function renderExhibitorsTable() {
  const tbody = document.getElementById("explorer-tbody");
  const countBadge = document.getElementById("explorer-count-badge");
  const paginationInfo = document.getElementById("explorer-pagination-info");
  const pageCurrent = document.getElementById("explorer-page-current");
  const prevBtn = document.getElementById("btn-page-prev");
  const nextBtn = document.getElementById("btn-page-next");
  const selectAllCb = document.getElementById("cb-select-all");

  if (countBadge) {
    countBadge.textContent = `${state.exhibitors.total.toLocaleString()} exhibitors`;
  }
  if (pageCurrent) {
    pageCurrent.textContent = `${state.exhibitors.page} / ${state.exhibitors.totalPages}`;
  }
  if (paginationInfo) {
    const start = (state.exhibitors.page - 1) * state.exhibitors.pageSize + 1;
    const end = Math.min(state.exhibitors.page * state.exhibitors.pageSize, state.exhibitors.total);
    paginationInfo.textContent = `Showing ${state.exhibitors.total > 0 ? start : 0} to ${end} of ${state.exhibitors.total.toLocaleString()} records`;
  }

  if (prevBtn) prevBtn.disabled = state.exhibitors.page <= 1;
  if (nextBtn) nextBtn.disabled = state.exhibitors.page >= state.exhibitors.totalPages;
  if (selectAllCb) selectAllCb.checked = false;

  if (!tbody) return;

  if (state.exhibitors.items.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="8" class="ss-table-td text-center py-12 text-[#6b7280]">
          No exhibitors matched the active search or filter criteria.
        </td>
      </tr>
    `;
    return;
  }

  const startIndex = (state.exhibitors.page - 1) * state.exhibitors.pageSize;
  tbody.innerHTML = state.exhibitors.items
    .map((item, idx) => {
      const company = escapeHtml(item.company_name);
      const website = item.website
        ? `<a href="${escapeHtml(item.website)}" target="_blank" rel="noopener noreferrer" class="text-[#3f68dd] hover:underline truncate max-w-[200px] inline-block font-mono text-xs">${escapeHtml(item.website)}</a>`
        : `<span class="text-[#9ca3af]">-</span>`;
      const location = escapeHtml([item.city, item.country].filter(Boolean).join(", ") || "-");
      const statusBadge = getStatusBadge(item.enrichment_status);
      const isChecked = state.selectedExhibitorIds.has(item.id) ? "checked" : "";

      return `
        <tr class="ss-table-tr">
          <td class="ss-table-td text-center">
            <input type="checkbox" class="exhibitor-row-cb rounded border-[#d4d4d8] text-[#3f68dd] focus:ring-[#3f68dd]" data-id="${item.id}" ${isChecked} onchange="toggleRowSelection('${item.id}', this)" />
          </td>
          <td class="ss-table-td font-mono text-[#9ca3af]">${startIndex + idx + 1}</td>
          <td class="ss-table-td">
            <div class="font-semibold text-[#111318]">${company}</div>
            <div class="text-[11px] text-[#6b7280] font-mono">${item.id}</div>
          </td>
          <td class="ss-table-td">${website}</td>
          <td class="ss-table-td text-xs text-[#6b7280]">${escapeHtml(item.category || "-")}</td>
          <td class="ss-table-td text-xs">${location}</td>
          <td class="ss-table-td">${statusBadge}</td>
          <td class="ss-table-td text-right">
            <div class="flex items-center justify-end gap-1.5">
              ${
                item.enrichment_status === "COMPLETED"
                  ? `<button onclick="openDossier('${item.id}')" class="ss-btn-primary ss-btn-sm">View Dossier</button>`
                  : `<button onclick="dispatchSingleEnrichment('${item.id}', this)" class="ss-btn-secondary ss-btn-sm">Enrich</button>`
              }
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

function toggleRowSelection(id, cb) {
  if (cb.checked) {
    state.selectedExhibitorIds.add(id);
  } else {
    state.selectedExhibitorIds.delete(id);
  }
  updateBatchSelectionUI();
}

async function dispatchSingleEnrichment(exhibitorId, btnEl) {
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "Dispatched...";
  }
  try {
    const res = await fetch("/api/enrichments", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ exhibitor_id: exhibitorId }),
    });

    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Dispatch failed");

    showToast(`Enrichment job dispatched for ${data.company_name}!`, "success");
    loadExhibitors();
    loadOverviewMetrics();
  } catch (err) {
    showToast(`Dispatch failed: ${err.message}`, "error");
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = "Enrich";
    }
  }
}

// ============================================================================
// VIEW 3: TECHNOLOGY INTELLIGENCE CONTROLLER
// ============================================================================

function initTechnologyCatalog() {
  const searchInput = document.getElementById("tech-search-input");
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      renderTechnologyCards();
    });
  }
}

async function loadTechnologies() {
  const grid = document.getElementById("tech-catalog-grid");
  if (grid) {
    grid.innerHTML = `
      <div class="col-span-3 text-center py-12 text-[#6b7280]">
        <span class="ss-dot ss-dot-brand ss-pulse-brand"></span> Loading technology catalog...
      </div>
    `;
  }

  try {
    const res = await fetch("/api/technologies/catalog");
    if (!res.ok) throw new Error("Failed to load tech catalog");
    state.technologies = await res.json();

    renderTechnologyCategoryTabs();
    renderTechnologyCards();
  } catch (err) {
    console.error("Tech catalog error:", err);
  }
}

function renderTechnologyCategoryTabs() {
  const tabsContainer = document.getElementById("tech-category-tabs");
  if (!tabsContainer) return;

  const cats = ["ALL", ...state.technologies.map((c) => c.category)];
  tabsContainer.innerHTML = cats
    .map(
      (cat) => `
      <button 
        class="ss-badge ${state.selectedTechCategory === cat ? "ss-badge-brand font-semibold" : "ss-badge-neutral"} px-3 py-1 cursor-pointer transition"
        onclick="selectTechCategory('${cat}')"
      >
        ${cat === "ALL" ? "All Categories" : escapeHtml(cat)}
      </button>
    `
    )
    .join("");
}

function selectTechCategory(cat) {
  state.selectedTechCategory = cat;
  renderTechnologyCategoryTabs();
  renderTechnologyCards();
}

function renderTechnologyCards() {
  const grid = document.getElementById("tech-catalog-grid");
  const searchInput = document.getElementById("tech-search-input");
  const query = searchInput ? searchInput.value.toLowerCase().trim() : "";

  if (!grid) return;

  let allTechs = [];
  state.technologies.forEach((group) => {
    if (state.selectedTechCategory === "ALL" || state.selectedTechCategory === group.category) {
      allTechs.push(...group.technologies);
    }
  });

  if (query) {
    allTechs = allTechs.filter((t) => t.name.toLowerCase().includes(query) || (t.category && t.category.toLowerCase().includes(query)));
  }

  if (allTechs.length === 0) {
    grid.innerHTML = `
      <div class="col-span-3 text-center py-12 text-[#6b7280]">
        No technologies found matching criteria.
      </div>
    `;
    return;
  }

  grid.innerHTML = allTechs
    .map((t) => {
      const confPercent = Math.round((t.confidence || 0.9) * 100);
      return `
        <div class="ss-card p-4 space-y-2">
          <div class="flex items-start justify-between">
            <div>
              <div class="font-bold text-sm text-[#111318]">${escapeHtml(t.name)}</div>
              <div class="text-[11px] text-[#6b7280]">${escapeHtml(t.category || "General")}</div>
            </div>
            <span class="ss-badge ss-badge-brand text-[10px] font-mono">${confPercent}% conf</span>
          </div>

          <div class="pt-2 border-t border-[#f4f4f5] flex items-center justify-between text-xs text-[#6b7280]">
            <span>Detected across</span>
            <span class="font-semibold text-[#111318]">${t.sites_count || 1} company profile(s)</span>
          </div>
        </div>
      `;
    })
    .join("");
}

// ============================================================================
// VIEW 4: EXTRACTION HISTORY CONTROLLER
// ============================================================================

function initHistoryView() {
  const filter = document.getElementById("history-status-filter");
  if (filter) {
    filter.addEventListener("change", (e) => {
      state.history.status = e.target.value;
      loadHistory();
    });
  }

  const refreshBtn = document.getElementById("btn-refresh-history");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => loadHistory());
  }
}

async function loadHistory() {
  const tbody = document.getElementById("history-tbody");
  if (tbody) {
    tbody.innerHTML = `
      <tr>
        <td colspan="8" class="ss-table-td text-center py-8 text-[#6b7280]">
          <span class="ss-dot ss-dot-brand ss-pulse-brand"></span> Loading history log...
        </td>
      </tr>
    `;
  }

  try {
    let url = `/api/enrichments?page=${state.history.page}&page_size=${state.history.pageSize}`;
    if (state.history.status && state.history.status !== "ALL") {
      url += `&status=${encodeURIComponent(state.history.status)}`;
    }

    const res = await fetch(url);
    if (!res.ok) throw new Error("Failed to load history");
    const data = await res.json();
    state.history.items = data.items || [];
    state.history.total = data.total || 0;

    renderHistoryTable();
  } catch (err) {
    console.error("History load error:", err);
  }
}

function renderHistoryTable() {
  const tbody = document.getElementById("history-tbody");
  if (!tbody) return;

  if (state.history.items.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="8" class="ss-table-td text-center py-8 text-[#6b7280]">
          No extraction jobs recorded in history.
        </td>
      </tr>
    `;
    return;
  }

  tbody.innerHTML = state.history.items
    .map((j) => {
      const company = escapeHtml(j.company_name || j.target_url || "Target Website");
      const duration = j.duration_seconds ? `${j.duration_seconds}s` : "-";
      const statusBadge = getStatusBadge(j.status);
      const time = j.created_at ? formatTimeAgo(j.created_at) : "-";

      return `
        <tr class="ss-table-tr">
          <td class="ss-table-td font-mono text-xs text-[#6b7280]">${j.id.slice(0, 8)}...</td>
          <td class="ss-table-td font-semibold text-[#111318]">${company}</td>
          <td class="ss-table-td"><span class="ss-badge ss-badge-neutral text-[11px]">Scrapling 0.5.1</span></td>
          <td class="ss-table-td">${statusBadge}</td>
          <td class="ss-table-td font-mono text-xs">${duration}</td>
          <td class="ss-table-td font-mono text-xs">${j.pages_crawled || 1} page(s)</td>
          <td class="ss-table-td text-xs text-[#6b7280]">${time}</td>
          <td class="ss-table-td text-right">
            ${
              j.exhibitor_id
                ? `<button onclick="openDossier('${j.exhibitor_id}')" class="ss-btn-secondary ss-btn-sm">View Dossier</button>`
                : `<span class="text-[#9ca3af] text-xs">-</span>`
            }
          </td>
        </tr>
      `;
    })
    .join("");
}

// ============================================================================
// VIEW 5: SAVED RECIPES CONTROLLER
// ============================================================================

function initRecipes() {}

async function loadRecipes() {
  const grid = document.getElementById("recipes-grid");
  if (grid) {
    grid.innerHTML = `
      <div class="col-span-3 text-center py-12 text-[#6b7280]">
        <span class="ss-dot ss-dot-brand ss-pulse-brand"></span> Loading extraction recipes...
      </div>
    `;
  }

  try {
    const res = await fetch("/api/recipes");
    if (!res.ok) throw new Error("Failed to load recipes");
    state.recipes = await res.json();

    renderRecipes();
  } catch (err) {
    console.error("Recipes load error:", err);
  }
}

function renderRecipes() {
  const grid = document.getElementById("recipes-grid");
  if (!grid) return;

  grid.innerHTML = state.recipes
    .map(
      (r) => `
      <div class="ss-card p-5 flex flex-col justify-between space-y-4">
        <div class="space-y-2">
          <div class="flex items-center justify-between">
            <span class="ss-badge ss-badge-brand text-[10px] uppercase font-mono">${escapeHtml(r.category)}</span>
            <span class="text-xs text-[#6b7280] font-mono">${(r.selectors || []).length} field(s)</span>
          </div>
          <h3 class="font-bold text-base text-[#111318]">${escapeHtml(r.name)}</h3>
          <p class="text-xs text-[#6b7280] leading-relaxed">${escapeHtml(r.description)}</p>
        </div>

        <div class="pt-3 border-t border-[#f4f4f5] flex items-center justify-between">
          <span class="text-[11px] text-[#6b7280] font-mono truncate max-w-[180px]">${escapeHtml(r.sample_url || "")}</span>
          <button onclick="runRecipe('${r.id}')" class="ss-btn-primary ss-btn-sm">
            Run Recipe
          </button>
        </div>
      </div>
    `
    )
    .join("");
}

function runRecipe(recipeId) {
  const recipe = state.recipes.find((r) => r.id === recipeId);
  if (!recipe) return;

  switchView("intelligence");
  showToast(`Recipe "${recipe.name}" selected! Run enrichment on target exhibitors.`, "info");
}

// ============================================================================
// VIEW 6: EXPORTS CONTROLLER
// ============================================================================

function initExports() {
  document.querySelectorAll(".export-format-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".export-format-btn").forEach((b) => {
        b.classList.remove("border-[#3f68dd]", "bg-[#eff4fe]/40", "text-[#3f68dd]");
        b.classList.add("border-[#e5e7eb]", "text-[#2a2f38]");
      });
      btn.classList.remove("border-[#e5e7eb]", "text-[#2a2f38]");
      btn.classList.add("border-[#3f68dd]", "bg-[#eff4fe]/40", "text-[#3f68dd]");
      state.exportFormat = btn.getAttribute("data-format") || "json";
    });
  });

  const exportBtn = document.getElementById("btn-trigger-export");
  if (exportBtn) {
    exportBtn.addEventListener("click", () => {
      const datasetRadio = document.querySelector('input[name="export-dataset"]:checked');
      const dataset = datasetRadio ? datasetRadio.value : "all";
      const fmt = state.exportFormat === "json" ? "json" : "csv";

      showToast(`Streaming full ${dataset} dataset in ${fmt.toUpperCase()}...`, "info");

      const params = new URLSearchParams({ format: fmt, dataset });
      if (state.selectedScrapeJobId) params.set("scrape_job_id", state.selectedScrapeJobId);
      if (state.exhibitors && state.exhibitors.status) params.set("status", state.exhibitors.status);
      if (state.exhibitors && state.exhibitors.search) params.set("search", state.exhibitors.search);

      const link = document.createElement("a");
      link.href = `/api/exports?${params.toString()}`;
      link.download = `agent2_${dataset}_export.${fmt}`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      showToast(`Export download started (${fmt.toUpperCase()})`, "success");
    });
  }
}

// ============================================================================
// SLIDE-OVER DOSSIER DRAWER CONTROLLER
// ============================================================================

function initDossierDrawer() {
  const closeBtn = document.getElementById("btn-close-dossier");
  const backdrop = document.getElementById("dossier-backdrop");

  if (closeBtn) closeBtn.addEventListener("click", closeDossier);
  if (backdrop) backdrop.addEventListener("click", closeDossier);

  document.querySelectorAll(".dossier-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      const tabName = tab.getAttribute("data-tab");
      selectDossierTab(tabName);
    });
  });

  // Quick Copy Buttons
  const copyPhoneBtn = document.getElementById("btn-copy-quick-phone");
  const copyEmailBtn = document.getElementById("btn-copy-quick-email");
  if (copyPhoneBtn) {
    copyPhoneBtn.addEventListener("click", () => {
      const text = document.getElementById("dossier-quick-phone")?.textContent;
      if (text && text !== "None") {
        navigator.clipboard.writeText(text);
        showToast("Phone number copied!", "success");
      }
    });
  }
  if (copyEmailBtn) {
    copyEmailBtn.addEventListener("click", () => {
      const text = document.getElementById("dossier-quick-email")?.textContent;
      if (text && text !== "None") {
        navigator.clipboard.writeText(text);
        showToast("Email address copied!", "success");
      }
    });
  }
}

async function openDossier(exhibitorId) {
  const drawer = document.getElementById("dossier-drawer");
  const backdrop = document.getElementById("dossier-backdrop");

  if (backdrop) {
    backdrop.classList.remove("hidden");
    setTimeout(() => backdrop.classList.remove("opacity-0"), 10);
  }
  if (drawer) {
    drawer.classList.remove("translate-x-full");
  }

  selectDossierTab("overview");
  setDossierLoading();

  // Check if we know this company name from memory
  const localItem = (state.exhibitors.items || []).find((e) => e.id === exhibitorId) ||
                    (state.metrics?.recent_activity || []).find((j) => j.exhibitor_id === exhibitorId);
  if (localItem && localItem.company_name) {
    const nameEl = document.getElementById("dossier-company-name");
    if (nameEl) nameEl.textContent = localItem.company_name;
  }

  try {
    const res = await fetch(`/api/exhibitors/${exhibitorId}/profile`);
    if (!res.ok) {
      // Fallback: fetch exhibitor trade show record
      const exRes = await fetch(`/api/exhibitors/${exhibitorId}`);
      if (exRes.ok) {
        const exData = await exRes.json();
        const fallbackProfile = {
          id: exhibitorId,
          exhibitor_id: exhibitorId,
          company_name: exData.company_name,
          final_website_url: exData.website,
          source_website: exData.website,
          source_category: Array.isArray(exData.category) ? exData.category.join(", ") : exData.category,
          source_address: exData.address,
          source_city: exData.city,
          source_country: exData.country,
          source_booth: exData.booth,
          source_hall: exData.hall,
          source_phone: exData.phone,
          source_email: exData.email,
          source_description: exData.description,
          completeness_score: 0.65,
          confidence_score: 0.80,
          technologies: [],
          contacts: [],
          locations: [],
          products: [],
          crawled_pages: [],
        };
        state.selectedProfile = fallbackProfile;
        renderDossier(fallbackProfile);
        return;
      }
      throw new Error(`Profile not found (${res.status})`);
    }
    const profile = await res.json();
    state.selectedProfile = profile;
    renderDossier(profile);
  } catch (err) {
    console.error("Dossier open error:", err);
    showToast(`Error opening profile: ${err.message}`, "error");
    const nameEl = document.getElementById("dossier-company-name");
    const linkEl = document.getElementById("dossier-website-link");
    if (nameEl) nameEl.textContent = localItem?.company_name || "Exhibitor Profile";
    if (linkEl) linkEl.querySelector("span").textContent = "Enrichment not yet completed";
  }
}

function closeDossier() {
  const drawer = document.getElementById("dossier-drawer");
  const backdrop = document.getElementById("dossier-backdrop");

  if (drawer) drawer.classList.add("translate-x-full");
  if (backdrop) {
    backdrop.classList.add("opacity-0");
    setTimeout(() => backdrop.classList.add("hidden"), 200);
  }
}

function selectDossierTab(tabName) {
  state.activeDossierTab = tabName;

  document.querySelectorAll(".dossier-tab").forEach((tab) => {
    if (tab.getAttribute("data-tab") === tabName) {
      tab.classList.add("border-[#3f68dd]", "text-[#3f68dd]");
      tab.classList.remove("border-transparent", "text-[#6b7280]");
    } else {
      tab.classList.remove("border-[#3f68dd]", "text-[#3f68dd]");
      tab.classList.add("border-transparent", "text-[#6b7280]");
    }
  });

  document.querySelectorAll(".dossier-panel").forEach((panel) => {
    if (panel.id === `dossier-panel-${tabName}`) {
      panel.classList.remove("hidden");
    } else {
      panel.classList.add("hidden");
    }
  });
}

function setDossierLoading() {
  const nameEl = document.getElementById("dossier-company-name");
  const linkEl = document.getElementById("dossier-website-link");
  if (nameEl) nameEl.textContent = "Loading Profile...";
  if (linkEl) linkEl.querySelector("span").textContent = "Fetching intelligence data...";
}

function renderDossier(profile) {
  const nameEl = document.getElementById("dossier-company-name");
  const linkEl = document.getElementById("dossier-website-link");
  const compBadge = document.getElementById("dossier-completeness-badge");
  const statusPill = document.getElementById("dossier-status-pill");

  if (nameEl) nameEl.textContent = profile.company_name;
  if (linkEl) {
    const web = profile.final_website_url || profile.source_website || profile.canonical_origin || "#";
    linkEl.href = web;
    linkEl.querySelector("span").textContent = web;
  }
  if (compBadge) {
    const compScore = Math.round((profile.completeness_score || 0.8) * 100);
    compBadge.textContent = `${compScore}%`;
  }
  if (statusPill) {
    const isEnriched = (profile.technologies && profile.technologies.length > 0) || (profile.contacts && profile.contacts.length > 0);
    statusPill.textContent = isEnriched ? "Enriched & Verified" : "Trade Show Record";
    statusPill.className = isEnriched ? "ss-badge ss-badge-success text-[10px] py-0 px-1.5" : "ss-badge ss-badge-neutral text-[10px] py-0 px-1.5";
  }

  // Highlights Bar
  const boothEl = document.getElementById("dossier-booth");
  const catEl = document.getElementById("dossier-category");
  const cityEl = document.getElementById("dossier-city-country");

  if (boothEl) {
    const b = [profile.source_hall, profile.source_booth].filter(Boolean).join(" - ");
    boothEl.textContent = b || "Trade Show Floor";
  }
  if (catEl) {
    catEl.textContent = profile.source_category || "Exhibitor";
  }
  if (cityEl) {
    const loc = [profile.source_city, profile.source_state, profile.source_country].filter(Boolean).join(", ");
    cityEl.textContent = loc || "India";
  }

  // Defensive frontend safeguard: deduplicate any residual contact duplicates without altering distinct values
  function canonicalContactDisplayKey(c) {
    const t = String(c.contact_type || "").toUpperCase();
    let v = String(c.raw_value || "").trim();
    if (t === "EMAIL") {
      try { v = decodeURIComponent(v); } catch (_) {}
      return `EMAIL:${v.trim().toLowerCase()}`;
    }
    if (t === "PHONE") {
      try { v = decodeURIComponent(v); } catch (_) {}
      const digits = v.replace(/\D/g, "");
      return `PHONE:${digits || v.toLowerCase()}`;
    }
    if (t === "SOCIAL") {
      return `SOCIAL:${v.replace(/\/+$/, "").toLowerCase()}`;
    }
    return `${t}:${v.toLowerCase()}`;
  }

  const dedupedContacts = [];
  const seenContactKeys = new Set();
  for (const c of (profile.contacts || [])) {
    if (!c || !c.raw_value) continue;
    const ck = canonicalContactDisplayKey(c);
    if (!seenContactKeys.has(ck)) {
      seenContactKeys.add(ck);
      dedupedContacts.push(c);
    }
  }

  // Verified Contacts Quick Box
  const quickPhoneEl = document.getElementById("dossier-quick-phone");
  const quickEmailEl = document.getElementById("dossier-quick-email");

  const phones = dedupedContacts.filter((c) => c.contact_type === "PHONE");
  const emails = dedupedContacts.filter((c) => c.contact_type === "EMAIL");

  const primaryPhone = phones.length > 0 ? phones[0].raw_value : profile.source_phone || "None";
  const primaryEmail = emails.length > 0 ? emails[0].raw_value : profile.source_email || "None";

  if (quickPhoneEl) quickPhoneEl.textContent = primaryPhone;
  if (quickEmailEl) quickEmailEl.textContent = primaryEmail;

  // Tech Quick-Pills on Overview Tab
  const quickTechContainer = document.getElementById("dossier-quick-tech-pills");
  const quickTechCount = document.getElementById("dossier-quick-tech-count");
  const techs = profile.technologies || [];

  if (quickTechCount) quickTechCount.textContent = `${techs.length} detected`;
  if (quickTechContainer) {
    if (techs.length === 0) {
      quickTechContainer.innerHTML = `<span class="text-xs text-[#9ca3af]">No technologies detected yet.</span>`;
    } else {
      quickTechContainer.innerHTML = techs
        .map(
          (t) => `
          <span class="ss-badge ss-badge-brand text-xs py-0.5 px-2.5">
            <strong>${escapeHtml(t.name)}</strong>
            <span class="text-[10px] text-[#6b7280] font-mono ml-1">(${escapeHtml(t.category || "General")})</span>
          </span>
        `
        )
        .join("");
    }
  }

  // Summary / Description
  const sumEl = document.getElementById("dossier-summary");
  if (sumEl) {
    const bo = profile.business_overview || {};
    const text = bo.summary_250 || bo.summary_1000 || profile.source_description || `${profile.company_name} is a registered exhibitor.`;
    sumEl.textContent = text;

    // Render deduplicated industry badges (Primary vs Secondary)
    const existingIndEl = document.getElementById("dossier-industries-badges");
    if (existingIndEl) existingIndEl.remove();
    const rawIndustries = Array.isArray(profile.industries) ? profile.industries : [];
    const seenInd = new Set();
    const uniqueIndustries = [];
    for (const ind of rawIndustries) {
      const name = (ind && (ind.vertical_name || ind.name || "")).trim();
      if (!name || seenInd.has(name.toLowerCase())) continue;
      seenInd.add(name.toLowerCase());
      uniqueIndustries.push(ind);
    }
    if (uniqueIndustries.length > 0 && sumEl.parentElement) {
      const indWrap = document.createElement("div");
      indWrap.id = "dossier-industries-badges";
      indWrap.className = "flex flex-wrap gap-1.5 mt-2";
      indWrap.innerHTML = uniqueIndustries
        .map((ind) => {
          const name = escapeHtml((ind.vertical_name || ind.name || "").trim());
          const isPrimary = Boolean(ind.is_primary || String(ind.classification_type || "").toUpperCase() === "PRIMARY");
          const cls = isPrimary ? "ss-badge ss-badge-brand text-[10px]" : "ss-badge ss-badge-neutral text-[10px]";
          const label = isPrimary ? "Primary" : "Secondary";
          return `<span class="${cls}" title="${label} Industry">${name} (${label})</span>`;
        })
        .join("");
      sumEl.parentElement.appendChild(indWrap);
    }
  }

  // Address
  const addrEl = document.getElementById("dossier-quick-address");
  if (addrEl) {
    const locs = profile.locations || [];
    if (locs.length > 0) {
      addrEl.textContent = locs[0].raw_address;
    } else {
      addrEl.textContent = profile.source_address || "Not declared";
    }
  }

  // System & Crawl Provenance
  const pubEl = document.getElementById("dossier-published-date");
  const srvEl = document.getElementById("dossier-server-sig");
  if (pubEl) pubEl.textContent = profile.website_published_date || "Not declared";
  if (srvEl) {
    const baseSig = profile.server_signature || "Standard Web Infrastructure";
    const badges = [];
    if (profile.extraction_source === "playwright_fallback") {
      const dur = profile.rendering_duration_ms ? ` (${profile.rendering_duration_ms}ms)` : "";
      badges.push(`<span class="ss-badge ss-badge-info text-[10px] ml-1">Playwright Fallback${dur}</span>`);
    } else if (profile.fallback_triggered && !profile.fallback_succeeded) {
      badges.push(`<span class="ss-badge ss-badge-danger text-[10px] ml-1" title="${escapeHtml(profile.fallback_error || "")}">Playwright Failed (HTTP Kept)</span>`);
    } else {
      badges.push(`<span class="ss-badge ss-badge-neutral text-[10px] ml-1">HTTP</span>`);
    }
    if (profile.js_rendering_suspected) {
      badges.push(`<span class="ss-badge ss-badge-warning text-[10px] ml-1">JS Rendering Suspected</span>`);
    }
    srvEl.innerHTML = `${escapeHtml(baseSig)} ${badges.join(" ")}`;
  }

  // Data Quality & Freshness Card (Fix 1)
  const dqCard = document.getElementById("dossier-data-quality-card");
  if (dqCard) {
    const dq = profile.data_quality && typeof profile.data_quality === "object" ? profile.data_quality : null;
    const fieldStates = dq && dq.field_states && typeof dq.field_states === "object" ? dq.field_states : null;
    const compPct = Math.round((Number(profile.completeness_score) || 0) * 100);
    const confPct = Math.round((Number(profile.confidence_score) || 0) * 100);
    const lastCrawled = dq && dq.last_crawled_at ? String(dq.last_crawled_at) : "Not available";
    const overallStatus = dq && (dq.profile_status || dq.overall_status) ? String(dq.profile_status || dq.overall_status).toUpperCase() : "Not available";
    const reviewReasons = Array.isArray(profile.manual_review_reasons) ? profile.manual_review_reasons.filter(Boolean) : [];
    const techIssues = Array.isArray(profile.technical_issues) ? profile.technical_issues.filter(Boolean) : [];

    const stateEntries = fieldStates ? Object.entries(fieldStates) : [];
    const stateBadgesHtml = stateEntries.length
      ? stateEntries
          .map(([fieldName, meta]) => {
            const st = String((meta && meta.status) || "MISSING").toUpperCase();
            let bCls = "ss-badge-neutral";
            if (st === "VERIFIED") bCls = "ss-badge-success";
            else if (st === "SOURCE_ONLY") bCls = "ss-badge-info";
            else if (st === "PARTIAL" || st === "CARRIED_FORWARD" || st === "STALE" || st === "UNVERIFIED") bCls = "ss-badge-warning";
            else if (st === "UNAVAILABLE") bCls = "ss-badge-danger";
            const prov = meta && meta.provenance ? ` (${meta.provenance})` : "";
            return `<span class="ss-badge ${bCls} text-[10px]" title="${escapeHtml(((meta && meta.reason) || st) + prov)}">${escapeHtml(fieldName)}: ${escapeHtml(st)}</span>`;
          })
          .join("")
      : `<span class="text-[11px] text-[#9ca3af]">Field-level quality states not available.</span>`;

    const reviewHtml = reviewReasons.length
      ? `<div class="text-[11px] text-[#92400e] bg-[#fef3c7] border border-[#fde68a] rounded px-2.5 py-1.5">Manual Review Reasons: ${escapeHtml(reviewReasons.join(", "))}</div>`
      : `<div class="text-[11px] text-[#6b7280]">No manual review reasons recorded.</div>`;

    const techHtml = techIssues.length
      ? `<div class="text-[11px] text-[#991b1b] bg-[#fee2e2] border border-[#fecaca] rounded px-2.5 py-1.5">Technical Issues: ${escapeHtml(techIssues.map((i) => {
          if (typeof i === "string") return i;
          if (!i || typeof i !== "object") return "ISSUE";
          const code = i.code || i.error_code || i.stage || "ISSUE";
          return i.description ? `${code} — ${i.description}` : String(code);
        }).join("; "))}</div>`
      : `<div class="text-[11px] text-[#6b7280]">No technical issues recorded.</div>`;

    dqCard.innerHTML = `
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-[11px] font-semibold uppercase tracking-wider text-[#111318]">Data Quality &amp; Freshness</span>
        <div class="flex flex-wrap items-center gap-1.5 text-[11px] font-mono">
          <span class="ss-badge ss-badge-neutral text-[10px]">Status: ${escapeHtml(overallStatus)}</span>
          <span class="ss-badge ss-badge-brand text-[10px]">Completeness: ${compPct}%</span>
          <span class="ss-badge ss-badge-neutral text-[10px]">Confidence: ${confPct}%</span>
        </div>
      </div>
      <div class="text-[11px] text-[#6b7280] font-mono">Last Successful Crawl: ${escapeHtml(lastCrawled)}</div>
      <div class="flex flex-wrap gap-1.5">${stateBadgesHtml}</div>
      ${reviewHtml}
      ${techHtml}
    `;
  }

  // Website Date Intelligence Card
  const dateCard = document.getElementById("dossier-date-intelligence-card");
  if (dateCard) {
    const di = profile.date_intelligence && typeof profile.date_intelligence === "object" ? profile.date_intelligence : {};
    const pubVal = di.website_published_date || profile.website_published_date || "Not declared";
    const modVal = di.website_modified_date || profile.website_modified_date || "Not declared";
    const copyYr = di.copyright_year || profile.copyright_year || "Not found";
    const copyNotice = di.copyright_notice || profile.copyright_notice || "Not found";
    const dateRecords = Array.isArray(di.records) ? di.records : [];
    const dateConflicts = Array.isArray(di.conflicts) ? di.conflicts : [];
    const hasCrawledPages = Array.isArray(profile.crawled_pages) && profile.crawled_pages.length > 0;

    const evidenceHtml = dateRecords.length
      ? `<div class="space-y-1.5 max-h-56 overflow-y-auto">${dateRecords
          .map((r) => {
            const ver = String(r.verification_status || "UNPARSEABLE").toUpperCase();
            let vCls = "ss-badge-neutral";
            if (ver === "VERIFIED") vCls = "ss-badge-success";
            else if (ver === "PARTIAL") vCls = "ss-badge-info";
            else if (ver === "AMBIGUOUS" || ver === "UNPARSEABLE" || ver === "INVALID") vCls = "ss-badge-warning";
            const normLabel = r.normalized_value ? r.normalized_value : (ver === "AMBIGUOUS" ? "Conflicting / Ambiguous" : "Unparseable");
            const confLabel = typeof r.confidence === "number" ? `${Math.round(r.confidence * 100)}%` : "--";
            return `
              <div class="p-2 rounded border border-[#e5e7eb] bg-white text-[11px] space-y-1">
                <div class="flex flex-wrap items-center justify-between gap-1.5">
                  <span class="font-semibold text-[#111318]">${escapeHtml(r.date_type || "DATE")}</span>
                  <div class="flex items-center gap-1">
                    <span class="ss-badge ss-badge-neutral text-[10px]">${escapeHtml(r.source_type || "UNKNOWN")}</span>
                    <span class="ss-badge ${vCls} text-[10px]">${escapeHtml(ver)} (${confLabel})</span>
                  </div>
                </div>
                <div class="font-mono text-[#2a2f38] break-all">Raw: ${escapeHtml(r.raw_value || "--")} | Normalized: ${escapeHtml(normLabel)}</div>
                ${r.source_url ? `<div class="text-[10px] text-[#6b7280] font-mono truncate">${escapeHtml(r.source_url)}</div>` : ""}
              </div>
            `;
          })
          .join("")}</div>`
      : `<div class="text-[11px] text-[#6b7280]">${hasCrawledPages ? "Not found on inspected pages." : "Not inspected (no crawled pages recorded)."}</div>`;

    const conflictsHtml = dateConflicts.length
      ? `<div class="space-y-1.5">${dateConflicts
          .map(
            (c) => `
              <div class="p-2 rounded border border-[#fde68a] bg-[#fef3c7] text-[11px] text-[#92400e] space-y-1">
                <div class="font-semibold">Conflicting evidence for ${escapeHtml(c.field || "date")} — Selected: ${escapeHtml(c.selected_value || "--")} (${escapeHtml(c.selected_source_type || "--")})</div>
                <div class="text-[10px]">${escapeHtml(c.selection_reason || "")}</div>
                <div class="font-mono text-[10px] break-all">${(c.candidates || []).map((cand) => `${escapeHtml(cand.source_type)}: ${escapeHtml(cand.raw_value)}`).join(" | ")}</div>
              </div>
            `
          )
          .join("")}</div>`
      : `<div class="text-[11px] text-[#6b7280]">No conflicting date evidence.</div>`;

    dateCard.innerHTML = `
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-[11px] font-semibold uppercase tracking-wider text-[#111318]">Website Date Intelligence</span>
        <span class="ss-badge ss-badge-neutral text-[10px] font-mono">${dateRecords.length} record(s)</span>
      </div>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px]">
        <div class="p-2 rounded border border-[#e5e7eb] bg-white">
          <div class="text-[10px] text-[#6b7280] uppercase">Website Published Date</div>
          <div class="font-mono text-[#111318] break-all mt-0.5">${escapeHtml(String(pubVal))}</div>
        </div>
        <div class="p-2 rounded border border-[#e5e7eb] bg-white">
          <div class="text-[10px] text-[#6b7280] uppercase">Website Modified Date</div>
          <div class="font-mono text-[#111318] break-all mt-0.5">${escapeHtml(String(modVal))}</div>
        </div>
        <div class="p-2 rounded border border-[#e5e7eb] bg-white">
          <div class="text-[10px] text-[#6b7280] uppercase">Copyright Year</div>
          <div class="font-mono text-[#111318] mt-0.5">${escapeHtml(String(copyYr))}</div>
        </div>
        <div class="p-2 rounded border border-[#e5e7eb] bg-white">
          <div class="text-[10px] text-[#6b7280] uppercase">Copyright Notice</div>
          <div class="text-[#111318] break-words mt-0.5">${escapeHtml(String(copyNotice))}</div>
        </div>
      </div>
      <div class="space-y-1">
        <div class="text-[10px] font-semibold uppercase tracking-wider text-[#6b7280]">Date Evidence</div>
        ${evidenceHtml}
      </div>
      <div class="space-y-1">
        <div class="text-[10px] font-semibold uppercase tracking-wider text-[#6b7280]">Date Conflicts</div>
        ${conflictsHtml}
      </div>
    `;
  }

  // Universal Company Evidence & Capabilities Card
  const evCard = document.getElementById("dossier-company-evidence-card");
  if (evCard) {
    const ce = profile.company_evidence && typeof profile.company_evidence === "object" ? profile.company_evidence : null;
    if (!ce) {
      evCard.innerHTML = `<div class="text-[11px] text-[#6b7280]">Structured multi-page evidence not yet recorded for this profile.</div>`;
    } else {
      const renderChips = (items, cls = "ss-badge-neutral") => {
        const arr = Array.isArray(items) ? items : [];
        if (!arr.length) return `<span class="text-[11px] text-[#9ca3af]">Not declared</span>`;
        const seen = new Set();
        return arr
          .filter((x) => {
            const k = String((x && x.value) || "").toLowerCase();
            if (!k || seen.has(k)) return false;
            seen.add(k);
            return true;
          })
          .slice(0, 12)
          .map((x) => `<span class="ss-badge ${cls} text-[10px]" title="${escapeHtml((x.evidence_excerpt || "") + (x.source_url ? " [" + x.source_url + "]" : ""))}">${escapeHtml(x.value)}</span>`)
          .join("");
      };
      const histItems = Array.isArray(ce.history_evidence) ? ce.history_evidence : [];
      const bmItems = Array.isArray(ce.business_model_evidence) ? ce.business_model_evidence : [];
      const certItems = Array.isArray(ce.certification_evidence) ? ce.certification_evidence : [];
      const mfgItems = Array.isArray(ce.manufacturing_evidence) ? ce.manufacturing_evidence : [];
      const facItems = Array.isArray(ce.facility_evidence) ? ce.facility_evidence : [];
      const mktItems = Array.isArray(ce.market_evidence) ? ce.market_evidence : [];
      const missingCats = Array.isArray(ce.missing_categories) ? ce.missing_categories : [];
      const evConflicts = Array.isArray(ce.conflicts) ? ce.conflicts : [];
      const totalEv = histItems.length + bmItems.length + certItems.length + mfgItems.length + facItems.length + mktItems.length;

      evCard.innerHTML = `
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span class="text-[11px] font-semibold uppercase tracking-wider text-[#111318]">Structured Company Evidence</span>
          <span class="ss-badge ss-badge-neutral text-[10px] font-mono">${totalEv} signal(s)</span>
        </div>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px]">
          <div class="p-2 rounded border border-[#e5e7eb] bg-white space-y-1">
            <div class="text-[10px] text-[#6b7280] uppercase">Company History</div>
            <div class="flex flex-wrap gap-1">${renderChips(histItems, "ss-badge-info")}</div>
          </div>
          <div class="p-2 rounded border border-[#e5e7eb] bg-white space-y-1">
            <div class="text-[10px] text-[#6b7280] uppercase">Explicit Business Model</div>
            <div class="flex flex-wrap gap-1">${renderChips(bmItems, "ss-badge-brand")}</div>
          </div>
          <div class="p-2 rounded border border-[#e5e7eb] bg-white space-y-1">
            <div class="text-[10px] text-[#6b7280] uppercase">Certifications &amp; Standards</div>
            <div class="flex flex-wrap gap-1">${renderChips(certItems, "ss-badge-success")}</div>
          </div>
          <div class="p-2 rounded border border-[#e5e7eb] bg-white space-y-1">
            <div class="text-[10px] text-[#6b7280] uppercase">Markets &amp; Reach</div>
            <div class="flex flex-wrap gap-1">${renderChips(mktItems, "ss-badge-neutral")}</div>
          </div>
        </div>
        ${(mfgItems.length || facItems.length) ? `
          <div class="p-2 rounded border border-[#e5e7eb] bg-white space-y-1 text-[11px]">
            <div class="text-[10px] text-[#6b7280] uppercase">Manufacturing &amp; Facilities</div>
            <ul class="list-disc pl-4 space-y-0.5 text-[#374151]">
              ${[...mfgItems, ...facItems].slice(0, 4).map((x) => `<li>${escapeHtml(x.value)} <span class="text-[10px] font-mono text-[#6b7280]">(${escapeHtml(x.source_url || "")})</span></li>`).join("")}
            </ul>
          </div>
        ` : ""}
        ${evConflicts.length ? `<div class="text-[11px] text-[#92400e] bg-[#fef3c7] border border-[#fde68a] rounded px-2.5 py-1.5">Conflicting Evidence: ${escapeHtml(evConflicts.map((c) => c.reason || c.fact_category).join(", "))}</div>` : ""}
        ${missingCats.length ? `<div class="text-[10px] text-[#6b7280] font-mono">Missing categories: ${escapeHtml(missingCats.join(", "))}</div>` : ""}
      `;
    }
  }

  // Update tab counts
  const techCountEl = document.getElementById("dossier-tab-tech-count");
  const contactsCountEl = document.getElementById("dossier-tab-contacts-count");
  const locCountEl = document.getElementById("dossier-tab-locations-count");
  const offCountEl = document.getElementById("dossier-tab-offerings-count");

  if (techCountEl) techCountEl.textContent = techs.length;
  if (contactsCountEl) contactsCountEl.textContent = dedupedContacts.length;
  if (locCountEl) locCountEl.textContent = (profile.locations || []).length;
  if (offCountEl) offCountEl.textContent = (profile.products || []).length;

  // Sub-tab 2: Tech Stack
  const techContainer = document.getElementById("dossier-tech-container");
  if (techContainer) {
    if (techs.length === 0) {
      techContainer.innerHTML = `<div class="text-xs text-[#9ca3af] py-6 text-center">No technologies detected yet.</div>`;
    } else {
      techContainer.innerHTML = techs
        .map(
          (t) => `
          <div class="p-3 rounded-lg border border-[#e5e7eb] flex items-center justify-between">
            <div>
              <div class="text-xs font-bold text-[#111318]">${escapeHtml(t.name)}</div>
              <div class="text-[11px] text-[#6b7280]">${escapeHtml(t.category || "General")}</div>
              ${t.evidence_source_url ? `<div class="text-[10px] text-[#9ca3af] font-mono mt-1 truncate max-w-sm">${escapeHtml(t.evidence_source_url)}</div>` : ""}
            </div>
            <span class="ss-badge ss-badge-brand text-[10px] font-mono">${Math.round((t.confidence_score || 0.9) * 100)}% conf</span>
          </div>
        `
        )
        .join("");
    }
  }

  // Sub-tab 3: Contacts
  const contactsContainer = document.getElementById("dossier-contacts-container");
  if (contactsContainer) {
    const contacts = dedupedContacts;
    const people = Array.isArray(profile.people) ? profile.people : [];
    if (contacts.length === 0 && people.length === 0) {
      contactsContainer.innerHTML = `<div class="text-xs text-[#9ca3af] py-6 text-center">No contacts extracted.</div>`;
    } else {
      const contactsHtml = contacts
        .map(
          (c) => `
          <div class="p-3 rounded-lg border border-[#e5e7eb] flex items-center justify-between">
            <div>
              <div class="flex items-center gap-1.5">
                <span class="text-[10px] font-semibold text-[#6b7280] uppercase tracking-wider">${escapeHtml(c.contact_type)}</span>
                ${c.sub_type ? `<span class="ss-badge ss-badge-neutral text-[10px]">${escapeHtml(c.sub_type)}</span>` : ""}
              </div>
              <div class="text-xs font-mono font-medium text-[#111318] mt-0.5">${escapeHtml(c.raw_value)}</div>
            </div>
            <button onclick="navigator.clipboard.writeText('${escapeHtml(c.raw_value)}'); showToast('Copied to clipboard!', 'success')" class="ss-btn-secondary ss-btn-sm">
              Copy
            </button>
          </div>
        `
        )
        .join("");

      const seniorityGroups = [
        { key: "founder_owner", label: "Founders & Owners" },
        { key: "board_governance", label: "Board & Governance" },
        { key: "executive_leadership", label: "Executive Leadership" },
        { key: "senior_management", label: "Senior Management" },
        { key: "other", label: "Other Identified People" },
      ];
      const classifyGroup = (p) => {
        const lvl = (p.seniority_level || "").toLowerCase();
        const rc = (p.role_category || "").toLowerCase();
        if (lvl.includes("founder") || lvl.includes("owner") || rc === "founder" || rc === "owner") return "founder_owner";
        if (lvl.includes("board") || lvl.includes("chairperson") || rc === "board") return "board_governance";
        if (lvl.includes("ceo") || lvl.includes("c-suite") || rc === "executive") return "executive_leadership";
        if (lvl.includes("vice president") || lvl.includes("director") || lvl.includes("department") || rc === "director" || rc === "management") return "senior_management";
        return "other";
      };
      const renderPersonCard = (p) => {
        const statusBadge = (p.current_status || "").toUpperCase() === "FORMER"
          ? `<span class="ss-badge ss-badge-neutral text-[10px]">Former</span>`
          : "";
        const carriedBadge = (p.carried_forward === true || (p.verification_state || "").toUpperCase() === "CARRIED_FORWARD")
          ? `<span class="ss-badge ss-badge-warning text-[10px]">Carried Forward (Not Reconfirmed)</span>`
          : "";
        const srcBadge = p.extraction_source === "playwright_fallback"
          ? `<span class="ss-badge ss-badge-info text-[10px]">Playwright</span>`
          : `<span class="ss-badge ss-badge-neutral text-[10px]">HTTP</span>`;
        const deptBadge = p.department
          ? `<span class="ss-badge ss-badge-neutral text-[10px]">${escapeHtml(p.department)}</span>`
          : "";
        const confText = typeof p.confidence === "number"
          ? `<span class="text-[10px] text-[#6b7280]">Conf: ${(p.confidence * 100).toFixed(0)}%</span>`
          : "";
        const evCount = Array.isArray(p.evidence_history) ? p.evidence_history.length : 0;
        return `
          <div class="p-3 rounded-lg border border-[#e5e7eb] bg-[#fafafa] flex items-start justify-between gap-3">
            <div class="space-y-0.5">
              <div class="flex flex-wrap items-center gap-1.5">
                <span class="text-xs font-semibold text-[#111318]">${escapeHtml(p.name || "Unknown")}</span>
                ${statusBadge}
                ${carriedBadge}
                ${deptBadge}
                ${srcBadge}
                ${confText}
              </div>
              ${p.job_title ? `<div class="text-[11px] text-[#374151] font-medium">${escapeHtml(p.job_title)}</div>` : ""}
              ${p.normalized_designation && p.normalized_designation !== p.job_title ? `<div class="text-[10px] text-[#6b7280]">Role: ${escapeHtml(p.normalized_designation)}</div>` : ""}
              <div class="flex flex-wrap items-center gap-3 pt-0.5">
                ${p.email ? `<span class="text-[11px] font-mono text-[#2563eb]">${escapeHtml(p.email)}</span>` : ""}
                ${p.phone ? `<span class="text-[11px] font-mono text-[#059669]">${escapeHtml(p.phone)}</span>` : ""}
                ${p.linkedin_url ? `<a href="${escapeHtml(p.linkedin_url)}" target="_blank" rel="noopener noreferrer" class="text-[11px] text-[#2563eb] underline">LinkedIn</a>` : ""}
              </div>
            </div>
            <div class="text-right shrink-0 space-y-0.5">
              ${p.source_url ? `<div class="text-[10px] text-[#6b7280] font-mono truncate max-w-[180px]" title="${escapeHtml(p.source_url)}">${escapeHtml(p.source_url)}</div>` : ""}
              ${evCount > 0 ? `<div class="text-[10px] text-[#9ca3af]">${evCount} evidence</div>` : ""}
            </div>
          </div>
        `;
      };
      const groupedHtml = seniorityGroups
        .map((g) => {
          const items = people.filter((p) => classifyGroup(p) === g.key);
          if (items.length === 0) return "";
          return `
            <div class="space-y-1.5">
              <div class="text-[11px] font-semibold text-[#4b5563] uppercase tracking-wider">${escapeHtml(g.label)} (${items.length})</div>
              ${items.map(renderPersonCard).join("")}
            </div>
          `;
        })
        .filter(Boolean)
        .join("");

      const rawTvStatus = profile && typeof profile.team_verification_status === "string"
        ? profile.team_verification_status.trim().toUpperCase()
        : "";
      const tvStatus = rawTvStatus || "MANUAL_CHECK_REQUIRED";
      const tvReason = profile.team_verification_reason || "";
      const tvNotes = profile.team_verification_notes || "";
      let tvLabel = "Manual Check Required — Insufficient Website Evidence";
      let tvBadgeClass = "ss-badge-warning";
      if (tvStatus === "VERIFIED") {
        tvLabel = "Verified";
        tvBadgeClass = "ss-badge-success";
      } else if (tvStatus === "PARTIAL") {
        tvLabel = "Partial — Manual Verification Required";
        tvBadgeClass = "ss-badge-warning";
      } else if (tvStatus === "CARRIED_FORWARD") {
        tvLabel = "Carried Forward — Unconfirmed Legacy Record";
        tvBadgeClass = "ss-badge-warning";
      } else if (tvStatus === "UNVERIFIED") {
        tvLabel = "Unverified — Manual Verification Required";
        tvBadgeClass = "ss-badge-warning";
      } else if (tvReason === "NO_PUBLIC_TEAM_INFORMATION") {
        tvLabel = "Manual Check Required — No Public Team Information Found";
        tvBadgeClass = "ss-badge-neutral";
      }
      const teamStatusBanner = `
        <div class="p-3 rounded-lg border border-[#e5e7eb] bg-[#f9fafb] space-y-1">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="text-[11px] font-semibold text-[#111318] uppercase tracking-wider">Team & Leadership Verification</span>
            <span class="ss-badge ${tvBadgeClass} text-[10px]">${escapeHtml(tvLabel)}</span>
          </div>
          ${tvReason && tvStatus !== "VERIFIED" ? `<div class="text-[10px] font-mono text-[#6b7280]">Reason: ${escapeHtml(tvReason)}</div>` : ""}
          ${tvNotes ? `<div class="text-[11px] text-[#4b5563]">${escapeHtml(tvNotes)}</div>` : ""}
        </div>
      `;

      const peopleHtml = `
        <div class="pt-3 mt-3 border-t border-[#e5e7eb] space-y-3">
          <div class="text-[11px] font-semibold text-[#111318] uppercase tracking-wider">People & Leadership (${people.length})</div>
          ${teamStatusBanner}
          ${groupedHtml}
        </div>
      `;

      contactsContainer.innerHTML = contactsHtml + peopleHtml;
    }
  }

  // Sub-tab 4: Locations
  const locContainer = document.getElementById("dossier-locations-container");
  if (locContainer) {
    const locs = profile.locations || [];
    if (locs.length === 0) {
      locContainer.innerHTML = `<div class="text-xs text-[#9ca3af] py-6 text-center">No physical locations extracted.</div>`;
    } else {
      locContainer.innerHTML = locs
        .map(
          (loc) => `
          <div class="p-3 rounded-lg border border-[#e5e7eb] space-y-1">
            <div class="text-xs font-medium text-[#111318]">${escapeHtml(loc.raw_address)}</div>
            <div class="text-[11px] text-[#6b7280]">
              ${escapeHtml([loc.city, loc.state, loc.postal_code, loc.country].filter(Boolean).join(", "))}
            </div>
          </div>
        `
        )
        .join("");
    }
  }

  // Sub-tab 5: Offerings
  const offContainer = document.getElementById("dossier-offerings-container");
  if (offContainer) {
    const prods = profile.products || [];
    if (prods.length === 0) {
      offContainer.innerHTML = `<div class="text-xs text-[#9ca3af] py-6 text-center">No products or offerings extracted.</div>`;
    } else {
      offContainer.innerHTML = prods
        .map(
          (p) => `
          <div class="p-3 rounded-lg border border-[#e5e7eb] flex items-center justify-between">
            <span class="text-xs font-medium text-[#111318]">${escapeHtml(p.product_name)}</span>
            <span class="ss-badge ss-badge-neutral text-[10px]">${escapeHtml(p.offering_type || "PRODUCT")}</span>
          </div>
        `
        )
        .join("");
    }
  }

  // Sub-tab 6: Telemetry
  const telContainer = document.getElementById("dossier-telemetry-container");
  if (telContainer) {
    telContainer.innerHTML = `
      <div class="space-y-2 text-xs">
        <div class="p-3 rounded-lg border border-[#e5e7eb] flex items-center justify-between">
          <span class="text-[#6b7280]">Target Origin Boundary</span>
          <span class="font-mono text-[#111318]">${escapeHtml(profile.canonical_origin || "Verified")}</span>
        </div>
        <div class="p-3 rounded-lg border border-[#e5e7eb] flex items-center justify-between">
          <span class="text-[#6b7280]">Socket IP Pinning Status</span>
          <span class="ss-badge ss-badge-success text-[10px]">Active (SafeDNSAdapter)</span>
        </div>
        <div class="p-3 rounded-lg border border-[#e5e7eb] flex items-center justify-between">
          <span class="text-[#6b7280]">DOM Parser Engine</span>
          <span class="font-mono text-[#3f68dd]">Scrapling 0.5.1 In-Memory</span>
        </div>
      </div>
    `;
  }
}

// ============================================================================
// HELPER UTILITIES
// ============================================================================

function getStatusBadge(status) {
  const s = (status || "").toUpperCase();
  if (s === "COMPLETED") {
    return `<span class="ss-badge ss-badge-success"><span class="ss-dot ss-dot-success"></span> Completed</span>`;
  } else if (s === "PARTIAL_SUCCESS" || s === "PARTIAL_LIMIT_REACHED") {
    return `<span class="ss-badge ss-badge-warning"><span class="ss-dot ss-dot-warning"></span> Partial</span>`;
  } else if (s === "RUNNING") {
    return `<span class="ss-badge ss-badge-info"><span class="ss-dot ss-dot-info ss-pulse-brand"></span> Running</span>`;
  } else if (s === "PENDING" || s === "QUEUED_FORCED") {
    return `<span class="ss-badge ss-badge-warning"><span class="ss-dot ss-dot-warning"></span> ${s === "QUEUED_FORCED" ? "Queued" : "Pending"}</span>`;
  } else if (s.startsWith("SKIPPED")) {
    return `<span class="ss-badge ss-badge-neutral"><span class="ss-dot ss-dot-neutral"></span> Skipped</span>`;
  } else if (s === "FAILED") {
    return `<span class="ss-badge ss-badge-error"><span class="ss-dot ss-dot-error"></span> Failed</span>`;
  } else {
    return `<span class="ss-badge ss-badge-neutral"><span class="ss-dot ss-dot-neutral"></span> Unprocessed</span>`;
  }
}

function formatTimeAgo(isoString) {
  try {
    const diff = (Date.now() - new Date(isoString).getTime()) / 1000;
    if (diff < 60) return "just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return `${Math.floor(diff / 86400)}d ago`;
  } catch {
    return "-";
  }
}

function escapeHtml(str) {
  if (!str) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;

  const toast = document.createElement("div");
  const bg = type === "success" ? "bg-[#16a34a]" : type === "error" ? "bg-[#dc2626]" : "bg-[#111318]";
  toast.className = `${bg} text-white text-xs font-medium px-4 py-2.5 rounded-lg shadow-lg flex items-center gap-2 transform transition-all duration-200 translate-y-2 opacity-0 pointer-events-auto`;
  toast.textContent = message;

  container.appendChild(toast);
  setTimeout(() => {
    toast.classList.remove("translate-y-2", "opacity-0");
  }, 10);

  setTimeout(() => {
    toast.classList.add("translate-y-2", "opacity-0");
    setTimeout(() => toast.remove(), 200);
  }, 3500);
}

function downloadFile(filename, content, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

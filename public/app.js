/* ═══════════════════════════════════════════════════════════
   OSINT / Strategic Watch — Dashboard Application
   Zero-dependency vanilla JS
   ═══════════════════════════════════════════════════════════ */

(function () {
  "use strict";

  // ── State ──
  let feedData      = null;
  let sourcesData   = null;
  let forecastsData = null;
  let calibData     = null;
  let activeFilter  = null;   // source id filter

  // ── DOM refs ──
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => document.querySelectorAll(sel);

  // ── Helpers ──
  function formatTs(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    return d.toLocaleString("en-GB", {
      day: "2-digit", month: "short", year: "numeric",
      hour: "2-digit", minute: "2-digit", timeZone: "UTC", timeZoneName: "short",
    });
  }

  function shortTs(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    return d.toLocaleString("en-GB", {
      day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC",
    });
  }

  function threatClass(level) {
    return (level || "moderate").toLowerCase();
  }

  function confidenceColor(score) {
    if (score >= 0.7) return "var(--accent-green)";
    if (score >= 0.5) return "var(--accent-amber)";
    return "var(--accent-red)";
  }

  function extractDomain(url) {
    try {
      return new URL(url).hostname.replace("www.", "");
    } catch { return url; }
  }

  // ── Data Loading ──
  async function loadAll() {
    try {
      const [feed, sources, forecasts, calib] = await Promise.all([
        fetch("./data/current_feed.json").then(r => r.json()),
        fetch("./data/sources.json").then(r => r.json()),
        fetch("./data/forecasts.json").then(r => r.json()),
        fetch("./data/calibration_rules.json").then(r => r.json()),
      ]);
      feedData      = feed;
      sourcesData   = sources;
      forecastsData = forecasts;
      calibData     = calib;
      render();
    } catch (err) {
      console.error("Failed to load dashboard data:", err);
      $("#events-feed").innerHTML =
        '<div class="empty-state">⚠ Failed to load data. Ensure JSON files exist in ./data/</div>';
    }
  }

  // ── Render Orchestrator ──
  function render() {
    renderHeader();
    renderCalibration();
    renderSources();
    renderForecasts();
    renderEvents();
  }

  // ── Header ──
  function renderHeader() {
    $("#last-updated").textContent = formatTs(feedData.last_updated);
  }

  // ── Calibration Card ──
  function renderCalibration() {
    const m = feedData.accuracy_metrics || {};
    $("#accuracy-pct").textContent   = m.rolling_accuracy_pct != null ? m.rolling_accuracy_pct + "%" : "—";
    $("#brier-score").textContent    = m.mean_brier_score != null ? m.mean_brier_score.toFixed(3) : "—";
    $("#total-evaluated").textContent = m.total_evaluated != null ? m.total_evaluated : "—";

    // Color-code accuracy
    const pct = m.rolling_accuracy_pct || 0;
    const accEl = $("#accuracy-pct");
    if (pct >= 70)      accEl.style.color = "var(--accent-green)";
    else if (pct >= 50) accEl.style.color = "var(--accent-amber)";
    else                accEl.style.color = "var(--accent-red)";

    // Color-code Brier (lower is better)
    const brier = m.mean_brier_score || 1;
    const brEl = $("#brier-score");
    if (brier <= 0.15)     brEl.style.color = "var(--accent-green)";
    else if (brier <= 0.25) brEl.style.color = "var(--accent-amber)";
    else                    brEl.style.color = "var(--accent-red)";
  }

  // ── Sources Monitor ──
  function renderSources() {
    const list = $("#sources-list");
    list.innerHTML = sourcesData.map(src => `
      <li class="source-item${activeFilter === src.id ? ' active' : ''}" data-id="${src.id}">
        <span class="source-dot ${src.status === 'OK' ? 'ok' : 'error'}"></span>
        <span class="source-name" title="${src.name}">${src.name}</span>
        <span class="source-meta">
          <span class="source-count">${src.article_count} articles</span>
          <span class="source-time">${shortTs(src.last_polled)}</span>
        </span>
      </li>
    `).join("");

    // Click-to-filter
    list.querySelectorAll(".source-item").forEach(el => {
      el.addEventListener("click", () => {
        const id = el.dataset.id;
        if (activeFilter === id) {
          activeFilter = null;
        } else {
          activeFilter = id;
        }
        renderSources();
        renderEvents();
        updateFilterUI();
      });
    });
  }

  function updateFilterUI() {
    const btn = $("#clear-filter-btn");
    const label = $("#filter-label");
    if (activeFilter) {
      const src = sourcesData.find(s => s.id === activeFilter);
      btn.style.display = "inline-flex";
      label.style.display = "inline";
      label.textContent = `Filtered: ${src ? src.name : activeFilter}`;
    } else {
      btn.style.display = "none";
      label.style.display = "none";
    }
  }

  // ── Forecasts ──
  function renderForecasts() {
    // Active forecasts
    const active = feedData.active_forecasts || [];
    $("#active-count").textContent = active.length;

    const activePanel = $("#active-forecasts");
    if (active.length === 0) {
      activePanel.innerHTML = '<div class="empty-state">No active forecasts</div>';
    } else {
      activePanel.innerHTML = active.map(fc => `
        <div class="forecast-card">
          <div class="forecast-header">
            <div class="forecast-prediction">${escHtml(fc.prediction)}</div>
            <span class="forecast-region">${escHtml(fc.target_region)}</span>
          </div>
          <div class="forecast-meta">
            <span>Eval: ${fc.evaluation_date}</span>
            <span>ID: ${fc.forecast_id}</span>
          </div>
          <div class="confidence-bar-wrap">
            <div class="confidence-track">
              <div class="confidence-fill" style="
                width: ${(fc.confidence_score * 100).toFixed(0)}%;
                background: ${confidenceColor(fc.confidence_score)};
              "></div>
            </div>
            <span class="confidence-label" style="color: ${confidenceColor(fc.confidence_score)}">
              ${(fc.confidence_score * 100).toFixed(0)}%
            </span>
          </div>
        </div>
      `).join("");
    }

    // Past (evaluated) forecasts
    const past = forecastsData.filter(f => f.status === "EVALUATED");
    const pastPanel = $("#past-forecasts");
    if (past.length === 0) {
      pastPanel.innerHTML = '<div class="empty-state">No evaluated forecasts yet</div>';
    } else {
      pastPanel.innerHTML = past.sort((a, b) =>
        new Date(b.evaluation_date) - new Date(a.evaluation_date)
      ).map(fc => {
        const isCorrect = (fc.confidence_score >= 0.5 && fc.actual_outcome === 1)
                       || (fc.confidence_score < 0.5 && fc.actual_outcome === 0);
        return `
          <div class="forecast-card">
            <div class="forecast-header">
              <div class="forecast-prediction">${escHtml(fc.prediction)}</div>
              <span class="forecast-region">${escHtml(fc.target_region)}</span>
            </div>
            <div class="forecast-meta">
              <span>Created: ${shortTs(fc.created_at)}</span>
              <span>Eval: ${fc.evaluation_date}</span>
              <span>ID: ${fc.forecast_id}</span>
            </div>
            <div class="confidence-bar-wrap">
              <div class="confidence-track">
                <div class="confidence-fill" style="
                  width: ${(fc.confidence_score * 100).toFixed(0)}%;
                  background: ${confidenceColor(fc.confidence_score)};
                "></div>
              </div>
              <span class="confidence-label" style="color: ${confidenceColor(fc.confidence_score)}">
                ${(fc.confidence_score * 100).toFixed(0)}%
              </span>
            </div>
            <div class="forecast-outcome">
              <span class="outcome-pill ${isCorrect ? 'correct' : 'incorrect'}">
                ${isCorrect ? '✓ CORRECT' : '✗ INCORRECT'}
              </span>
              <span class="outcome-pill" style="background:var(--bg-elevated);color:var(--text-secondary);border:1px solid var(--border);">
                Outcome: ${fc.actual_outcome}
              </span>
              <span class="outcome-pill" style="background:var(--bg-elevated);color:var(--accent-amber);border:1px solid var(--border);">
                Brier: ${fc.brier_score != null ? fc.brier_score.toFixed(4) : '—'}
              </span>
            </div>
            ${fc.post_mortem ? `<div class="post-mortem">${escHtml(fc.post_mortem)}</div>` : ''}
          </div>
        `;
      }).join("");
    }
  }

  // ── Top 10 Events ──
  function renderEvents() {
    const events = feedData.top_events || [];
    const container = $("#events-feed");

    // Apply source filter
    let filtered = events;
    if (activeFilter) {
      const src = sourcesData.find(s => s.id === activeFilter);
      if (src) {
        const srcDomains = extractKnownDomains(src);
        filtered = events.filter(evt =>
          (evt.source_urls || []).some(url => {
            const domain = extractDomain(url);
            return srcDomains.some(d => domain.includes(d));
          })
        );
      }
    }

    if (filtered.length === 0) {
      container.innerHTML = activeFilter
        ? '<div class="empty-state">No events matching this source filter</div>'
        : '<div class="empty-state">No events loaded</div>';
      return;
    }

    container.innerHTML = filtered.map(evt => `
      <article class="event-card">
        <div class="event-rank">${String(evt.rank).padStart(2, '0')}</div>
        <div class="event-body">
          <h3 class="event-title">${escHtml(evt.title)}</h3>
          <div class="event-tags">
            <span class="threat-badge ${threatClass(evt.threat_level)}">${escHtml(evt.threat_level)}</span>
            <span class="region-tag">${escHtml(evt.region)}</span>
          </div>
          <p class="event-synthesis">${escHtml(evt.synthesis)}</p>
          <div class="source-pills">
            ${(evt.source_urls || []).map(url =>
              `<a class="source-pill" href="${escAttr(url)}" target="_blank" rel="noopener" title="${escAttr(url)}">
                ${escHtml(extractDomain(url))}
              </a>`
            ).join("")}
          </div>
        </div>
      </article>
    `).join("");
  }

  // Map source id -> known domain fragments for filtering
  function extractKnownDomains(src) {
    try {
      const urlDomain = new URL(src.url).hostname.replace("www.", "");
      // Extract second-level domain
      const parts = urlDomain.split(".");
      if (parts.length >= 2) {
        return [parts.slice(-2).join(".")];
      }
      return [urlDomain];
    } catch {
      return [src.id];
    }
  }

  // ── Calibration Rules Modal ──
  function renderRulesModal() {
    const body = $("#rules-body");
    const rules = calibData.rules || [];

    if (rules.length === 0) {
      body.innerHTML = '<div class="empty-state">No calibration rules loaded</div>';
      return;
    }

    body.innerHTML = `
      <div style="margin-bottom:16px; font-size:0.78rem; color:var(--text-muted); font-family:var(--font-mono);">
        Last updated: ${formatTs(calibData.last_updated)} ·
        Rolling Brier: ${calibData.rolling_brier_score} ·
        Accuracy: ${calibData.accuracy_percentage}% ·
        Evaluated: ${calibData.total_evaluated}
      </div>
      ${rules.map(r => `
        <div class="rule-item">
          <div class="rule-header">
            <span class="rule-id">${escHtml(r.rule_id)}</span>
            <span class="rule-category">${escHtml(r.category)}</span>
            ${r.active === false ? '<span style="color:var(--accent-red);font-size:0.68rem;font-weight:700;">INACTIVE</span>' : ''}
          </div>
          <p class="rule-text">${escHtml(r.rule)}</p>
          <p class="rule-learned">Learned from: ${escHtml(r.learned_from)}</p>
        </div>
      `).join("")}
    `;
  }

  // ── XSS safety ──
  function escHtml(str) {
    if (!str) return "";
    const div = document.createElement("div");
    div.textContent = String(str);
    return div.innerHTML;
  }
  function escAttr(str) {
    return escHtml(str).replace(/"/g, "&quot;");
  }

  // ── Event Bindings ──
  function bindEvents() {
    // Sidebar toggle (mobile)
    $("#sidebar-toggle").addEventListener("click", () => {
      $("#sidebar").classList.toggle("open");
    });

    // Close sidebar when clicking main content on mobile
    $("#main-content").addEventListener("click", () => {
      $("#sidebar").classList.remove("open");
    });

    // Tab switching
    $$(".tab").forEach(tab => {
      tab.addEventListener("click", () => {
        $$(".tab").forEach(t => t.classList.remove("active"));
        $$(".tab-panel").forEach(p => p.classList.remove("active"));
        tab.classList.add("active");
        const panel = $(`#${tab.dataset.tab}`);
        if (panel) panel.classList.add("active");
      });
    });

    // Clear filter
    $("#clear-filter-btn").addEventListener("click", () => {
      activeFilter = null;
      renderSources();
      renderEvents();
      updateFilterUI();
    });

    // Calibration rules modal
    $("#view-rules-btn").addEventListener("click", () => {
      renderRulesModal();
      $("#rules-modal").classList.add("open");
      $("#rules-modal").setAttribute("aria-hidden", "false");
    });
    $("#close-modal").addEventListener("click", closeModal);
    $("#rules-modal").addEventListener("click", (e) => {
      if (e.target === $("#rules-modal")) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeModal();
    });
  }

  function closeModal() {
    $("#rules-modal").classList.remove("open");
    $("#rules-modal").setAttribute("aria-hidden", "true");
  }

  // ── Init ──
  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    loadAll();
  });
})();

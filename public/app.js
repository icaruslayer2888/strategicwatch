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
  let activeFilter  = null;      // source id filter
  let activeForecastTab = "all"; // "all" | "1-day" | "1-week" | "1-month"
  let activeOutcomeTab = "all";  // "all" | "1-day" | "1-week" | "1-month"

  // Horizon config
  const HORIZONS = ["1-day", "1-week", "1-month"];
  const HORIZON_LABELS = {
    "1-day":   "24h",
    "1-week":  "7-day",
    "1-month": "30-day",
  };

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
    try { return new URL(url).hostname.replace("www.", ""); }
    catch { return url; }
  }

  function horizonBadgeHtml(horizon) {
    if (!horizon) return "";
    const colors = {
      "1-day":   "var(--accent-red)",
      "1-week":  "var(--accent-amber)",
      "1-month": "var(--accent-purple)",
    };
    const bg = {
      "1-day":   "rgba(239,68,68,0.12)",
      "1-week":  "rgba(245,158,11,0.12)",
      "1-month": "rgba(167,139,250,0.12)",
    };
    const border = {
      "1-day":   "rgba(239,68,68,0.3)",
      "1-week":  "rgba(245,158,11,0.3)",
      "1-month": "rgba(167,139,250,0.3)",
    };
    const label = HORIZON_LABELS[horizon] || horizon;
    return `<span class="horizon-badge" style="
      background:${bg[horizon] || "var(--bg-elevated)"};
      color:${colors[horizon] || "var(--text-secondary)"};
      border:1px solid ${border[horizon] || "var(--border)"};
      display:inline-block; padding:2px 8px; font-size:0.65rem;
      font-weight:700; letter-spacing:0.06em; border-radius:3px;
      text-transform:uppercase; font-family:var(--font-mono);
    ">${escHtml(label)}</span>`;
  }

  // ── Data Loading ──
  async function loadAll() {
    try {
      const ts = Date.now();
      const [feed, sources, forecasts, calib] = await Promise.all([
        fetch(`./data/current_feed.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()),
        fetch(`./data/sources.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()),
        fetch(`./data/forecasts.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()),
        fetch(`./data/calibration_rules.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()),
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
    $("#accuracy-pct").textContent    = m.rolling_accuracy_pct != null ? m.rolling_accuracy_pct + "%" : "—";
    $("#brier-score").textContent     = m.mean_brier_score != null ? m.mean_brier_score.toFixed(3) : "—";
    $("#total-evaluated").textContent = m.total_evaluated != null ? m.total_evaluated : "—";

    const pct = m.rolling_accuracy_pct || 0;
    const accEl = $("#accuracy-pct");
    if (pct >= 70)      accEl.style.color = "var(--accent-green)";
    else if (pct >= 50) accEl.style.color = "var(--accent-amber)";
    else                accEl.style.color = "var(--accent-red)";

    const brier = m.mean_brier_score || 1;
    const brEl = $("#brier-score");
    if (brEl) {
      if (brier <= 0.15)      brEl.style.color = "var(--accent-green)";
      else if (brier <= 0.25) brEl.style.color = "var(--accent-amber)";
      else                    brEl.style.color = "var(--accent-red)";
    }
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

    list.querySelectorAll(".source-item").forEach(el => {
      el.addEventListener("click", () => {
        const id = el.dataset.id;
        activeFilter = (activeFilter === id) ? null : id;
        renderSources();
        renderEvents();
        updateFilterUI();
        if (activeFilter) setActiveView("occurrences-view");
      });
    });
  }

  function updateFilterUI() {
    const btn   = $("#clear-filter-btn");
    const label = $("#filter-label");
    if (activeFilter) {
      const src = sourcesData.find(s => s.id === activeFilter);
      btn.style.display   = "inline-flex";
      label.style.display = "inline";
      label.textContent   = `Filtered: ${src ? src.name : activeFilter}`;
    } else {
      btn.style.display   = "none";
      label.style.display = "none";
    }
  }

  // ── Forecasts ──
  function renderForecasts() {
    renderActiveForecasts();
    renderOutcomeTabs();
  }

  function compareMostRecentFirst(a, b) {
    const tA = Date.parse(a.created_at || a.evaluation_date || "") || 0;
    const tB = Date.parse(b.created_at || b.evaluation_date || "") || 0;
    if (tB !== tA) return tB - tA;
    return String(b.forecast_id || "").localeCompare(String(a.forecast_id || ""));
  }

  function renderHorizonFilterBar(tabBar, items, activeHorizon, onSelect) {
    const counts = {};
    HORIZONS.forEach(h => { counts[h] = items.filter(f => (f.horizon || "1-week") === h).length; });

    tabBar.innerHTML = `
      <button class="outcome-tab ${activeHorizon === 'all' ? 'active' : ''}" data-htab="all">
        All <span class="badge">${items.length}</span>
      </button>
      ${HORIZONS.map(h => `
        <button class="outcome-tab ${activeHorizon === h ? 'active' : ''}" data-htab="${h}">
          ${HORIZON_LABELS[h]} <span class="badge">${counts[h]}</span>
        </button>
      `).join("")}
    `;

    tabBar.querySelectorAll(".outcome-tab").forEach(btn => {
      btn.addEventListener("click", () => onSelect(btn.dataset.htab));
    });
  }

  // Active forecasts — sorted most recent to least recent with horizon filter pills
  function renderActiveForecasts() {
    // Pull live PENDING forecasts from the full ledger (source of truth),
    // falling back to current_feed active_forecasts for initial seed display.
    const allPending = forecastsData.filter(f => f.status === "PENDING");
    const feedPending = feedData.active_forecasts || [];
    // Merge: prefer ledger; supplement with feed entries not yet in ledger
    const ledgerIds = new Set(allPending.map(f => f.forecast_id));
    const merged = [
      ...allPending,
      ...feedPending.filter(f => !ledgerIds.has(f.forecast_id)),
    ].sort(compareMostRecentFirst);

    const total = merged.length;
    $("#active-count").textContent = total;
    const predBadge = $("#predictions-count");
    if (predBadge) predBadge.textContent = total;

    renderHorizonFilterBar($("#active-tab-bar"), merged, activeForecastTab, (htab) => {
      activeForecastTab = htab;
      renderActiveForecasts();
    });

    const filtered = activeForecastTab === "all"
      ? merged
      : merged.filter(f => (f.horizon || "1-week") === activeForecastTab);

    const listEl = $("#active-forecasts-list");
    if (filtered.length === 0) {
      listEl.innerHTML = `<div class="empty-state">No active predictions${activeForecastTab !== 'all' ? ' for this horizon' : ''}</div>`;
      return;
    }

    listEl.innerHTML = filtered.map(fc => {
      const daysLeft = Math.ceil((new Date(fc.evaluation_date) - new Date()) / 86400000);
      const urgency  = daysLeft <= 1 ? "var(--accent-red)" : daysLeft <= 3 ? "var(--accent-amber)" : "var(--text-muted)";
      return `
        <div class="forecast-card">
          <div class="forecast-header">
            <div class="forecast-prediction">${escHtml(fc.prediction)}</div>
            <span class="forecast-region">${escHtml(fc.target_region)}</span>
          </div>
          <div class="forecast-meta" style="align-items:center;gap:10px;flex-wrap:wrap;">
            ${horizonBadgeHtml(fc.horizon || "1-week")}
            <span>Created: ${shortTs(fc.created_at)}</span>
            <span>Eval: <strong>${fc.evaluation_date}</strong></span>
            <span style="color:${urgency};">${daysLeft > 0 ? daysLeft + "d left" : "due today"}</span>
            <span style="color:var(--text-muted);font-size:0.72rem;">${fc.forecast_id}</span>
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
          <div style="font-size:0.72rem;color:var(--text-muted);margin-top:8px;line-height:1.4;">
            <strong style="color:var(--text-secondary);">Metric:</strong> ${escHtml(fc.metric)}
          </div>
          ${fc.rationale ? `<div style="font-size:0.72rem;color:var(--text-secondary);margin-top:6px;line-height:1.5;border-left:2px solid var(--border-subtle);padding-left:8px;"><strong style="color:var(--accent-amber);">Why:</strong> ${escHtml(fc.rationale)}</div>` : ""}
        </div>`;
    }).join("");
  }

  // Outcomes tabs — All / 1-day / 1-week / 1-month
  function renderOutcomeTabs() {
    const past = forecastsData.filter(f => f.status === "EVALUATED").sort(compareMostRecentFirst);
    const pastBadge = $("#past-count");
    if (pastBadge) pastBadge.textContent = past.length;

    renderHorizonFilterBar($("#outcome-tab-bar"), past, activeOutcomeTab, (htab) => {
      activeOutcomeTab = htab;
      renderOutcomeTabs();
    });

    // Filter by selected tab
    const filtered = activeOutcomeTab === "all"
      ? past
      : past.filter(f => (f.horizon || "1-week") === activeOutcomeTab);

    const listEl = $("#past-forecasts-list");
    if (filtered.length === 0) {
      listEl.innerHTML = `<div class="empty-state">No evaluated forecasts yet${activeOutcomeTab !== 'all' ? ' for this horizon' : ''}</div>`;
      return;
    }

    listEl.innerHTML = filtered
      .map(fc => {
        const isCorrect = (fc.confidence_score >= 0.5 && fc.actual_outcome === 1)
                       || (fc.confidence_score <  0.5 && fc.actual_outcome === 0);
        return `
          <div class="forecast-card">
            <div class="forecast-header">
              <div class="forecast-prediction">${escHtml(fc.prediction)}</div>
              <span class="forecast-region">${escHtml(fc.target_region)}</span>
            </div>
            <div class="forecast-meta" style="align-items:center;gap:10px;">
              ${horizonBadgeHtml(fc.horizon || "1-week")}
              <span>Created: ${shortTs(fc.created_at)}</span>
              <span>Eval: ${fc.evaluation_date}</span>
              <span style="color:var(--text-muted);font-size:0.68rem;">${fc.forecast_id}</span>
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
          </div>`;
      }).join("");
  }

  // ── Top 10 Events ──
  function renderEvents() {
    const events = feedData.top_events || [];
    const container = $("#events-feed");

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

    const eventsBadge = $("#events-count");
    if (eventsBadge) eventsBadge.textContent = filtered.length;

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

  function extractKnownDomains(src) {
    try {
      const urlDomain = new URL(src.url).hostname.replace("www.", "");
      const parts = urlDomain.split(".");
      return parts.length >= 2 ? [parts.slice(-2).join(".")] : [urlDomain];
    } catch { return [src.id]; }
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

  function setActiveView(viewId) {
    $$("#main-tab-bar .main-tab").forEach(tab => {
      const isActive = tab.dataset.view === viewId;
      tab.classList.toggle("active", isActive);
      tab.setAttribute("aria-selected", String(isActive));
    });
    $$(".main-panel").forEach(panel => {
      panel.classList.toggle("active", panel.id === viewId);
    });
    const hash = viewId === "predictions-view" ? "#predictions" : "#occurrences";
    if (window.location.hash !== hash) {
      history.replaceState(null, "", hash);
    }
  }

  // ── Event Bindings ──
  function bindEvents() {
    $("#sidebar-toggle").addEventListener("click", () => {
      $("#sidebar").classList.toggle("open");
    });

    $("#main-content").addEventListener("click", () => {
      $("#sidebar").classList.remove("open");
    });

    // Top-level tabs (Top 10 Strategic Occurrences / Predictions)
    $$("#main-tab-bar .main-tab").forEach(tab => {
      tab.addEventListener("click", () => {
        setActiveView(tab.dataset.view);
      });
    });

    if (window.location.hash === "#predictions") {
      setActiveView("predictions-view");
    }

    // Prediction sub-tabs (Active / Past)
    $$("#prediction-tab-bar .tab").forEach(tab => {
      tab.addEventListener("click", () => {
        $$("#prediction-tab-bar .tab").forEach(t => t.classList.remove("active"));
        $$("#predictions-view .tab-panel").forEach(p => p.classList.remove("active"));
        tab.classList.add("active");
        const panel = $(`#${tab.dataset.tab}`);
        if (panel) panel.classList.add("active");
      });
    });

    $("#clear-filter-btn").addEventListener("click", () => {
      activeFilter = null;
      renderSources();
      renderEvents();
      updateFilterUI();
    });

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

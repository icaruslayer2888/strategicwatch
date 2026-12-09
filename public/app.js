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
  let worldMapData  = null;
  let historyData   = [];
  let activeFilter  = null;      // source id filter
  let activeThreatFilter = "ALL";
  let eventsSearchQuery = "";
  let selectedSnapshot = "latest";
  let activeForecastTab = "all"; // "all" | "1-day" | "1-week" | "1-month"
  let activeOutcomeTab = "all";  // "all" | "1-day" | "1-week" | "1-month"
  let mapHoverArea  = null;      // { countryId, countryName, region }
  let mapPinnedArea = null;      // { countryId, countryName, region }
  let mapHoverEventRank = null;  // rank of hovered card in right panel
  let mapLayer      = "occurrences"; // "occurrences" | "predictions" | "both"
  let mapViewBox    = { x: 0, y: 0, w: 1000, h: 500 };
  let mapState      = null;      // precomputed geo matches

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
    try {
      const u = new URL(url);
      const host = u.hostname.replace(/^www\./, "");
      if (host === "bsky.app") {
        const m = u.pathname.match(/^\/profile\/([^/]+)/i);
        if (m) return `bsky:${m[1]}`;
      }
      if (host === "t.me" || host === "telegram.me") {
        const parts = u.pathname.split("/").filter(Boolean);
        const chan = parts[0] === "s" ? parts[1] : parts[0];
        if (chan) return `tg:${chan.toLowerCase()}`;
      }
      return host;
    } catch { return url; }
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
      const [feed, sources, forecasts, calib, worldMap, history] = await Promise.all([
        fetch(`./data/current_feed.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()),
        fetch(`./data/sources.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()),
        fetch(`./data/forecasts.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()),
        fetch(`./data/calibration_rules.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()),
        fetch(`./data/world_map.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()).catch(() => null),
        fetch(`./data/history.json?t=${ts}`, { cache: "no-store" }).then(r => r.json()).catch(() => []),
      ]);
      feedData      = feed;
      sourcesData   = sources;
      forecastsData = forecasts;
      calibData     = calib;
      worldMapData  = worldMap;
      historyData   = Array.isArray(history) ? history : [];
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
    renderHistorySelect();
    renderEvents();
    renderWorldMap();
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
          <span class="source-count">${src.article_count} items</span>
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

  function getSnapshotEvents() {
    if (selectedSnapshot !== "latest") {
      const snap = historyData[Number(selectedSnapshot)];
      if (snap && Array.isArray(snap.top_events)) return snap.top_events;
    }
    return feedData.top_events || [];
  }

  function renderHistorySelect() {
    const sel = $("#history-select");
    if (!sel) return;
    const opts = [`<option value="latest">Latest (${shortTs(feedData.last_updated)})</option>`];
    historyData.forEach((snap, idx) => {
      if (idx === 0 && snap.timestamp === feedData.last_updated) return;
      opts.push(`<option value="${idx}">${shortTs(snap.timestamp)}</option>`);
    });
    sel.innerHTML = opts.join("");
    sel.value = selectedSnapshot;
  }

  // ── Top 10 Events ──
  function renderEvents() {
    const events = getSnapshotEvents();
    const container = $("#events-feed");

    let filtered = events;
    if (activeFilter) {
      const src = sourcesData.find(s => s.id === activeFilter);
      if (src) {
        const srcKeys = extractKnownDomains(src);
        filtered = filtered.filter(evt =>
          (evt.source_urls || []).some(url => {
            const key = extractDomain(url).toLowerCase();
            return srcKeys.some(k => key === k || key.includes(k));
          })
        );
      }
    }

    if (activeThreatFilter !== "ALL") {
      filtered = filtered.filter(evt => (evt.threat_level || "MODERATE").toUpperCase() === activeThreatFilter);
    }

    if (eventsSearchQuery) {
      const q = eventsSearchQuery.toLowerCase();
      filtered = filtered.filter(evt =>
        `${evt.title || ""} ${evt.region || ""} ${evt.synthesis || ""}`.toLowerCase().includes(q)
      );
    }

    const eventsBadge = $("#events-count");
    if (eventsBadge) eventsBadge.textContent = filtered.length;

    if (filtered.length === 0) {
      const hasFilters = activeFilter || activeThreatFilter !== "ALL" || eventsSearchQuery;
      container.innerHTML = hasFilters
        ? '<div class="empty-state">No events matching current filters</div>'
        : '<div class="empty-state">No events loaded</div>';
      return;
    }

    container.innerHTML = filtered.map(evt => `
      <article class="event-card ${threatClass(evt.threat_level)}">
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

  // ── World Map ──
  const THREAT_RANK = { CRITICAL: 5, HIGH: 4, ELEVATED: 3, MODERATE: 2, LOW: 1 };
  const THREAT_COLORS = {
    CRITICAL: { direct: "rgba(239,68,68,0.52)", regional: "rgba(239,68,68,0.18)", stroke: "#ef4444" },
    HIGH:     { direct: "rgba(249,115,22,0.48)", regional: "rgba(249,115,22,0.17)", stroke: "#f97316" },
    ELEVATED: { direct: "rgba(245,158,11,0.45)", regional: "rgba(245,158,11,0.16)", stroke: "#f59e0b" },
    MODERATE: { direct: "rgba(56,189,248,0.42)", regional: "rgba(56,189,248,0.15)", stroke: "#38bdf8" },
    LOW:      { direct: "rgba(16,185,129,0.42)", regional: "rgba(16,185,129,0.15)", stroke: "#10b981" },
  };

  const COUNTRY_KEYWORDS = [
    ["UKR", /\b(ukraine|ukrainian|kyiv|kiev|odesa|kharkiv|dnipro|crimea|crimean)\b/i],
    ["RUS", /\b(russia|russian|moscow|kremlin|belgorod)\b/i],
    ["BLR", /\b(belarus|belarusian|minsk)\b/i],
    ["POL", /\b(poland|polish|warsaw)\b/i],
    ["NLD", /\b(netherlands?|dutch|amsterdam|hague)\b/i],
    ["ESP", /\b(spain|spanish|madrid)\b/i],
    ["ITA", /\b(italy|italian|rome|meloni)\b/i],
    ["FRA", /\b(france|french|paris)\b/i],
    ["DEU", /\b(germany|german|berlin)\b/i],
    ["GBR", /\b(united kingdom|britain|british|london|ukmto)\b/i],
    ["GRC", /\b(greece|greek|crete|athens)\b/i],
    ["NOR", /\b(norway|norwegian|oslo)\b/i],
    ["TUR", /\b(turkey|turkish|türkiye|ankara)\b/i],
    ["IRN", /\b(iran|iranian|tehran|fordow|hormuz)\b/i],
    ["ISR", /\b(israel|israeli|idf|tel aviv|jerusalem|gaza)\b/i],
    ["SYR", /\b(syria|syrian|damascus)\b/i],
    ["LBN", /\b(lebanon|lebanese|beirut|hezbollah)\b/i],
    ["SAU", /\b(saudi arabia|saudi|riyadh|jeddah)\b/i],
    ["YEM", /\b(yemen|yemeni|houthi|houthis|ras isa|red sea)\b/i],
    ["IRQ", /\b(iraq|iraqi|baghdad)\b/i],
    ["OMN", /\b(oman|omani|muscat)\b/i],
    ["PAK", /\b(pakistan|pakistani|islamabad)\b/i],
    ["IND", /\b(india|indian|new delhi|modi|kashmir)\b/i],
    ["AFG", /\b(afghanistan|afghan|kabul)\b/i],
    ["BGD", /\b(bangladesh|bangladeshi|dhaka)\b/i],
    ["MMR", /\b(myanmar|burma|burmese)\b/i],
    ["PHL", /\b(philippines?|philippine|manila|duterte)\b/i],
    ["CHN", /\b(china|chinese|beijing|xi jinping|south china sea)\b/i],
    ["TWN", /\b(taiwan|taiwanese|taipei)\b/i],
    ["PRK", /\b(north korea|north korean|pyongyang|kim jong un)\b/i],
    ["KOR", /\b(south korea|south korean|seoul)\b/i],
    ["JPN", /\b(japan|japanese|tokyo)\b/i],
    ["GHA", /\b(ghana|ghanaian|accra)\b/i],
    ["LBY", /\b(libya|libyan|benghazi|tripoli)\b/i],
    ["EGY", /\b(egypt|egyptian|cairo|suez)\b/i],
    ["SDN", /\b(sudan|sudanese|khartoum)\b/i],
    ["NER", /\b(niger|nigerien|niamey)\b/i],
    ["MLI", /\b(mali|malian|bamako)\b/i],
    ["BFA", /\b(burkina faso)\b/i],
    ["USA", /\b(united states|u\.s\.|american|washington|los angeles|lax|pentagon|trump|centcom)\b/i],
    ["CAN", /\b(canada|canadian|ottawa)\b/i],
    ["MEX", /\b(mexico|mexican)\b/i],
    ["PER", /\b(peru|peruvian|lima)\b/i],
    ["ECU", /\b(ecuador|ecuadorian|quito)\b/i],
    ["VEN", /\b(venezuela|venezuelan|caracas)\b/i],
    ["BRA", /\b(brazil|brazilian)\b/i],
    ["AUS", /\b(australia|australian|canberra)\b/i],
  ];

  const KNOWN_REGIONS = [
    "North America", "Latin America", "Western Europe", "Northern Europe",
    "Southern Europe", "Eastern Europe", "Middle East", "North Africa",
    "West Africa", "Sahel", "East Africa", "Central Africa",
    "Southern Africa", "Central Asia", "South Asia", "Southeast Asia",
    "East Asia", "Oceania", "Arctic",
  ];

  function parseGeoRegions(text) {
    if (!text) return [];
    const lower = text.toLowerCase();
    const out = new Set();
    KNOWN_REGIONS.forEach(r => {
      if (lower.includes(r.toLowerCase())) out.add(r);
    });
    if (/\beurope\b|\beuropean union\b/.test(lower) && !Array.from(out).some(r => r.includes("Europe"))) {
      out.add("Western Europe");
      out.add("Eastern Europe");
      out.add("Southern Europe");
      out.add("Northern Europe");
    }
    if (/\bafrica\b/.test(lower) && !Array.from(out).some(r => r.includes("Africa") || r === "Sahel")) {
      out.add("North Africa");
      out.add("West Africa");
      out.add("Sahel");
      out.add("East Africa");
      out.add("Central Africa");
      out.add("Southern Africa");
    }
    if (/\basia\b/.test(lower) && !Array.from(out).some(r => r.includes("Asia"))) {
      out.add("South Asia");
      out.add("Southeast Asia");
      out.add("East Asia");
      out.add("Central Asia");
    }
    if (/\bamericas\b/.test(lower) && !Array.from(out).some(r => r.includes("America"))) {
      out.add("North America");
      out.add("Latin America");
    }
    if (lower.includes("mediterranean")) {
      out.add("Southern Europe");
      out.add("North Africa");
    }
    if (lower.includes("red sea") || lower.includes("horn of africa")) {
      out.add("Middle East");
      out.add("East Africa");
    }
    if (lower.includes("persian gulf") || lower.includes("gulf of oman")) out.add("Middle East");
    if (lower.includes("taiwan") || lower.includes("korean")) out.add("East Asia");
    if (lower.includes("libya")) out.add("North Africa");
    return Array.from(out);
  }

  function extractMentionedCountries(text) {
    if (!text) return [];
    const hits = [];
    for (const [iso, re] of COUNTRY_KEYWORDS) {
      if (re.test(text)) hits.push(iso);
    }
    return hits;
  }

  function _predictionThreatLevel(fc) {
    const score = Number(fc.confidence_score || 0.5);
    if (score >= 0.72) return "HIGH";
    if (score >= 0.6) return "ELEVATED";
    return "MODERATE";
  }

  function buildMapState() {
    if (!worldMapData || !feedData) return null;

    const events = getSnapshotEvents();
    const pendingForecasts = (forecastsData || []).filter(f => f.status === "PENDING");
    const byId = new Map(worldMapData.countries.map(c => [c.id, c]));

    const enrichedEvents = events.map(evt => {
      const regions = parseGeoRegions(evt.region);
      const explicit = Array.isArray(evt.countries) ? evt.countries : [];
      const fallback = extractMentionedCountries(`${evt.region} ${evt.title} ${evt.synthesis}`);
      const countries = explicit.length > 0 ? explicit : fallback;
      return { evt, regions, countries };
    });

    const enrichedForecasts = pendingForecasts.map(fc => {
      const regions = parseGeoRegions(fc.target_region);
      const explicit = Array.isArray(fc.target_countries) ? fc.target_countries : [];
      const fallback = extractMentionedCountries(`${fc.target_region} ${fc.prediction}`);
      const countries = explicit.length > 0 ? explicit : fallback;
      return { fc, regions, countries };
    });

    const showOcc = mapLayer === "occurrences" || mapLayer === "both";
    const showPred = mapLayer === "predictions" || mapLayer === "both";

    const countryMeta = new Map();

    worldMapData.countries.forEach(c => {
      const directEvents = [];
      const regionalEvents = [];
      enrichedEvents.forEach(item => {
        if (item.countries.includes(c.id)) directEvents.push(item.evt);
        else if (item.regions.includes(c.region)) regionalEvents.push(item.evt);
      });
      const allEvents = [...directEvents, ...regionalEvents];

      const directForecasts = [];
      const regionalForecasts = [];
      enrichedForecasts.forEach(item => {
        if (item.countries.includes(c.id)) directForecasts.push(item.fc);
        else if (item.regions.includes(c.region)) regionalForecasts.push(item.fc);
      });
      const forecasts = [...directForecasts, ...regionalForecasts];

      let maxThreat = null;
      if (showOcc) {
        allEvents.forEach(e => {
          const lvl = (e.threat_level || "MODERATE").toUpperCase();
          if (!maxThreat || (THREAT_RANK[lvl] || 0) > (THREAT_RANK[maxThreat] || 0)) {
            maxThreat = lvl;
          }
        });
      }
      if (showPred) {
        forecasts.forEach(fc => {
          const lvl = _predictionThreatLevel(fc);
          if (!maxThreat || (THREAT_RANK[lvl] || 0) > (THREAT_RANK[maxThreat] || 0)) {
            maxThreat = lvl;
          }
        });
      }

      const isDirect = (showOcc && directEvents.length > 0) || (showPred && directForecasts.length > 0);
      const isAffected = (showOcc && allEvents.length > 0) || (showPred && forecasts.length > 0);

      countryMeta.set(c.id, {
        country: c,
        directEvents,
        regionalEvents,
        allEvents,
        forecasts,
        maxThreat,
        isDirect,
        isAffected,
      });
    });

    const hotspotMap = new Map();
    if (showOcc) {
      enrichedEvents.forEach(item => {
        const targets = item.countries.length > 0
          ? item.countries
          : worldMapData.countries.filter(c => item.regions.includes(c.region)).slice(0, 1).map(c => c.id);
        targets.forEach(iso => {
          const c = byId.get(iso);
          if (!c) return;
          const entry = hotspotMap.get(iso) || { country: c, count: 0, maxThreat: "LOW", seen: new Set() };
          const key = `e:${item.evt.rank}`;
          if (!entry.seen.has(key)) {
            entry.seen.add(key);
            entry.count += 1;
          }
          const lvl = (item.evt.threat_level || "MODERATE").toUpperCase();
          if ((THREAT_RANK[lvl] || 0) > (THREAT_RANK[entry.maxThreat] || 0)) entry.maxThreat = lvl;
          hotspotMap.set(iso, entry);
        });
      });
    }
    if (showPred) {
      enrichedForecasts.forEach(item => {
        const targets = item.countries.length > 0
          ? item.countries
          : worldMapData.countries.filter(c => item.regions.includes(c.region)).slice(0, 1).map(c => c.id);
        targets.forEach(iso => {
          const c = byId.get(iso);
          if (!c) return;
          const entry = hotspotMap.get(iso) || { country: c, count: 0, maxThreat: "LOW", seen: new Set() };
          const key = `f:${item.fc.forecast_id}`;
          if (!entry.seen.has(key)) {
            entry.seen.add(key);
            entry.count += 1;
          }
          const lvl = _predictionThreatLevel(item.fc);
          if ((THREAT_RANK[lvl] || 0) > (THREAT_RANK[entry.maxThreat] || 0)) entry.maxThreat = lvl;
          hotspotMap.set(iso, entry);
        });
      });
    }

    const activeRegions = new Set();
    if (showOcc) enrichedEvents.flatMap(e => e.regions).forEach(r => activeRegions.add(r));
    if (showPred) enrichedForecasts.flatMap(f => f.regions).forEach(r => activeRegions.add(r));

    return {
      enrichedEvents,
      enrichedForecasts,
      countryMeta,
      hotspots: Array.from(hotspotMap.values()),
      affectedRegionsCount: activeRegions.size,
    };
  }

  function renderWorldMap() {
    const svg = $("#world-map-svg");
    if (!svg) return;

    mapState = buildMapState();
    const badge = $("#map-regions-count");
    if (badge && mapState) {
      badge.textContent = mapState.affectedRegionsCount || (feedData.top_events || []).length;
    }

    if (!worldMapData || !mapState) {
      svg.innerHTML = "";
      $("#map-intel-list").innerHTML = '<div class="empty-state">World map geometry unavailable.</div>';
      return;
    }

    // Graticule lines
    const graticules = [];
    for (let x = 100; x < 1000; x += 100) {
      graticules.push(`<line class="map-graticule" x1="${x}" y1="0" x2="${x}" y2="500" />`);
    }
    for (let y = 80; y < 500; y += 80) {
      graticules.push(`<line class="map-graticule" x1="0" y1="${y}" x2="1000" y2="${y}" />`);
    }

    const indiaCountry = worldMapData.countries.find(c => c.id === "IND");
    const otherCountries = worldMapData.countries.filter(c => c.id !== "IND");

    const toCountryPath = (c) => {
      const meta = mapState.countryMeta.get(c.id);
      let cls = "map-country";
      let style = "";
      if (meta && meta.isAffected && meta.maxThreat) {
        const palette = THREAT_COLORS[meta.maxThreat] || THREAT_COLORS.MODERATE;
        cls += meta.isDirect ? " affected-direct" : " affected-regional";
        style = `fill:${meta.isDirect ? palette.direct : palette.regional};stroke:${palette.stroke};`;
      }
      return `<path class="${cls}" data-id="${c.id}" data-region="${escAttr(c.region)}" d="${c.d}" style="${style}" />`;
    };

    const defsHtml = indiaCountry ? `
      <defs>
        <mask id="non-india-mask" maskUnits="userSpaceOnUse">
          <rect x="0" y="0" width="1000" height="500" fill="white" />
          <path d="${indiaCountry.d}" fill="black" stroke="black" stroke-width="0.6" />
        </mask>
      </defs>` : "";

    const otherPaths = otherCountries.map(toCountryPath).join("");
    const indiaPath = indiaCountry ? toCountryPath(indiaCountry) : "";

    const hotspotDots = mapState.hotspots.map(h => {
      const palette = THREAT_COLORS[h.maxThreat] || THREAT_COLORS.MODERATE;
      const r = h.count > 1 ? 6.5 : 5;
      return `
        <g class="map-hotspot" data-id="${h.country.id}" data-region="${escAttr(h.country.region)}">
          <circle class="map-hotspot-pulse" cx="${h.country.cx}" cy="${h.country.cy}" r="${r + 2}" stroke="${palette.stroke}" />
          <circle class="map-hotspot-core" cx="${h.country.cx}" cy="${h.country.cy}" r="${r}" fill="${palette.stroke}" />
          <text class="map-hotspot-label" x="${h.country.cx}" y="${h.country.cy}">${h.count}</text>
        </g>`;
    }).join("");

    svg.innerHTML = `${defsHtml}<g>${graticules.join("")}</g><g${indiaCountry ? ' mask="url(#non-india-mask)"' : ""}>${otherPaths}</g><g>${indiaPath}</g><g>${hotspotDots}</g>`;
    applyMapViewBox();
    bindMapInteractions();
    updateMapHighlightClasses();
    updateMapIntelPanel();
  }

  function applyMapViewBox() {
    const svg = $("#world-map-svg");
    if (!svg) return;
    svg.setAttribute("viewBox", `${mapViewBox.x.toFixed(1)} ${mapViewBox.y.toFixed(1)} ${mapViewBox.w.toFixed(1)} ${mapViewBox.h.toFixed(1)}`);
  }

  function zoomMap(factor) {
    const minW = 220;
    const maxW = 1000;
    const nextW = Math.max(minW, Math.min(maxW, mapViewBox.w * factor));
    const nextH = nextW * 0.5;
    const cx = mapViewBox.x + mapViewBox.w / 2;
    const cy = mapViewBox.y + mapViewBox.h / 2;
    mapViewBox = {
      x: Math.max(0, Math.min(1000 - nextW, cx - nextW / 2)),
      y: Math.max(0, Math.min(500 - nextH, cy - nextH / 2)),
      w: nextW,
      h: nextH,
    };
    applyMapViewBox();
  }

  function resetMapZoom() {
    mapViewBox = { x: 0, y: 0, w: 1000, h: 500 };
    applyMapViewBox();
  }

  function getActiveMapArea() {
    return mapPinnedArea || mapHoverArea;
  }

  function updateMapHighlightClasses() {
    const svg = $("#world-map-svg");
    if (!svg || !mapState) return;

    const area = getActiveMapArea();
    const hoveredEvtItem = (!area && mapHoverEventRank != null)
      ? mapState.enrichedEvents.find(e => e.evt.rank === mapHoverEventRank)
      : null;

    svg.querySelectorAll(".map-country").forEach(el => {
      const id = el.dataset.id;
      const region = el.dataset.region;
      const meta = mapState.countryMeta.get(id);

      let isMatch = false;
      if (area) {
        isMatch = (id === area.countryId) || (meta && meta.isAffected && region === area.region);
      } else if (hoveredEvtItem) {
        isMatch = hoveredEvtItem.countries.includes(id) || hoveredEvtItem.regions.includes(region);
      }

      el.classList.toggle("hovered", Boolean(area && !mapPinnedArea && isMatch));
      el.classList.toggle("pinned", Boolean(mapPinnedArea && isMatch));
      if (hoveredEvtItem) el.classList.toggle("hovered", isMatch);
      el.classList.toggle("dimmed", Boolean((area || hoveredEvtItem) && !isMatch));
    });
  }

  function updateMapIntelPanel() {
    if (!mapState) return;
    const area = getActiveMapArea();
    const labelEl = $("#map-area-label");
    const metaEl  = $("#map-area-meta");
    const unpinBtn = $("#map-unpin-btn");
    const listEl  = $("#map-intel-list");

    unpinBtn.style.display = mapPinnedArea ? "inline-flex" : "none";

    let eventsToShow = [];
    let forecastsToShow = [];

    if (area) {
      const meta = mapState.countryMeta.get(area.countryId);
      eventsToShow = meta ? meta.allEvents : [];
      forecastsToShow = meta ? meta.forecasts : [];
      labelEl.textContent = `${area.countryName} · ${area.region}`;
      metaEl.textContent = `${eventsToShow.length} occurrence${eventsToShow.length === 1 ? "" : "s"} · ${forecastsToShow.length} active prediction${forecastsToShow.length === 1 ? "" : "s"}${mapPinnedArea ? " (pinned)" : ""}`;
    } else if (mapLayer === "predictions") {
      eventsToShow = [];
      forecastsToShow = (forecastsData || []).filter(f => f.status === "PENDING").sort(compareMostRecentFirst);
      labelEl.textContent = "All Active Prediction Regions";
      metaEl.textContent = `${forecastsToShow.length} pending predictions · Move cursor over map to filter`;
    } else {
      eventsToShow = getSnapshotEvents();
      forecastsToShow = mapLayer === "both"
        ? (forecastsData || []).filter(f => f.status === "PENDING").sort(compareMostRecentFirst)
        : [];
      labelEl.textContent = "All Affected Regions";
      metaEl.textContent = `${eventsToShow.length} strategic occurrences · Move cursor over map to filter`;
    }

    if (eventsToShow.length === 0 && forecastsToShow.length === 0) {
      listEl.innerHTML = `<div class="empty-state">No tracked occurrences or active predictions directly mapped to ${escHtml(area ? area.countryName : "this area")}.</div>`;
      return;
    }

    let html = "";
    if (eventsToShow.length > 0) {
      if (area) html += `<div class="map-subhead">Relevant Strategic Occurrences (${eventsToShow.length})</div>`;
      html += eventsToShow.map(evt => `
        <article class="map-news-card${area ? " highlighted" : ""}" data-rank="${evt.rank}">
          <div class="map-news-top">
            <span class="map-news-rank">#${String(evt.rank).padStart(2, "0")}</span>
            <span class="threat-badge ${threatClass(evt.threat_level)}">${escHtml(evt.threat_level)}</span>
            <span class="region-tag">${escHtml(evt.region)}</span>
          </div>
          <div class="map-news-title">${escHtml(evt.title)}</div>
          <p class="map-news-summary">${escHtml(evt.synthesis)}</p>
          <div class="source-pills">
            ${(evt.source_urls || []).map(url =>
              `<a class="source-pill" href="${escAttr(url)}" target="_blank" rel="noopener">${escHtml(extractDomain(url))}</a>`
            ).join("")}
          </div>
        </article>
      `).join("");
    }

    if (forecastsToShow.length > 0) {
      html += `<div class="map-subhead">Active Predictions for Region (${forecastsToShow.length})</div>`;
      html += forecastsToShow.map(fc => `
        <div class="map-pred-card">
          <div class="map-pred-meta">
            <span>${horizonBadgeHtml(fc.horizon || "1-week")} · ${escHtml(fc.target_region)}</span>
            <span>${(fc.confidence_score * 100).toFixed(0)}% conf</span>
          </div>
          <div>${escHtml(fc.prediction)}</div>
        </div>
      `).join("");
    }

    listEl.innerHTML = html;

    // Cross-highlight map when hovering cards in unpinned mode
    listEl.querySelectorAll(".map-news-card").forEach(card => {
      card.addEventListener("mouseenter", () => {
        if (mapPinnedArea || mapHoverArea) return;
        mapHoverEventRank = Number(card.dataset.rank);
        updateMapHighlightClasses();
      });
      card.addEventListener("mouseleave", () => {
        if (mapHoverEventRank !== null) {
          mapHoverEventRank = null;
          updateMapHighlightClasses();
        }
      });
    });
  }

  function positionMapTooltip(evt, area) {
    const stage = $("#world-map-stage");
    const tooltip = $("#map-tooltip");
    if (!stage || !tooltip || !mapState) return;

    const meta = mapState.countryMeta.get(area.countryId);
    const occCount = meta ? meta.allEvents.length : 0;
    const fcCount = meta ? meta.forecasts.length : 0;
    const threatHtml = meta && meta.maxThreat
      ? `<span class="threat-badge ${threatClass(meta.maxThreat)}" style="margin-right:6px;">${meta.maxThreat}</span>`
      : "";

    tooltip.innerHTML = `
      <div class="map-tooltip-title">${escHtml(area.countryName)}</div>
      <div class="map-tooltip-region">${escHtml(area.region)}</div>
      <div class="map-tooltip-stats">
        ${threatHtml}${occCount} occurrence${occCount === 1 ? "" : "s"} · ${fcCount} prediction${fcCount === 1 ? "" : "s"}
      </div>
    `;

    const rect = stage.getBoundingClientRect();
    let left = evt.clientX - rect.left + 14;
    let top  = evt.clientY - rect.top - 14;
    if (left + 230 > rect.width)  left = Math.max(8, evt.clientX - rect.left - 220);
    if (top + 85 > rect.height)   top  = Math.max(8, rect.height - 90);
    if (top < 8) top = 8;

    tooltip.style.left = `${left}px`;
    tooltip.style.top  = `${top}px`;
    tooltip.classList.add("visible");
    tooltip.setAttribute("aria-hidden", "false");
  }

  function bindMapInteractions() {
    const svg = $("#world-map-svg");
    const tooltip = $("#map-tooltip");
    if (!svg || !mapState) return;

    let dragStart = null;
    let didDrag = false;

    const getAreaFromEl = (el) => {
      const id = el.dataset.id;
      const meta = mapState.countryMeta.get(id);
      if (!meta) return null;
      return { countryId: id, countryName: meta.country.name, region: meta.country.region };
    };

    svg.querySelectorAll(".map-country, .map-hotspot").forEach(el => {
      el.addEventListener("mousemove", (e) => {
        if (dragStart) return;
        const area = getAreaFromEl(el);
        if (!area) return;
        const changed = !mapHoverArea || mapHoverArea.countryId !== area.countryId;
        mapHoverArea = area;
        positionMapTooltip(e, area);
        if (changed) {
          updateMapHighlightClasses();
          if (!mapPinnedArea) updateMapIntelPanel();
        }
      });

      el.addEventListener("click", (e) => {
        if (didDrag) return;
        e.stopPropagation();
        const area = getAreaFromEl(el);
        if (!area) return;
        const meta = mapState.countryMeta.get(area.countryId);
        if (mapPinnedArea && mapPinnedArea.countryId === area.countryId) {
          mapPinnedArea = null;
        } else if (meta && (meta.isAffected || meta.forecasts.length > 0)) {
          mapPinnedArea = area;
        } else {
          mapPinnedArea = null;
        }
        updateMapHighlightClasses();
        updateMapIntelPanel();
      });
    });

    svg.addEventListener("mousedown", (e) => {
      if (mapViewBox.w >= 999) return;
      dragStart = { x: e.clientX, y: e.clientY, vx: mapViewBox.x, vy: mapViewBox.y };
      didDrag = false;
    });

    window.addEventListener("mousemove", (e) => {
      if (!dragStart) return;
      const rect = svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const dx = e.clientX - dragStart.x;
      const dy = e.clientY - dragStart.y;
      if (Math.hypot(dx, dy) > 4) didDrag = true;
      const scaleX = mapViewBox.w / rect.width;
      const scaleY = mapViewBox.h / rect.height;
      mapViewBox.x = Math.max(0, Math.min(1000 - mapViewBox.w, dragStart.vx - dx * scaleX));
      mapViewBox.y = Math.max(0, Math.min(500 - mapViewBox.h, dragStart.vy - dy * scaleY));
      applyMapViewBox();
    });

    window.addEventListener("mouseup", () => {
      dragStart = null;
      setTimeout(() => { didDrag = false; }, 0);
    });

    svg.addEventListener("mouseleave", () => {
      mapHoverArea = null;
      if (tooltip) {
        tooltip.classList.remove("visible");
        tooltip.setAttribute("aria-hidden", "true");
      }
      updateMapHighlightClasses();
      if (!mapPinnedArea) updateMapIntelPanel();
    });
  }

  function extractKnownDomains(src) {
    try {
      const u = new URL(src.url);
      const urlDomain = u.hostname.replace(/^www\./, "");
      if (urlDomain === "bsky.app") {
        const m = u.pathname.match(/^\/profile\/([^/]+)/i);
        if (m) return [`bsky:${m[1].toLowerCase()}`];
      }
      if (urlDomain === "t.me" || urlDomain === "telegram.me") {
        const parts = u.pathname.split("/").filter(Boolean);
        const chan = parts[0] === "s" ? parts[1] : parts[0];
        if (chan) return [`tg:${chan.toLowerCase()}`];
      }
      const parts = urlDomain.split(".");
      return parts.length >= 2 ? [parts.slice(-2).join(".")] : [urlDomain];
    } catch { return [src.id]; }
  }

  // ── Calibration Rules Modal ──
  function computeClientHorizonMetrics() {
    if (calibData && calibData.horizon_metrics) return calibData.horizon_metrics;
    const out = {};
    HORIZONS.forEach(h => {
      const ev = (forecastsData || []).filter(f => f.status === "EVALUATED" && f.brier_score != null && (f.horizon || "1-week") === h);
      if (!ev.length) {
        out[h] = { evaluated: 0, accuracy_pct: null, mean_brier: null };
      } else {
        const corr = ev.filter(f => (f.confidence_score >= 0.5 && f.actual_outcome === 1) || (f.confidence_score < 0.5 && f.actual_outcome === 0)).length;
        out[h] = {
          evaluated: ev.length,
          accuracy_pct: Math.round(1000 * corr / ev.length) / 10,
          mean_brier: Math.round(10000 * ev.reduce((s, f) => s + f.brier_score, 0) / ev.length) / 10000,
        };
      }
    });
    return out;
  }

  function renderRulesModal() {
    const body = $("#rules-body");
    const rules = calibData.rules || [];
    const byHorizon = computeClientHorizonMetrics();

    if (rules.length === 0) {
      body.innerHTML = '<div class="empty-state">No calibration rules loaded</div>';
      return;
    }

    body.innerHTML = `
      <div style="margin-bottom:12px; font-size:0.78rem; color:var(--text-muted); font-family:var(--font-mono);">
        Last updated: ${formatTs(calibData.last_updated)} ·
        Rolling Brier: ${calibData.rolling_brier_score} ·
        Accuracy: ${calibData.accuracy_percentage}% ·
        Evaluated: ${calibData.total_evaluated}
      </div>
      <div class="horizon-breakdown">
        ${HORIZONS.map(h => {
          const hm = byHorizon[h] || {};
          return `
            <div class="horizon-stat-card">
              <div class="horizon-stat-head">
                ${horizonBadgeHtml(h)}
                <span>${hm.evaluated || 0} eval</span>
              </div>
              <div class="horizon-stat-nums">
                ${hm.accuracy_pct != null ? hm.accuracy_pct + "%" : "—"} ·
                <span style="color:var(--text-secondary);font-weight:500;">${hm.mean_brier != null ? hm.mean_brier.toFixed(3) : "—"} Brier</span>
              </div>
            </div>`;
        }).join("")}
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
    const hashMap = {
      "occurrences-view": "#occurrences",
      "predictions-view": "#predictions",
      "map-view": "#map",
    };
    const hash = hashMap[viewId] || "#occurrences";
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

    // Top-level tabs (Occurrences / Predictions / World Map)
    $$("#main-tab-bar .main-tab").forEach(tab => {
      tab.addEventListener("click", () => {
        setActiveView(tab.dataset.view);
      });
    });

    if (window.location.hash === "#predictions") {
      setActiveView("predictions-view");
    } else if (window.location.hash === "#map") {
      setActiveView("map-view");
    }

    $("#map-unpin-btn").addEventListener("click", () => {
      mapPinnedArea = null;
      updateMapHighlightClasses();
      updateMapIntelPanel();
    });

    $("#world-map-svg").addEventListener("click", (e) => {
      if (e.target === $("#world-map-svg") && mapPinnedArea) {
        mapPinnedArea = null;
        updateMapHighlightClasses();
        updateMapIntelPanel();
      }
    });

    $("#events-search").addEventListener("input", (e) => {
      eventsSearchQuery = e.target.value.trim();
      renderEvents();
    });

    $$("#threat-filter-bar .threat-chip").forEach(btn => {
      btn.addEventListener("click", () => {
        $$("#threat-filter-bar .threat-chip").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        activeThreatFilter = btn.dataset.threat;
        renderEvents();
      });
    });

    $("#history-select").addEventListener("change", (e) => {
      selectedSnapshot = e.target.value;
      renderEvents();
      renderWorldMap();
    });

    $$("#map-layer-bar .map-layer-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        $$("#map-layer-bar .map-layer-btn").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        mapLayer = btn.dataset.layer;
        renderWorldMap();
      });
    });

    $("#map-zoom-in").addEventListener("click", () => zoomMap(0.68));
    $("#map-zoom-out").addEventListener("click", () => zoomMap(1.45));
    $("#map-zoom-reset").addEventListener("click", resetMapZoom);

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

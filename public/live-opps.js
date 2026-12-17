/**
 * Live Opportunity Studio — frontend controller (dedicated, isolated module).
 *
 * Consumes the `/api/opportunities/live` SSE stream, keeps a local mirror of the
 * session state (provider rows, opportunity rows, email details, preview, page
 * log, queries) and renders the same shared components as the artist studio:
 *   - a browser-style viewport for the page currently being fetched
 *   - a live action log
 *   - counters + progress
 *   - a spreadsheet-style Providers / Opportunities / Emails grid mirroring the
 *     3-sheet .xlsx workbook
 *
 * One global run at a time: this module shares the backend event bus with artist
 * discovery, so while an artist run is active the Start button here is disabled
 * (and vice versa). All server/network strings are treated as untrusted: every
 * value inserted into the DOM goes through `esc()`, every URL through `safeUrl()`.
 */
(function () {
  "use strict";

  /* ------------------------------------------------------------------ consts */
  const API = "/api/opportunities/live";
  const ARTIST_API = "/api/live";

  const SOURCES = [
    { id: "songdew", label: "Songdew" },
    { id: "directories", label: "Directories" },
    { id: "community", label: "Community" },
  ];
  const DEFAULT_SOURCES = ["songdew"];

  const NICHE_CATEGORIES = [
    { id: "playlist", label: "Playlist" },
    { id: "radio_play", label: "Radio play" },
    { id: "publication", label: "Publication" },
    { id: "podcast", label: "Podcast" },
    { id: "video_broadcast", label: "Video / broadcast" },
    { id: "contests", label: "Contests" },
    { id: "live_gig", label: "Live gig" },
    { id: "content_creation", label: "Content creation" },
    { id: "professional_services", label: "Professional services" },
    { id: "production", label: "Production" },
    { id: "bts", label: "Behind the scenes" },
    { id: "other", label: "Other" },
  ];

  const TERMINAL = new Set(["completed", "failed", "stopped"]);
  const MAX_LOG_LINES = 400;
  const MAX_GRID_ROWS = 500;

  const STAGE_LABELS = {
    idle: "Idle",
    start: "Session initialising",
    batch: "Batch steps",
    category: "Niche step",
    search: "Ingesting sources",
    navigate: "Opening page",
    fetch: "Extracting contacts",
    provider: "Provider captured",
    opportunity: "Opportunity ingested",
    progress: "Working",
    log: "Working",
    completed: "Run complete",
    stopped: "Run stopped",
    failed: "Run failed",
  };

  /* ------------------------------------------------------------------ state */
  const state = {
    sid: null,
    es: null,
    status: "idle",
    stage: "idle",
    message: "",
    percent: 0,
    startedAtMs: null,
    finishedAtMs: null,
    category: null,
    rows: [],                 // provider rows (Providers tab)
    rowKeys: new Set(),
    opportunities: [],        // opportunity rows (Opportunities tab)
    oppKeys: new Set(),
    emails: [],
    emailIndex: new Map(),
    preview: null,
    pages: [],
    pageKeys: new Set(),
    queries: [],
    eventCount: 0,
    lastLog: "",
    streamErrors: 0,
    tab: "providers",
    search: "",
    follow: true,
    lastAddedKey: null,
    result: null,
    otherRunning: null,       // {id, kind} of a running artist run, if any
  };

  /* ------------------------------------------------------------------ helpers */
  const $ = (id) => document.getElementById(id);

  const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (c) => ESC_MAP[c]);
  }

  function safeUrl(value) {
    if (!value) return "";
    try {
      const url = new URL(String(value), window.location.origin);
      if (url.protocol === "http:" || url.protocol === "https:") return url.href;
    } catch (err) { /* not a URL */ }
    return "";
  }

  function hostOf(value) {
    try {
      return new URL(String(value)).host.replace(/^www\./, "");
    } catch (err) {
      return "";
    }
  }

  function faviconFor(url, explicit) {
    const safe = safeUrl(explicit);
    if (safe) return safe;
    const host = hostOf(url);
    return host ? "https://www.google.com/s2/favicons?sz=64&domain=" + encodeURIComponent(host) : "";
  }

  function numFmt(n) {
    if (n === null || n === undefined || n === "") return "—";
    const v = Number(n);
    if (!Number.isFinite(v)) return "—";
    return v.toLocaleString("en-US");
  }

  function bytesFmt(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v <= 0) return "—";
    if (v >= 1048576) return (v / 1048576).toFixed(1) + " MB";
    if (v >= 1024) return (v / 1024).toFixed(1) + " KB";
    return v + " B";
  }

  function msFmt(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v < 0) return "—";
    return v >= 1000 ? (v / 1000).toFixed(2) + " s" : Math.round(v) + " ms";
  }

  function elapsedFmt(seconds) {
    const total = Math.max(0, Math.floor(seconds || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (x) => String(x).padStart(2, "0");
    return h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function oneLine(text) {
    return String(text == null ? "" : text).replace(/\s+/g, " ").trim();
  }

  function splitList(value) {
    return String(value || "")
      .split(/[,\n]/)
      .map((part) => part.trim())
      .filter(Boolean);
  }

  function val(id) {
    const el = $(id);
    return el ? el.value.trim() : "";
  }

  function num(id, fallback) {
    const n = Number(val(id));
    return Number.isFinite(n) ? n : fallback;
  }

  function checked(id) {
    const el = $(id);
    return !!(el && el.checked);
  }

  function isTerminal(status) {
    return TERMINAL.has(status);
  }

  let toastTimer = null;
  function toast(message, isError) {
    const el = $("toast");
    if (!el) return;
    el.textContent = message;
    el.classList.toggle("is-error", !!isError);
    el.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 5200);
  }

  async function errorText(res) {
    try {
      const body = await res.json();
      const detail = body && body.detail;
      if (typeof detail === "string") return detail;
      if (detail && detail.message) return detail.message;
      if (body && body.message) return body.message;
    } catch (err) { /* not JSON */ }
    return res.statusText || `HTTP ${res.status}`;
  }

  /* ------------------------------------------------------------------ config */
  function renderChips(hostId, items, defaults) {
    const host = $(hostId);
    if (!host) return;
    host.innerHTML = items.map((item) => {
      const on = defaults.includes(item.id) ? " checked" : "";
      return `<label class="cfg-chip"><input type="checkbox" value="${esc(item.id)}"${on} /> ${esc(item.label)}</label>`;
    }).join("");
  }

  function readConfig() {
    const sources = Array.from(document.querySelectorAll("#cfg-sources input:checked")).map((i) => i.value);
    const cats = Array.from(document.querySelectorAll("#cfg-categories input:checked")).map((i) => i.value);
    return {
      sources: sources.length ? sources : null,
      categories: cats.length ? cats : null,
      keyword: val("cfg-keyword"),
      songdew_category: val("cfg-songdew-category") || "2",
      max_opportunities: num("cfg-max-opportunities", 50),
      max_resolve: num("cfg-max-resolve", 10),
      max_web_pages: num("cfg-web-pages", 4),
      max_per_query: num("cfg-per-query", 10),
      verify_mx: checked("cfg-verify-mx"),
      directory_urls: splitList(val("cfg-directory-urls")),
      community_niches: splitList(val("cfg-community-niches")),
      community_platforms: splitList(val("cfg-community-platforms")),
      skip_scraped: checked("cfg-skip-scraped"),
      reset_history: checked("cfg-reset"),
    };
  }

  /** Mirror a session's resolved config back into the form on resume. */
  function applyConfig(cfg) {
    if (!cfg || typeof cfg !== "object") return;
    const set = (id, value) => {
      const el = $(id);
      if (el) el.value = value == null ? "" : String(value);
    };
    const list = (value) => (Array.isArray(value) ? value.join(", ") : "");
    set("cfg-keyword", cfg.keyword);
    set("cfg-songdew-category", cfg.songdew_category);
    set("cfg-max-opportunities", cfg.max_opportunities);
    set("cfg-max-resolve", cfg.max_resolve);
    set("cfg-web-pages", cfg.max_web_pages);
    set("cfg-per-query", cfg.max_per_query);
    set("cfg-directory-urls", list(cfg.directory_urls));
    set("cfg-community-niches", list(cfg.community_niches));
    set("cfg-community-platforms", list(cfg.community_platforms));

    const markChips = (hostId, values) => {
      if (!Array.isArray(values)) return;
      document.querySelectorAll(`#${hostId} input`).forEach((input) => {
        input.checked = values.includes(input.value);
      });
    };
    markChips("cfg-sources", cfg.sources);
    markChips("cfg-categories", cfg.categories);

    const mark = (id, on) => {
      const el = $(id);
      if (el) el.checked = !!on;
    };
    mark("cfg-verify-mx", cfg.verify_mx);
    mark("cfg-skip-scraped", cfg.skip_scraped);
    mark("cfg-reset", cfg.reset_history);
  }

  /* ------------------------------------------------------------------ stream */
  function closeStream() {
    if (state.es) {
      try { state.es.close(); } catch (err) { /* already closed */ }
      state.es = null;
    }
  }

  function attach(sessionId) {
    if (!sessionId) return;
    closeStream();
    state.sid = sessionId;
    state.streamErrors = 0;
    setUrlParam(sessionId);
    const picker = $("session-select");
    if (picker) picker.value = sessionId;
    if (!isTerminal(state.status)) setStatus("running");

    fetch(`${API}/${encodeURIComponent(sessionId)}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((snap) => {
        if (snap && state.sid === sessionId) {
          hydrate(snap);
          render();
        }
      })
      .catch(() => { /* stream replay still rebuilds the view */ });

    const es = new EventSource(`${API}/${encodeURIComponent(sessionId)}/events`);
    state.es = es;
    es.onopen = () => { state.streamErrors = 0; };
    es.onmessage = (message) => {
      let payload;
      try { payload = JSON.parse(message.data); } catch (err) { return; }
      if (payload && typeof payload === "object") handleEvent(payload);
    };
    es.onerror = () => {
      if (isTerminal(state.status)) { closeStream(); return; }
      state.streamErrors += 1;
      if (state.streamErrors === 1) appendLog("stream", "Connection interrupted — retrying…");
      if (state.streamErrors > 6) {
        closeStream();
        appendLog("failed", "Live stream unavailable. Check the server log.");
        toast("Lost the live event stream.", true);
      }
    };
  }

  function handleEvent(ev) {
    const stage = String(ev.stage || "log");
    const data = ev.data && typeof ev.data === "object" ? ev.data : {};
    state.eventCount += 1;

    if (typeof ev.percent === "number") state.percent = ev.percent;
    state.stage = stage;
    if (ev.message) state.message = String(ev.message);

    switch (stage) {
      case "navigate":
        setPreview(data, false);
        appendLog(stage, ev.message || data.url || "");
        renderStatus();
        renderViewport();
        break;

      case "fetch":
        setPreview(data, true);
        addPage(data);
        appendLog(stage, ev.message || data.url || "");
        renderStatus();
        renderViewport();
        renderPages();
        break;

      case "search":
        addQuery(data.query || ev.message);
        appendLog("search", ev.message || data.query || "");
        renderStatus();
        break;

      case "category":
        if (data.category) state.category = String(data.category);
        appendLog("category", ev.message || data.category || "");
        renderStatus();
        break;

      case "provider":
        addProviderRow(data);
        appendLog(stage, ev.message || "");
        renderStatus();
        renderGrid();
        break;

      case "opportunity":
        addOpportunityRow(data);
        appendLog(stage, ev.message || "");
        renderStatus();
        renderGrid();
        break;

      case "completed":
      case "stopped":
      case "failed":
        terminate(stage, ev, data);
        break;

      case "start":
      case "batch":
      case "log":
      case "progress":
        appendLog(stage, ev.message || "");
        renderStatus();
        break;

      default:
        appendLog(stage, ev.message || "");
        renderStatus();
    }
  }

  function terminate(stage, ev, data) {
    state.status = stage;
    state.finishedAtMs = Date.now();
    state.percent = stage === "completed" ? 100 : state.percent;
    state.result = (data && data.result) || null;
    closeStream();
    appendLog(stage, ev.message || stage);
    renderStatus();
    renderBanner(stage, ev.message, state.result, data);
    refreshSessions();
    checkOtherModule();
  }

  function setStatus(status) {
    state.status = status;
    if (status === "running" && !state.startedAtMs) state.startedAtMs = Date.now();
    if (status === "running") state.finishedAtMs = null;
  }

  /* ------------------------------------------------------------------ hydrate */
  function hydrate(snap) {
    if (!snap) return;
    if (snap.status) state.status = snap.status;
    if (snap.stage) state.stage = snap.stage;
    if (snap.message) state.message = snap.message;
    if (typeof snap.percent === "number") state.percent = snap.percent;
    if (snap.category) state.category = snap.category;
    if (snap.config) applyConfig(snap.config);

    const started = Number(snap.started_at) * 1000;
    if (Number.isFinite(started) && started > 0) state.startedAtMs = started;
    state.finishedAtMs = snap.finished_at ? Number(snap.finished_at) * 1000 : null;

    (snap.rows || []).forEach((row) => {
      if (row && typeof row === "object") addProviderRow({ row, emails: null }, true);
    });
    (snap.opportunities || []).forEach((row) => {
      if (row && typeof row === "object") addOpportunityRow({ row }, true);
    });

    if (snap.preview && typeof snap.preview === "object" && Object.keys(snap.preview).length) {
      setPreview(snap.preview, true);
    }
    (snap.recent_pages || []).forEach((page) => {
      if (page && typeof page === "object") addPage(page, true);
    });
    (snap.queries || []).forEach((query) => addQuery(query));
    if (snap.excel_path) state.excelPath = snap.excel_path;
  }

  /* ------------------------------------------------------------------ rows */
  function providerKey(row) {
    return [row["Provider"], row["Category"], row["Sources"]]
      .map((part) => String(part == null ? "" : part)).join("|");
  }

  function opportunityKey(row) {
    return [row["Title"], row["Provider"], row["Opportunity URL"]]
      .map((part) => String(part == null ? "" : part)).join("|");
  }

  function addProviderRow(data, silent) {
    const row = data.row || {};
    const key = providerKey(row);
    if (!key.replace(/\|/g, "")) return;
    if (state.rowKeys.has(key)) {
      addEmailRows(row, data.email_details, data.emails);
      return;
    }
    state.rowKeys.add(key);
    state.rows.push(row);
    state.lastAddedKey = key;
    addEmailRows(row, data.email_details, data.emails);
    if (!silent) renderViewportEmails(row, data.emails);
  }

  function addOpportunityRow(data, silent) {
    const row = data.row || {};
    const key = opportunityKey(row);
    if (!key.replace(/\|/g, "")) return;
    if (state.oppKeys.has(key)) return;
    state.oppKeys.add(key);
    state.opportunities.push(row);
  }

  function addEmailRows(row, details, emails) {
    const provider = String(row["Provider"] || "");
    const list = Array.isArray(emails) && emails.length
      ? emails
      : String(row["Emails"] || "").split(/\n+/);

    const byEmail = new Map();
    (Array.isArray(details) ? details : []).forEach((detail) => {
      if (detail && detail.email) byEmail.set(String(detail.email).toLowerCase(), detail);
    });

    list.forEach((rawEmail) => {
      const email = String(rawEmail || "").trim();
      if (!email) return;
      const key = `${provider}|${email.toLowerCase()}`;
      const detail = byEmail.get(email.toLowerCase()) || null;
      const foundOn = detail && Array.isArray(detail.sources)
        ? Array.from(new Set(detail.sources.map((s) => s && s.platform).filter(Boolean))).join(", ")
        : "";
      const url = detail && Array.isArray(detail.sources) && detail.sources[0]
        ? String(detail.sources[0].url || "") : "";
      const entry = {
        provider,
        email,
        role: (detail && detail.role) || String(row["Top Role"] || ""),
        score: detail && detail.score != null ? detail.score : "",
        foundOn,
        url,
      };
      const existing = state.emailIndex.get(key);
      if (existing) {
        Object.assign(existing, entry);
      } else {
        state.emailIndex.set(key, entry);
        state.emails.push(entry);
      }
    });
  }

  /* ------------------------------------------------------------------ preview */
  function setPreview(data, final) {
    const url = String(data.final_url || data.url || "");
    state.preview = {
      url,
      platform: String(data.platform || ""),
      status: String(data.status || (final ? "ok" : "loading")),
      code: data.code != null ? data.code : null,
      title: String(data.title || ""),
      description: String(data.description || ""),
      image: String(data.image || ""),
      site: String(data.site || ""),
      favicon: String(data.favicon || ""),
      emails: data.emails != null ? data.emails : null,
      elapsed_ms: data.elapsed_ms != null ? data.elapsed_ms : null,
      bytes: data.bytes != null ? data.bytes : null,
      content_type: String(data.content_type || ""),
    };
  }

  function addPage(data, silent) {
    const url = String(data.final_url || data.url || "");
    if (!url) return;
    const status = String(data.status || "");
    const key = `${url}|${status}`;
    if (state.pageKeys.has(key)) return;
    state.pageKeys.add(key);
    state.pages.push({
      url,
      platform: String(data.platform || ""),
      status,
      title: String(data.title || ""),
      site: String(data.site || ""),
      favicon: String(data.favicon || ""),
      emails: data.emails != null ? data.emails : null,
      code: data.code != null ? data.code : null,
      elapsed_ms: data.elapsed_ms != null ? data.elapsed_ms : null,
      bytes: data.bytes != null ? data.bytes : null,
      content_type: String(data.content_type || ""),
      description: String(data.description || ""),
      image: String(data.image || ""),
    });
    if (state.pages.length > 80) state.pages.shift();
  }

  function addQuery(query) {
    const text = oneLine(query);
    if (!text) return;
    if (state.queries.includes(text)) return;
    state.queries.push(text);
    if (state.queries.length > 60) state.queries.shift();
  }

  /* ------------------------------------------------------------------ render */
  function render() {
    renderStatus();
    renderViewport();
    renderPages();
    renderGrid();
  }

  function renderStatus() {
    const badge = $("live-status-badge");
    if (badge) {
      badge.textContent = state.status.toUpperCase();
      badge.dataset.status = state.status;
    }

    const percent = Math.max(0, Math.min(100, Math.round(state.percent || 0)));
    const fill = $("progress-bar-fill");
    const bar = $("progress-bar");
    if (fill) fill.style.width = percent + "%";
    if (bar) {
      bar.setAttribute("aria-valuenow", String(percent));
      bar.classList.toggle("is-running", state.status === "running");
    }
    const pctEl = $("progress-percent");
    if (pctEl) pctEl.textContent = percent + "%";

    const stageEl = $("progress-stage");
    if (stageEl) {
      const label = STAGE_LABELS[state.stage] || state.stage || "Idle";
      stageEl.textContent = state.category && state.stage === "category"
        ? `${label} · ${state.category}` : label;
    }

    const catEl = $("progress-category");
    if (catEl) catEl.textContent = state.category || "—";

    const msgEl = $("progress-message");
    if (msgEl) {
      const msg = oneLine(state.message);
      msgEl.textContent = msg || (state.status === "idle"
        ? "Waiting for a run — configure the scrape above and press Start opportunity scrape."
        : "Working…");
    }

    $("count-providers").textContent = numFmt(state.rows.length);
    $("count-opportunities").textContent = numFmt(state.opportunities.length);
    $("count-emails").textContent = numFmt(state.emails.length);
    $("count-pages").textContent = numFmt(state.pages.length);
    $("count-queries").textContent = numFmt(state.queries.length);

    const startBtn = $("btn-start");
    const stopBtn = $("btn-stop");
    const clearBtn = $("btn-clear");
    const downloadBtn = $("btn-download");
    const running = state.status === "running";
    const blocked = !!state.otherRunning && !running;
    if (startBtn) {
      startBtn.disabled = running || blocked;
      startBtn.title = blocked
        ? "Artist discovery is running — stop it before starting an opportunity run."
        : "Start a live opportunity scrape";
    }
    if (stopBtn) stopBtn.disabled = !running || !state.sid;
    if (clearBtn) clearBtn.disabled = running;
    if (downloadBtn) downloadBtn.disabled = !state.sid;

    const hint = $("cfg-hint");
    if (hint) {
      hint.textContent = blocked
        ? `Artist discovery run ${state.otherRunning.id} is in progress — one global run at a time. Stop it to enable this module.`
        : "No keys required · one global run at a time across both modules";
    }

    const live = $("omnibox-live");
    if (live) live.hidden = !running;

    renderElapsed();
  }

  function renderElapsed() {
    const el = $("progress-elapsed");
    if (!el) return;
    if (!state.startedAtMs) { el.textContent = "00:00"; return; }
    const end = state.finishedAtMs || Date.now();
    el.textContent = elapsedFmt((end - state.startedAtMs) / 1000);
  }

  /* ------------------------------------------------------------------ render: viewport */
  function renderViewport() {
    const preview = state.preview;
    const empty = $("viewport-empty");
    const page = $("viewport-page");
    const loading = $("viewport-loading");
    const viewport = $("viewport");
    const omnibox = $("omnibox");
    const platformPill = $("preview-platform");
    const statusPill = $("preview-status");

    if (!preview) {
      if (empty) empty.hidden = false;
      if (page) page.hidden = true;
      if (loading) loading.hidden = true;
      if (viewport) viewport.dataset.state = "idle";
      if (omnibox) omnibox.value = "about:blank";
      if (platformPill) platformPill.textContent = "—";
      if (statusPill) { statusPill.textContent = "idle"; statusPill.dataset.state = "idle"; }
      renderHud({});
      return;
    }

    const isLoading = preview.status === "loading";
    const isError = /error|http\s*[45]/i.test(preview.status);
    const stateName = isLoading ? "loading" : isError ? "error" : "ok";

    if (viewport) viewport.dataset.state = stateName;
    if (empty) empty.hidden = true;
    if (loading) loading.hidden = !isLoading;
    if (page) page.hidden = isLoading;

    if (omnibox) omnibox.value = preview.url || "about:blank";
    if (platformPill) platformPill.textContent = preview.platform || "web";
    if (statusPill) { statusPill.textContent = preview.status || "ok"; statusPill.dataset.state = stateName; }
    if (loading) {
      const loadingUrl = $("viewport-loading-url");
      if (loadingUrl) loadingUrl.textContent = preview.url || "—";
    }

    if (!isLoading) renderViewportPage(preview);
    renderHud(preview);
  }

  function renderViewportPage(preview) {
    const url = preview.url;
    const host = hostOf(url);
    const site = preview.site || host || "web";

    const siteEl = $("vp-site");
    if (siteEl) siteEl.textContent = site;
    const urlEl = $("vp-url");
    if (urlEl) urlEl.textContent = url || "—";
    const titleEl = $("vp-title");
    if (titleEl) titleEl.textContent = preview.title || host || "Untitled page";
    const descEl = $("vp-desc");
    if (descEl) {
      descEl.textContent = preview.description
        || (preview.status
          ? `Fetched with status “${preview.status}”. No meta description was exposed on this page.`
          : "No meta description captured.");
    }

    const faviconEl = $("vp-favicon");
    const favicon = faviconFor(url, preview.favicon);
    if (faviconEl) {
      if (favicon) {
        faviconEl.src = favicon;
        faviconEl.hidden = false;
        faviconEl.onerror = () => { faviconEl.hidden = true; };
      } else {
        faviconEl.hidden = true;
      }
    }

    const hero = $("vp-hero");
    const image = $("vp-image");
    const imageUrl = safeUrl(preview.image);
    if (hero && image) {
      if (imageUrl) {
        hero.hidden = false;
        image.onerror = () => { hero.hidden = true; };
        image.src = imageUrl;
        image.alt = preview.title ? `Preview image for ${preview.title}` : "Page preview image";
      } else {
        hero.hidden = true;
        image.removeAttribute("src");
      }
    }

    const emailsEl = $("vp-emails");
    if (emailsEl) {
      const count = Number(preview.emails);
      if (Number.isFinite(count) && count > 0) {
        emailsEl.hidden = false;
        emailsEl.innerHTML = `<span class="vp-email">+${count} email${count === 1 ? "" : "s"} found on this page</span>`;
      } else {
        emailsEl.hidden = true;
        emailsEl.innerHTML = "";
      }
    }
  }

  function renderViewportEmails(row, emails) {
    const list = Array.isArray(emails) ? emails.filter(Boolean) : [];
    if (!list.length) return;
    const emailsEl = $("vp-emails");
    if (!emailsEl) return;
    const provider = String(row["Provider"] || "provider");
    emailsEl.hidden = false;
    emailsEl.innerHTML = `<span class="vp-email">${esc(provider)} → ${list.length} email${list.length === 1 ? "" : "s"}</span>`;
  }

  function renderHud(preview) {
    const code = $("hud-code");
    if (code) code.textContent = preview.code != null ? String(preview.code) : "—";
    const type = $("hud-type");
    if (type) {
      const ct = String(preview.content_type || "").split(";")[0].trim();
      type.textContent = ct || "—";
    }
    const bytes = $("hud-bytes");
    if (bytes) bytes.textContent = bytesFmt(preview.bytes);
    const time = $("hud-time");
    if (time) time.textContent = msFmt(preview.elapsed_ms);
    const emails = $("hud-emails");
    if (emails) emails.textContent = preview.emails != null ? String(preview.emails) : "—";
  }

  /* ------------------------------------------------------------------ render: pages */
  function renderPages() {
    const strip = $("page-strip");
    const countEl = $("page-strip-count");
    if (!strip) return;
    if (countEl) countEl.textContent = String(state.pages.length);

    if (!state.pages.length) {
      strip.innerHTML = '<div class="strip-empty">Fetched pages will collect here.</div>';
      return;
    }

    const recent = state.pages.slice(-16).map((page, i) => ({ page, i })).reverse();
    strip.innerHTML = recent.map(({ page }) => {
      const host = page.site || hostOf(page.url) || "page";
      const title = oneLine(page.title) || page.url;
      const ok = /^ok/i.test(page.status);
      const statusClass = ok ? "is-ok" : /error|http\s*[45]/i.test(page.status) ? "is-error" : "";
      const favicon = faviconFor(page.url, page.favicon);
      const url = safeUrl(page.url);
      return `<button type="button" class="page-chip" data-url="${esc(url || page.url)}" title="${esc(page.url)}">
        <span class="page-chip-top">
          ${favicon ? `<img src="${esc(favicon)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none'" />` : ""}
          <span class="page-chip-host">${esc(host)}</span>
        </span>
        <span class="page-chip-title">${esc(title)}</span>
        <span class="page-chip-status ${statusClass}">${esc(page.status || "fetched")}${page.emails ? ` · ${esc(page.emails)} email(s)` : ""}</span>
      </button>`;
    }).join("");
  }

  function handlePageStripClick(event) {
    const chip = event.target.closest(".page-chip");
    if (!chip) return;
    const url = chip.dataset.url;
    const page = state.pages.slice().reverse().find((p) => p.url === url);
    if (!page) return;
    setPreview(page, true);
    renderViewport();
  }

  /* ------------------------------------------------------------------ render: log */
  function appendLog(stage, message) {
    const body = $("action-log");
    if (!body) return;
    const text = oneLine(message);
    if (!text) return;
    const signature = stage + "::" + text;
    if (signature === state.lastLog) return;
    state.lastLog = signature;

    const idle = body.querySelector(".log-idle");
    if (idle) idle.remove();

    const line = document.createElement("div");
    line.className = "log-line";
    line.dataset.stage = stage;

    const time = document.createElement("time");
    time.textContent = new Date().toLocaleTimeString("en-GB", { hour12: false });

    const content = document.createElement("span");
    const badge = document.createElement("span");
    badge.className = "log-stage";
    badge.textContent = stage;
    content.appendChild(badge);
    content.appendChild(document.createTextNode(text));

    line.appendChild(time);
    line.appendChild(content);
    body.appendChild(line);

    while (body.children.length > MAX_LOG_LINES) body.removeChild(body.firstChild);
    body.scrollTop = body.scrollHeight;

    const meta = $("console-meta");
    if (meta) meta.textContent = `${state.eventCount} event${state.eventCount === 1 ? "" : "s"}`;
  }

  function resetLog() {
    const body = $("action-log");
    if (body) body.innerHTML = '<div class="log-idle">Waiting for events…</div>';
    state.eventCount = 0;
    state.lastLog = "";
    const meta = $("console-meta");
    if (meta) meta.textContent = "0 events";
  }

  /* ------------------------------------------------------------------ render: banner */
  function renderBanner(stage, message, result, data) {
    const banner = $("run-banner");
    if (!banner) return;
    const totals = result || {};
    const lines = [];
    lines.push(`<strong>${esc(stage.toUpperCase())}</strong> — ${esc(oneLine(message) || stage)}`);
    if (result) {
      lines.push(
        `Providers: <b>${esc(numFmt(totals.total_providers))}</b> · Emails: <b>${esc(numFmt(totals.total_emails))}</b>`
        + ` · Opportunities: <b>${esc(numFmt(totals.total_opportunities))}</b>`
        + (Array.isArray(totals.errors) && totals.errors.length ? ` · Errors: <b>${esc(totals.errors.length)}</b>` : "")
      );
    } else if (data && data.error) {
      lines.push(esc(oneLine(data.error)));
    }
    lines.push('<span style="opacity:.75">Use “Download .xlsx” to fetch the workbook as it stands now.</span>');
    banner.innerHTML = lines.join("<br />");
    banner.hidden = false;
    banner.classList.toggle("is-failed", stage === "failed");
    banner.classList.toggle("is-stopped", stage === "stopped");
  }

  function resetBanner() {
    const banner = $("run-banner");
    if (banner) {
      banner.hidden = true;
      banner.innerHTML = "";
      banner.classList.remove("is-failed", "is-stopped");
    }
  }

  /* ------------------------------------------------------------------ render: grid */
  function gridProviders() {
    const needle = state.search.toLowerCase();
    return state.rows.filter((row) => {
      if (!needle) return true;
      return [row["Provider"], row["Category"], row["Sources"], row["Emails"], row["Genres"], row["City"]]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  }

  function gridOpportunities() {
    const needle = state.search.toLowerCase();
    return state.opportunities.filter((row) => {
      if (!needle) return true;
      return [row["Title"], row["Provider"], row["Category"], row["Source"], row["City"], row["Provider Email"]]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  }

  function gridEmails() {
    const needle = state.search.toLowerCase();
    return state.emails.filter((row) => {
      if (!needle) return true;
      return [row.provider, row.email, row.role, row.foundOn]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  }

  function renderGrid() {
    const thead = $("grid-thead");
    const tbody = $("grid-tbody");
    const empty = $("grid-empty");
    const wrap = $("grid-wrap");
    if (!thead || !tbody) return;

    $("tab-count-providers").textContent = numFmt(state.rows.length);
    $("tab-count-opportunities").textContent = numFmt(state.opportunities.length);
    $("tab-count-emails").textContent = numFmt(state.emails.length);

    const tab = state.tab;
    const rows = tab === "providers" ? gridProviders()
      : tab === "opportunities" ? gridOpportunities()
      : gridEmails();
    const truncated = rows.length > MAX_GRID_ROWS;
    const visible = truncated ? rows.slice(-MAX_GRID_ROWS) : rows;

    if (tab === "providers") {
      thead.innerHTML = `<tr>
        <th style="width:44px">#</th>
        <th>Provider</th>
        <th>Category</th>
        <th>Sources</th>
        <th>Emails</th>
        <th>Top role</th>
        <th style="text-align:right">Opps</th>
        <th>Profiles</th>
      </tr>`;
    } else if (tab === "opportunities") {
      thead.innerHTML = `<tr>
        <th>Title</th>
        <th>Provider</th>
        <th>Category</th>
        <th>Source</th>
        <th>Deadline</th>
        <th>City</th>
        <th>Provider email</th>
        <th>Link</th>
      </tr>`;
    } else {
      thead.innerHTML = `<tr>
        <th>Provider</th>
        <th>Email</th>
        <th>Role</th>
        <th style="text-align:right">Score</th>
        <th>Found on</th>
      </tr>`;
    }

    if (!visible.length) {
      tbody.innerHTML = "";
      if (empty) empty.hidden = false;
    } else {
      if (empty) empty.hidden = true;
      tbody.innerHTML = tab === "providers"
        ? visible.map((row, index) => renderProviderRow(row, index + 1, providerKey(row))).join("")
        : tab === "opportunities"
          ? visible.map((row) => renderOpportunityRow(row)).join("")
          : visible.map((row) => renderEmailRow(row)).join("");
    }

    const countEl = $("grid-count");
    if (countEl) {
      countEl.textContent = truncated
        ? `showing last ${visible.length} of ${rows.length} rows`
        : `${rows.length} row${rows.length === 1 ? "" : "s"}`;
    }
    if (state.follow && wrap) wrap.scrollTop = wrap.scrollHeight;
  }

  function renderProviderRow(row, index, key) {
    const name = String(row["Provider"] || "—");
    const category = String(row["Category"] || "");
    const sources = String(row["Sources"] || "");
    const emailList = String(row["Emails"] || "").split(/\n+/).filter(Boolean);
    const topRole = String(row["Top Role"] || "");
    const opps = row["Opportunities"];
    const profiles = String(row["Profiles"] || "").split(/\n+/).filter(Boolean);
    const firstProfile = safeUrl(profiles[0]);

    const emailsCell = emailList.length
      ? `<span class="email-count">${esc(emailList.length)}</span>
         <div class="c-dim">${esc(emailList[0])}${emailList.length > 1 ? ` +${emailList.length - 1}` : ""}</div>`
      : '<span class="email-count zero">0</span>';

    const newClass = key === state.lastAddedKey ? " is-new" : "";
    return `<tr class="${newClass.trim()}">
      <td class="c-dim c-num">${esc(index)}</td>
      <td class="c-name">${esc(name)}</td>
      <td>${category ? `<span class="plat-tag">${esc(category)}</span>` : "—"}</td>
      <td class="c-dim">${esc(sources || "—")}</td>
      <td>${emailsCell}</td>
      <td class="c-dim">${esc(topRole || "—")}</td>
      <td class="c-num">${esc(numFmt(opps))}</td>
      <td>${firstProfile ? `<a href="${esc(firstProfile)}" target="_blank" rel="noopener noreferrer">open ↗</a>${profiles.length > 1 ? `<span class="c-dim"> +${profiles.length - 1}</span>` : ""}` : "—"}</td>
    </tr>`;
  }

  function renderOpportunityRow(row) {
    const url = safeUrl(row["Opportunity URL"]);
    const apply = safeUrl(row["Apply URL"]);
    const email = String(row["Provider Email"] || "");
    return `<tr>
      <td class="c-name">${esc(row["Title"] || "—")}</td>
      <td>${esc(row["Provider"] || "—")}</td>
      <td>${row["Category"] ? `<span class="plat-tag">${esc(row["Category"])}</span>` : "—"}</td>
      <td class="c-dim">${esc(row["Source"] || "—")}</td>
      <td class="c-dim">${esc(row["Deadline"] || "—")}</td>
      <td class="c-dim">${esc(row["City"] || "—")}</td>
      <td class="c-email">${email ? esc(email) : "—"}</td>
      <td>${url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">open ↗</a>` : apply ? `<a href="${esc(apply)}" target="_blank" rel="noopener noreferrer">apply ↗</a>` : "—"}</td>
    </tr>`;
  }

  function renderEmailRow(row) {
    const url = safeUrl(row.url);
    return `<tr>
      <td class="c-name">${esc(row.provider || "—")}</td>
      <td class="c-email">${url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(row.email)}</a>` : esc(row.email)}</td>
      <td class="c-dim">${esc(row.role || "—")}</td>
      <td class="c-num">${esc(row.score === "" ? "—" : row.score)}</td>
      <td class="c-dim">${esc(row.foundOn || "—")}</td>
    </tr>`;
  }

  /* ------------------------------------------------------------------ actions */
  let starting = false;
  async function startRun() {
    if (starting || state.status === "running") return;
    if (state.otherRunning) {
      toast(`Artist discovery run ${state.otherRunning.id} is in progress — stop it first.`, true);
      return;
    }
    const cfg = readConfig();
    starting = true;
    const startBtn = $("btn-start");
    if (startBtn) startBtn.disabled = true;
    try {
      const res = await fetch(`${API}/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(cfg),
      });
      if (!res.ok) {
        const info = await res.json().catch(() => null);
        const detail = info && info.detail;
        if (res.status === 409 && detail && detail.session_id) {
          if (detail.kind && detail.kind !== "opportunity") {
            // The other module owns the global run slot — disable, do not attach.
            state.otherRunning = { id: detail.session_id, kind: detail.kind };
            renderStatus();
            toast(detail.message || "Another module is running.", true);
            return;
          }
          resetView(false);
          state.sid = detail.session_id;
          state.status = "running";
          state.stage = "start";
          state.message = "Re-attached to the run already in progress…";
          render();
          attach(detail.session_id);
          toast(detail.message || "A live run is already in progress.", true);
          return;
        }
        const message = typeof detail === "string"
          ? detail : (detail && detail.message) || (info && info.message) || res.statusText;
        throw new Error(message || `HTTP ${res.status}`);
      }
      const data = await res.json();
      resetView(false);
      state.sid = data.session_id;
      state.startedAtMs = Date.now();
      state.finishedAtMs = null;
      state.percent = 1;
      state.stage = "start";
      state.message = "Live opportunity scrape starting…";
      setStatus("running");
      render();
      attach(data.session_id);
      refreshSessions();
      toast(`Opportunity session ${data.session_id} started.`);
    } catch (err) {
      toast("Could not start the scrape: " + err.message, true);
      if (startBtn) startBtn.disabled = false;
    } finally {
      starting = false;
    }
  }

  async function stopRun() {
    if (!state.sid || state.status !== "running") return;
    const stopBtn = $("btn-stop");
    if (stopBtn) stopBtn.disabled = true;
    try {
      const res = await fetch(`${API}/${encodeURIComponent(state.sid)}/stop`, { method: "POST" });
      if (!res.ok) throw new Error(await errorText(res));
      appendLog("stopped", "Stop requested — finishing the current step…");
      toast("Stop requested. The worker will finish its current step.");
    } catch (err) {
      toast("Could not stop the run: " + err.message, true);
      if (stopBtn) stopBtn.disabled = false;
    }
  }

  function downloadWorkbook() {
    if (!state.sid) return;
    const link = document.createElement("a");
    link.href = `${API}/${encodeURIComponent(state.sid)}/export.xlsx?t=${Date.now()}`;
    link.download = `opportunities_${state.sid}.xlsx`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    toast("Downloading the workbook as it stands now.");
  }

  function resetView(clearSession) {
    closeStream();
    if (clearSession) state.sid = null;
    state.status = "idle";
    state.stage = "idle";
    state.message = "";
    state.percent = 0;
    state.startedAtMs = null;
    state.finishedAtMs = null;
    state.category = null;
    state.rows = [];
    state.rowKeys = new Set();
    state.opportunities = [];
    state.oppKeys = new Set();
    state.emails = [];
    state.emailIndex = new Map();
    state.preview = null;
    state.pages = [];
    state.pageKeys = new Set();
    state.queries = [];
    state.lastAddedKey = null;
    state.result = null;
    state.search = "";
    const search = $("grid-search");
    if (search) search.value = "";
    resetLog();
    resetBanner();
    render();
  }

  function clearView() {
    if (state.status === "running") {
      toast("Stop the run before clearing the view.", true);
      return;
    }
    resetView(true);
    setUrlParam(null);
    const picker = $("session-select");
    if (picker) picker.value = "";
    refreshSessions();
    toast("View cleared. Previous runs remain available in the session picker.");
  }

  /* ------------------------------------------------------------------ sessions */
  async function refreshSessions() {
    const picker = $("session-select");
    if (!picker) return;
    try {
      const res = await fetch(`${API}/sessions`);
      if (!res.ok) return;
      const data = await res.json();
      const list = Array.isArray(data.sessions) ? data.sessions : [];
      const current = state.sid || "";
      picker.innerHTML = '<option value="">— new run —</option>' + list.map((session) => {
        const providers = session.counts && session.counts.providers != null ? session.counts.providers : session.row_count || 0;
        const label = `${session.id} · ${session.status} · ${providers} providers`;
        return `<option value="${esc(session.id)}">${esc(label)}</option>`;
      }).join("");
      if (current && list.some((s) => s.id === current)) picker.value = current;
    } catch (err) { /* picker is a convenience; ignore */ }
  }

  /** Cross-module guard: while an artist run owns the single global slot,
   *  disable Start here. Polls the artist sessions endpoint when idle. */
  async function checkOtherModule() {
    if (state.status === "running") { state.otherRunning = null; renderStatus(); return; }
    try {
      const res = await fetch(`${ARTIST_API}/sessions`);
      if (!res.ok) return;
      const data = await res.json();
      const list = Array.isArray(data.sessions) ? data.sessions : [];
      const running = list.find((s) => s.status === "running");
      const next = running ? { id: running.id, kind: running.kind || "artist" } : null;
      const changed = (next && next.id) !== (state.otherRunning && state.otherRunning.id);
      state.otherRunning = next;
      if (changed) renderStatus();
    } catch (err) { /* guard is best-effort */ }
  }

  function setUrlParam(sid) {
    try {
      const url = new URL(window.location.href);
      if (sid) url.searchParams.set("session", sid);
      else url.searchParams.delete("session");
      window.history.replaceState({}, "", url);
    } catch (err) { /* history unavailable */ }
  }

  /* ------------------------------------------------------------------ boot */
  function bindEvents() {
    $("btn-start").addEventListener("click", startRun);
    $("btn-stop").addEventListener("click", stopRun);
    $("btn-clear").addEventListener("click", clearView);
    $("btn-download").addEventListener("click", downloadWorkbook);

    const advanced = $("btn-toggle-advanced");
    if (advanced) {
      advanced.addEventListener("click", () => {
        const panel = $("cfg-advanced");
        if (!panel) return;
        panel.hidden = !panel.hidden;
        advanced.setAttribute("aria-expanded", String(!panel.hidden));
        advanced.textContent = panel.hidden ? "Advanced settings" : "Hide advanced settings";
      });
    }

    document.querySelectorAll(".grid-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        const target = tab.dataset.tab;
        if (!target || target === state.tab) return;
        state.tab = target;
        document.querySelectorAll(".grid-tab").forEach((other) => {
          const active = other === tab;
          other.classList.toggle("active", active);
          other.setAttribute("aria-selected", String(active));
        });
        renderGrid();
      });
    });

    const search = $("grid-search");
    if (search) {
      search.addEventListener("input", () => {
        state.search = search.value.trim();
        renderGrid();
      });
    }

    const follow = $("grid-follow");
    if (follow) {
      follow.addEventListener("change", () => {
        state.follow = follow.checked;
        if (state.follow) renderGrid();
      });
    }

    const strip = $("page-strip");
    if (strip) strip.addEventListener("click", handlePageStripClick);

    const picker = $("session-select");
    if (picker) {
      picker.addEventListener("change", () => {
        const sid = picker.value;
        if (!sid) return;
        resetView(false);
        state.sid = sid;
        state.status = "running";
        state.stage = "start";
        state.message = `Resuming session ${sid}…`;
        render();
        attach(sid);
      });
    }
  }

  function boot() {
    renderChips("cfg-sources", SOURCES, DEFAULT_SOURCES);
    renderChips("cfg-categories", NICHE_CATEGORIES, []);
    bindEvents();
    render();
    renderPages();
    renderGrid();
    refreshSessions().then(() => {
      const wanted = new URL(window.location.href).searchParams.get("session");
      if (wanted) {
        state.sid = wanted;
        state.status = "running";
        state.message = `Resuming session ${wanted}…`;
        render();
        attach(wanted);
        return;
      }
      fetch(`${API}/sessions`)
        .then((res) => (res.ok ? res.json() : null))
        .then((data) => {
          const sessions = (data && data.sessions) || [];
          const running = sessions.find((s) => s.status === "running");
          if (running) {
            state.sid = running.id;
            state.status = "running";
            state.stage = running.stage || "start";
            state.message = `Re-attached to running session ${running.id}…`;
            render();
            attach(running.id);
          } else {
            checkOtherModule();
          }
        })
        .catch(() => { /* no sessions endpoint: stay idle */ });
    });

    setInterval(renderElapsed, 1000);
    setInterval(checkOtherModule, 5000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
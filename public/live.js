/**
 * Live Scrape Studio — frontend controller.
 *
 * Consumes the `/api/live` SSE stream, keeps a local mirror of the session
 * state (rows, email details, preview, page log, queries) and renders:
 *   - a browser-style viewport for the page currently being fetched
 *   - a live action log
 *   - counters + progress
 *   - a spreadsheet-style Artists / Emails grid that mirrors the .xlsx
 *
 * All server/network strings are treated as untrusted: every value inserted
 * into the DOM goes through `esc()`, and every URL through `safeUrl()`.
 */
(function () {
  "use strict";

  /* ------------------------------------------------------------------ consts */
  const CATEGORIES = [
    { id: "spotify", label: "Spotify" },
    { id: "instagram", label: "Instagram" },
    { id: "twitter", label: "Twitter / X" },
    { id: "youtube", label: "YouTube" },
    { id: "bandcamp", label: "Bandcamp" },
    { id: "soundcloud", label: "SoundCloud" },
    { id: "linkinbio", label: "Link-in-bio" },
    { id: "facebook", label: "Facebook" },
    { id: "audiomack", label: "Audiomack" },
    { id: "reverbnation", label: "ReverbNation" },
    { id: "epk", label: "EPK" },
    { id: "websites", label: "Websites" },
    { id: "genre_regional", label: "Genre / regional" },
  ];
  const DEFAULT_CATEGORIES = ["spotify", "instagram", "twitter", "bandcamp", "linkinbio"];
  const TERMINAL = new Set(["completed", "failed", "stopped"]);
  const MAX_LOG_LINES = 400;
  const MAX_GRID_ROWS = 500;

  const STAGE_LABELS = {
    idle: "Idle",
    start: "Session initialising",
    batch: "Batch categories",
    category: "Category run",
    musicbrainz: "Verified indie directory",
    search: "Searching the web",
    navigate: "Opening page",
    fetch: "Extracting contacts",
    scraped: "Contact captured",
    gate: "Relevance gate",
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
    rows: [],
    rowKeys: new Set(),
    emails: [],
    emailIndex: new Map(),
    gatesSeen: 0,
    snapFiltered: 0,
    preview: null,
    pages: [],
    pageKeys: new Set(),
    queries: [],
    eventCount: 0,
    lastLog: "",
    streamErrors: 0,
    tab: "artists",
    search: "",
    follow: true,
    lastAddedKey: null,
    result: null,
    otherRunning: null,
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
    } catch (err) {
      /* not a URL */
    }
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

  function numOrNull(id) {
    const raw = val(id);
    if (!raw) return null;
    const n = Number(raw);
    return Number.isFinite(n) ? n : null;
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
    toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 5200);
  }

  async function errorText(res) {
    try {
      const body = await res.json();
      const detail = body && body.detail;
      if (typeof detail === "string") return detail;
      if (detail && detail.message) return detail.message;
      if (body && body.message) return body.message;
    } catch (err) {
      /* not JSON */
    }
    return res.statusText || `HTTP ${res.status}`;
  }

  /* ------------------------------------------------------------------ config */
  function renderCategoryChips() {
    const host = $("cfg-categories");
    if (!host) return;
    host.innerHTML = CATEGORIES.map((cat) => {
      const on = DEFAULT_CATEGORIES.includes(cat.id) ? " checked" : "";
      return `<label class="cfg-chip"><input type="checkbox" value="${esc(cat.id)}"${on} /> ${esc(cat.label)}</label>`;
    }).join("");
  }

  function readConfig() {
    const cats = Array.from(document.querySelectorAll("#cfg-categories input:checked")).map(
      (input) => input.value
    );
    // One user-facing number: how many NEW artists this run should add. Internal
    // budgets / rounds / page limits are derived from it so the form stays simple
    // (location / genres / cities / platforms + this count).
    const target = Math.max(1, num("cfg-target-new", 100));
    // The verified MusicBrainz directory (country=IN) is the reliable source of
    // genuine Indian independents; scale its budget to the target so it carries
    // its share of the run instead of a tiny fixed sample.
    const dirBudget = Math.min(50, Math.max(10, target));
    return {
      location: val("cfg-location") || "India",
      cities: splitList(val("cfg-cities")),
      genres: splitList(val("cfg-genres")),
      negatives: splitList(val("cfg-negatives")),
      categories: cats.length ? cats : null,
      region: "in-en",
      base_per_query: 25,
      base_enrich: target,
      max_total: target,
      max_artists: target,
      max_web_pages: 6,
      target_new: target,
      max_rounds: 20,
      stall_limit: 3,
      max_listeners: numOrNull("cfg-listeners"),
      include_directory: checked("cfg-directory"),
      directory_country: val("cfg-dir-country") || "IN",
      directory_tags: splitList(val("cfg-dir-tags")),
      directory_limit: dirBudget,
      directory_max_enrich: dirBudget,
      include_wikidata: checked("cfg-wikidata"),
      reset_history: checked("cfg-reset"),
    };
  }

  /** Mirror a session's resolved config back into the form so a resumed run
   *  cannot be misread as "my settings were ignored". */
  function applyConfig(cfg) {
    if (!cfg || typeof cfg !== "object") return;
    const set = (id, value) => {
      const el = $(id);
      if (el) el.value = value == null ? "" : String(value);
    };
    const list = (value) => (Array.isArray(value) ? value.join(", ") : "");
    set("cfg-location", cfg.location);
    set("cfg-cities", list(cfg.cities));
    set("cfg-genres", list(cfg.genres));
    set("cfg-negatives", list(cfg.negatives));
    set("cfg-per-query", cfg.base_per_query);
    set("cfg-enrich", cfg.base_enrich);
    set("cfg-max-total", cfg.max_total);
    set("cfg-max-artists", cfg.max_artists);
    set("cfg-web-pages", cfg.max_web_pages);
    set("cfg-target-new", cfg.target_new);
    set("cfg-max-rounds", cfg.max_rounds);
    set("cfg-stall-limit", cfg.stall_limit);
    set("cfg-listeners", cfg.max_listeners);
    set("cfg-dir-country", cfg.directory_country);
    set("cfg-dir-tags", list(cfg.directory_tags));
    set("cfg-dir-limit", cfg.directory_limit);
    set("cfg-dir-enrich", cfg.directory_max_enrich);

    if (Array.isArray(cfg.categories)) {
      document.querySelectorAll("#cfg-categories input").forEach((input) => {
        input.checked = cfg.categories.includes(input.value);
      });
    }
    const mark = (id, on) => {
      const el = $(id);
      if (el) el.checked = !!on;
    };
    mark("cfg-directory", cfg.include_directory);
    mark("cfg-wikidata", cfg.include_wikidata);
    mark("cfg-reset", cfg.reset_history);
  }

  /* ------------------------------------------------------------------ stream */
  function closeStream() {
    if (state.es) {
      try {
        state.es.close();
      } catch (err) {
        /* already closed */
      }
      state.es = null;
    }
  }

  function attach(sessionId, mirrorConfig = true) {
    if (!sessionId) return;
    closeStream();
    state.sid = sessionId;
    state.streamErrors = 0;
    setUrlParam(sessionId);
    const picker = $("session-select");
    if (picker) picker.value = sessionId;
    if (!isTerminal(state.status)) setStatus("running");

    fetch(`/api/live/${encodeURIComponent(sessionId)}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((snap) => {
        if (snap && state.sid === sessionId) {
          hydrate(snap, mirrorConfig);
          render();
        }
      })
      .catch(() => {
        /* stream replay still rebuilds the view */
      });

    const es = new EventSource(`/api/live/${encodeURIComponent(sessionId)}/events`);
    state.es = es;

    es.onopen = () => {
      state.streamErrors = 0;
    };

    es.onmessage = (message) => {
      let payload;
      try {
        payload = JSON.parse(message.data);
      } catch (err) {
        return;
      }
      if (payload && typeof payload === "object") handleEvent(payload);
    };

    es.onerror = () => {
      if (isTerminal(state.status)) {
        closeStream();
        return;
      }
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

      case "scraped":
        addRow(data);
        appendLog(stage, ev.message || "");
        renderStatus();
        renderGrid();
        break;

      case "gate":
        state.gatesSeen += 1;
        appendLog("gate", ev.message || data.name || "");
        renderStatus();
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
  function hydrate(snap, mirrorConfig = true) {
    if (!snap) return;
    if (snap.status) state.status = snap.status;
    if (snap.stage) state.stage = snap.stage;
    if (snap.message) state.message = snap.message;
    if (typeof snap.percent === "number") state.percent = snap.percent;
    if (snap.category) state.category = snap.category;
    // Only mirror the resolved config when resuming an existing run — never on a
    // fresh start, so the user's typed values are not overwritten by clamping.
    if (snap.config && mirrorConfig) applyConfig(snap.config);

    const started = Number(snap.started_at) * 1000;
    if (Number.isFinite(started) && started > 0) state.startedAtMs = started;
    state.finishedAtMs = snap.finished_at ? Number(snap.finished_at) * 1000 : null;

    const counts = snap.counts || {};
    state.snapFiltered = Math.max(state.snapFiltered, Number(counts.filtered) || 0);

    (snap.rows || []).forEach((row) => {
      if (row && typeof row === "object") addRow({ row, emails: null }, true);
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
  function rowKey(row) {
    return [row["Artist Name"], row["Profile URL"], row["Source Platform"]]
      .map((part) => String(part == null ? "" : part))
      .join("|");
  }

  function addRow(data, silent) {
    const row = data.row || {};
    const key = rowKey(row);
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

  function addEmailRows(row, details, emails) {
    const artist = String(row["Artist Name"] || "");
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
      const key = `${artist}|${email.toLowerCase()}`;
      const detail = byEmail.get(email.toLowerCase()) || null;
      const foundOn = detail && Array.isArray(detail.sources)
        ? Array.from(new Set(detail.sources.map((s) => s && s.platform).filter(Boolean))).join(", ")
        : String(row["Email Sources"] || "");
      const entry = {
        artist,
        email,
        role: (detail && detail.role) || String(row["Top Role"] || ""),
        score: detail && detail.score != null ? detail.score : "",
        foundOn,
        source: String(row["Source Platform"] || ""),
        url: String(row["Profile URL"] || ""),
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
  /** Paint every panel from the current local state. */
  function render() {
    renderStatus();
    renderViewport();
    renderPages();
    renderGrid();
  }

  /* ------------------------------------------------------------------ render: status */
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
        ? `${label} · ${state.category}`
        : label;
    }

    const catEl = $("progress-category");
    if (catEl) catEl.textContent = state.category || "—";

    const msgEl = $("progress-message");
    if (msgEl) {
      const msg = oneLine(state.message);
      msgEl.textContent = msg || (state.status === "idle"
        ? "Waiting for a run — configure the scrape above and press Start live scrape."
        : "Working…");
    }

    $("count-artists").textContent = numFmt(state.rows.length);
    $("count-emails").textContent = numFmt(state.emails.length);
    $("count-filtered").textContent = numFmt(Math.max(state.gatesSeen, state.snapFiltered));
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
        ? "An opportunity run is in progress — stop it before starting an artist run."
        : "Start a live artist scrape";
    }
    if (stopBtn) stopBtn.disabled = !running || !state.sid;
    if (clearBtn) clearBtn.disabled = running;
    if (downloadBtn) downloadBtn.disabled = !state.sid;

    const hint = $("cfg-hint");
    if (hint) {
      hint.textContent = blocked
        ? `Opportunity run ${state.otherRunning.id} is in progress — one global run at a time. Stop it to enable this module.`
        : "No keys required · HTTP fetches stream into the preview panel";
    }

    const live = $("omnibox-live");
    if (live) live.hidden = !running;

    renderElapsed();
  }

  function renderElapsed() {
    const el = $("progress-elapsed");
    if (!el) return;
    if (!state.startedAtMs) {
      el.textContent = "00:00";
      return;
    }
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
      if (statusPill) {
        statusPill.textContent = "idle";
        statusPill.dataset.state = "idle";
      }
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
    if (statusPill) {
      statusPill.textContent = preview.status || "ok";
      statusPill.dataset.state = stateName;
    }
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
        faviconEl.onerror = () => {
          faviconEl.hidden = true;
        };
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
        image.onerror = () => {
          hero.hidden = true;
        };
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
    const artist = String(row["Artist Name"] || "artist");
    emailsEl.hidden = false;
    emailsEl.innerHTML = `<span class="vp-email">${esc(artist)} → ${list.length} email${list.length === 1 ? "" : "s"}</span>`;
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
      const ok = /^(ok|spotify-waterfall)/i.test(page.status);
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
        `Artists: <b>${esc(numFmt(totals.total_artists))}</b> · Emails: <b>${esc(numFmt(totals.total_emails))}</b>`
        + (Array.isArray(totals.categories) ? ` · Categories: <b>${esc(totals.categories.length)}</b>` : "")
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
  function gridArtists() {
    const needle = state.search.toLowerCase();
    return state.rows.filter((row) => {
      if (!needle) return true;
      return [
        row["Artist Name"], row["Source Platform"], row["Emails"], row["Location"],
        row["Tier"], row["Matched Query"], row["Profile URL"],
      ].some((value) => String(value || "").toLowerCase().includes(needle));
    });
  }

  function gridEmails() {
    const needle = state.search.toLowerCase();
    return state.emails.filter((row) => {
      if (!needle) return true;
      return [row.artist, row.email, row.role, row.foundOn, row.source]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  }

  function renderGrid() {
    const thead = $("grid-thead");
    const tbody = $("grid-tbody");
    const empty = $("grid-empty");
    const wrap = $("grid-wrap");
    if (!thead || !tbody) return;

    const artistsCount = state.rows.length;
    const emailsCount = state.emails.length;
    $("tab-count-artists").textContent = numFmt(artistsCount);
    $("tab-count-emails").textContent = numFmt(emailsCount);

    const isArtists = state.tab === "artists";
    const rows = isArtists ? gridArtists() : gridEmails();
    const truncated = rows.length > MAX_GRID_ROWS;
    const visible = truncated ? rows.slice(-MAX_GRID_ROWS) : rows;

    thead.innerHTML = isArtists
      ? `<tr>
           <th style="width:44px">#</th>
           <th>Artist</th>
           <th>Platform</th>
           <th>Emails</th>
           <th>Tier</th>
           <th>Location</th>
           <th style="text-align:right">Listeners</th>
           <th>Profile</th>
         </tr>`
      : `<tr>
           <th>Artist</th>
           <th>Email</th>
           <th>Role</th>
           <th style="text-align:right">Score</th>
           <th>Found on</th>
           <th>Discovery</th>
         </tr>`;

    if (!visible.length) {
      tbody.innerHTML = "";
      if (empty) empty.hidden = false;
    } else {
      if (empty) empty.hidden = true;
      tbody.innerHTML = isArtists
        ? visible.map((row, index) => renderArtistRow(row, index + 1, rowKey(row))).join("")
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

  function renderArtistRow(row, index, key) {
    const name = String(row["Artist Name"] || "—");
    const platform = String(row["Source Platform"] || "");
    const emailList = String(row["Emails"] || "").split(/\n+/).filter(Boolean);
    const location = String(row["Location"] || "");
    const tier = String(row["Tier"] || "");
    const query = String(row["Matched Query"] || "");
    const profile = safeUrl(row["Profile URL"]);

    const emailsCell = emailList.length
      ? `<span class="email-count">${esc(emailList.length)}</span>
         <div class="c-dim">${esc(emailList[0])}${emailList.length > 1 ? ` +${emailList.length - 1}` : ""}</div>`
      : '<span class="email-count zero">0</span>';

    const newClass = key === state.lastAddedKey ? " is-new" : "";

    return `<tr class="${newClass.trim()}">
      <td class="c-dim c-num">${esc(index)}</td>
      <td class="c-name">${esc(name)}${query ? `<div class="c-dim">${esc(query.slice(0, 70))}</div>` : ""}</td>
      <td>${platform ? `<span class="plat-tag">${esc(platform)}</span>` : "—"}</td>
      <td>${emailsCell}</td>
      <td>${tier ? `<span class="tier-tag" data-tier="${esc(tier)}">${esc(tier)}</span>` : "—"}</td>
      <td class="c-dim">${esc(location || "—")}</td>
      <td class="c-num">${esc(numFmt(row["Monthly Listeners"]))}</td>
      <td>${profile ? `<a href="${esc(profile)}" target="_blank" rel="noopener noreferrer">open ↗</a>` : "—"}</td>
    </tr>`;
  }

  function renderEmailRow(row) {
    const profile = safeUrl(row.url);
    return `<tr>
      <td class="c-name">${esc(row.artist || "—")}</td>
      <td class="c-email">${profile ? `<a href="${esc(profile)}" target="_blank" rel="noopener noreferrer">${esc(row.email)}</a>` : esc(row.email)}</td>
      <td class="c-dim">${esc(row.role || "—")}</td>
      <td class="c-num">${esc(row.score === "" ? "—" : row.score)}</td>
      <td class="c-dim">${esc(row.foundOn || "—")}</td>
      <td>${row.source ? `<span class="plat-tag">${esc(row.source)}</span>` : "—"}</td>
    </tr>`;
  }

  /* ------------------------------------------------------------------ actions */
  let starting = false;
  async function startRun() {
    if (starting || state.status === "running") return;
    if (state.otherRunning) {
      toast(`Opportunity run ${state.otherRunning.id} is in progress — stop it first.`, true);
      return;
    }
    const cfg = readConfig();
    if (!cfg.categories) {
      toast("No categories ticked — running every curated category.");
    }
    starting = true;
    const startBtn = $("btn-start");
    if (startBtn) startBtn.disabled = true;
    try {
      const res = await fetch("/api/live/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(cfg),
      });
      if (!res.ok) {
        const info = await res.json().catch(() => null);
        const detail = info && info.detail;
        if (res.status === 409 && detail && detail.session_id) {
          if (detail.kind && detail.kind !== "artist") {
            // The opportunity module owns the single global run slot — disable.
            state.otherRunning = { id: detail.session_id, kind: detail.kind };
            renderStatus();
            toast(detail.message || "Another module is running.", true);
            return;
          }
          // A run is already going: follow it instead of starting a second one.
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
          ? detail
          : (detail && detail.message) || (info && info.message) || res.statusText;
        throw new Error(message || `HTTP ${res.status}`);
      }
      const data = await res.json();

      resetView(false);
      state.sid = data.session_id;
      state.startedAtMs = Date.now();
      state.finishedAtMs = null;
      state.percent = 1;
      state.stage = "start";
      state.message = "Live scrape starting…";
      setStatus("running");
      render();
      attach(data.session_id, false);
      refreshSessions();
      toast(`Live session ${data.session_id} started.`);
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
      const res = await fetch(`/api/live/${encodeURIComponent(state.sid)}/stop`, { method: "POST" });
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
    link.href = `/api/live/${encodeURIComponent(state.sid)}/export.xlsx?t=${Date.now()}`;
    link.download = `live_${state.sid}.xlsx`;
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
    state.emails = [];
    state.emailIndex = new Map();
    state.gatesSeen = 0;
    state.snapFiltered = 0;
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
      const res = await fetch("/api/live/sessions");
      if (!res.ok) return;
      const data = await res.json();
      const list = Array.isArray(data.sessions) ? data.sessions : [];
      const current = state.sid || "";
      picker.innerHTML = '<option value="">— new run —</option>' + list.map((session) => {
        const artists = session.counts && session.counts.artists != null ? session.counts.artists : session.row_count || 0;
        const label = `${session.id} · ${session.status} · ${artists} artists`;
        return `<option value="${esc(session.id)}">${esc(label)}</option>`;
      }).join("");
      if (current && list.some((s) => s.id === current)) picker.value = current;
    } catch (err) {
      /* picker is a convenience; ignore */
    }
  }

  function setUrlParam(sid) {
    try {
      const url = new URL(window.location.href);
      if (sid) url.searchParams.set("session", sid);
      else url.searchParams.delete("session");
      window.history.replaceState({}, "", url);
    } catch (err) {
      /* history unavailable */
    }
  }

  /** Cross-module guard: while an opportunity run owns the single global slot,
   *  disable Start here. Polls the opportunity sessions endpoint when idle. */
  async function checkOtherModule() {
    if (state.status === "running") { state.otherRunning = null; renderStatus(); return; }
    try {
      const res = await fetch("/api/opportunities/live/sessions");
      if (!res.ok) return;
      const data = await res.json();
      const list = Array.isArray(data.sessions) ? data.sessions : [];
      const running = list.find((s) => s.status === "running");
      const next = running ? { id: running.id, kind: running.kind || "opportunity" } : null;
      const changed = (next && next.id) !== (state.otherRunning && state.otherRunning.id);
      state.otherRunning = next;
      if (changed) renderStatus();
    } catch (err) { /* guard is best-effort */ }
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
    renderCategoryChips();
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
      fetch("/api/live/sessions")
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
        .catch(() => {
          /* no sessions endpoint: stay idle */
        });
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

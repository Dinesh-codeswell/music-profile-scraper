"use strict";

/* ---------- state ---------- */
let provider = "spotify";
let current = null; // current ArtistProfile
let profileRaw = null;

/* ---------- helpers ---------- */
const $ = (id) => document.getElementById(id);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );

function fmt(n) {
  if (n == null) return "—";
  if (n >= 1e9) return (n / 1e9).toFixed(1) + "B";
  if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return String(n);
}

function fmtDuration(ms) {
  if (!ms) return "";
  const m = Math.floor(ms / 60000), s = Math.floor((ms % 60000) / 1000);
  return `${m}:${String(s).padStart(2, "0")}`;
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let detail = {};
    try { detail = (await res.json()).detail || {}; } catch { /* ignore */ }
    throw new Error(detail.message || detail.code || `HTTP ${res.status}`);
  }
  return res.json();
}

/* ---------- provider tabs ---------- */
document.querySelectorAll(".provider-tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    provider = tab.dataset.provider;
    document.querySelectorAll(".provider-tab").forEach((t) => t.classList.toggle("active", t === tab));
    updateHint();
    loadEngineNote();
  });
});

const SOCIAL_PROVIDERS = ["instagram", "facebook", "youtube", "twitter", "soundcloud"];

function updateHint() {
  if (provider === "fused") {
    $("hint").innerHTML = '<b>⚡ Fused Mode:</b> Paste a Spotify link, Apple Music link, or artist name. We automatically cross-enrich genres from Apple Music with audience reach &amp; audio previews from Spotify.';
  } else if (provider === "spotify") {
    $("hint").innerHTML = 'Paste e.g. <code>https://open.spotify.com/artist/4tZwfgrHOc3mvqYlEYSvVi</code> or an artist name. Genres are not exposed by Spotify — use the ⚡ Fused or Apple pill for genre.';
  } else if (provider === "apple") {
    $("hint").innerHTML = 'Paste e.g. <code>https://music.apple.com/us/artist/dermot-kennedy/1082836810</code>, a bare iTunes artist id, or an artist name.';
  } else if (provider === "instagram") {
    $("hint").innerHTML = 'Paste an Instagram URL, <code>@handle</code>, or bare username (e.g. <code>arijitsingh</code>) — or an artist name to auto-find all their socials. Grids are login-walled; profile + reels work logged out.';
  } else if (provider === "facebook") {
    $("hint").innerHTML = 'Paste a Facebook page URL or the page username — or an artist name to auto-find all their socials. Followers arrive rounded (e.g. <code>28M followers</code>).';
  } else if (provider === "youtube") {
    $("hint").innerHTML = 'Paste a YouTube channel URL, <code>UC...</code> id, or <code>@handle</code> — or an artist name to auto-find all their socials. Subscribers rounded to 3 sig figs on the free path.';
  } else if (provider === "twitter") {
    $("hint").innerHTML = 'Paste a Twitter/X URL or <code>@handle</code> — or an artist name to auto-find all their socials. No free scraper is wired yet; the derived handle is shown as a clickable link to x.com.';
  } else if (provider === "soundcloud") {
    $("hint").innerHTML = 'Paste a SoundCloud URL or artist name — or an artist name to auto-find all their socials. No free scraper is wired yet; the derived handle is shown as a clickable link to soundcloud.com.';
  }
}

async function loadEngineNote() {
  try {
    const data = await api("/api/providers");
    const p = data.providers[provider];
    $("engine-note").textContent = p ? `${p.engine}` : "";
  } catch { /* noop */ }
}

/* ---------- fetch flow ---------- */
$("fetch-btn").addEventListener("click", doFetch);
$("query").addEventListener("keydown", (e) => { if (e.key === "Enter") doFetch(); });
$("clear-btn").addEventListener("click", () => { $("query").value = ""; });

async function doFetch() {
  const query = $("query").value.trim();
  if (!query) return;
  setBusy(true);
  hideError();
  $("candidates").hidden = true;
  $("candidates").innerHTML = "";
  try {
    // Social providers use /api/social/resolve; streaming providers use /api/import/resolve
    const resolveUrl = SOCIAL_PROVIDERS.includes(provider)
      ? "/api/social/resolve"
      : "/api/import/resolve";
    let resolved;
    try {
      resolved = await api(resolveUrl, {
        method: "POST",
        body: JSON.stringify({ provider, query }),
      });
    } catch (resolveErr) {
      // Social providers reject non-handle shapes (e.g. a spaced artist name)
      // with a 400 — that is exactly the "this is a name, not a handle" case,
      // so fall back to the Spotify-anchored cross-platform lookup.
      if (SOCIAL_PROVIDERS.includes(provider)) {
        setBusy(false);
        await findArtistSocials(query);
        return;
      }
      throw resolveErr;
    }
    if (!resolved.resolved) {
      if (resolved.candidates && resolved.candidates.length > 1) {
        renderCandidates(resolved.candidates, resolved.provider);
        setBusy(false);
        return;
      }
      // Social providers have no name search of their own — an unresolved
      // query is likely an artist name. Fall back to the Spotify-anchored
      // cross-platform resolver so the user still sees every known handle
      // (Instagram/Facebook fetched; X/SoundCloud shown as unsupported
      // markers; YouTube as confirmable candidates).
      if (SOCIAL_PROVIDERS.includes(provider)) {
        setBusy(false);
        await findArtistSocials(query);
        return;
      }
      throw new Error(`No match found for "${query}"`);
    }
    await fetchProfile(resolved.id, resolved.name, resolved.url, resolved.provider);
  } catch (err) {
    showError(err.message);
  }
  setBusy(false);
}

function renderCandidates(candidates, candidateProvider) {
  const box = $("candidates");
  box.innerHTML = "<p class='muted small'>Multiple matches — pick one:</p>";
  candidates.forEach((c) => {
    const row = document.createElement("div");
    row.className = "candidate-row";
    const img = c.image_url ? `<img src="${esc(c.image_url)}" alt="" onerror="this.style.visibility='hidden'" />` : "<img alt='' />";
    row.innerHTML = `${img}<div><div class="candidate-name">${esc(c.name)}</div>
      <div class="candidate-meta">${esc([c.genre, c.country].filter(Boolean).join(" · ") || "—")}</div></div>`;
    row.addEventListener("click", async () => {
      box.hidden = true;
      setBusy(true);
      try { await fetchProfile(c.id, c.name, c.url, candidateProvider); } catch (err) { showError(err.message); }
      setBusy(false);
    });
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    box.appendChild(row);
  });
  box.hidden = false;
}

async function fetchProfile(id, name, url, activeProvider) {
  const effProv = activeProvider || provider;
  const isFused = provider === "fused";

  // Twitter/SoundCloud have no free fetch path — route to the cross-platform
  // lookup so the derived handle is shown with its clickable link.
  if ((effProv === "twitter" || effProv === "soundcloud") && !isFused) {
    const query = name || id;
    try {
      const artistData = await api("/api/social/artist?name=" + encodeURIComponent(query));
      renderArtistSocials(artistData, query);
      $("results").scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    } catch (err) {
      showError(err.message);
      return;
    }
  }

  let endpoint;
  if (isFused) {
    endpoint = `/api/import/fusion/${effProv === "fused" ? "spotify" : effProv}/${encodeURIComponent(id)}`;
  } else if (SOCIAL_PROVIDERS.includes(effProv)) {
    endpoint = `/api/social/${effProv}/${encodeURIComponent(id)}`;
  } else {
    endpoint = `/api/import/${effProv}/${encodeURIComponent(id)}`;
  }

  const data = await api(endpoint);
  current = data;
  profileRaw = data;

  if (SOCIAL_PROVIDERS.includes(data.provider || effProv)) {
    renderSocialProfile(data);
  } else {
    render(data, { name, url });
  }
  $("results").scrollIntoView({ behavior: "smooth", block: "start" });
}

/* ---------- refresh / raw / apply / fusion ---------- */
// The refresh button lives in the streaming layout's static HTML, which
// renderSocialProfile() replaces; re-wire it after any innerHTML swap.
function wireRefreshButton() {
  const btn = $("refresh-btn");
  if (!btn || btn.dataset.wired) return;
  btn.dataset.wired = "1";
  btn.addEventListener("click", async () => {
    if (!current) return;
    setBusy(true);
    try {
      const isSocial = SOCIAL_PROVIDERS.includes(current.provider);
      const refreshUrl = isSocial
        ? "/api/social/resolve"
        : "/api/import/refresh";
      const data = await api(refreshUrl, {
        method: "POST",
        body: JSON.stringify({ provider: current.provider, query: current.id }),
      });
      current = data;
      profileRaw = data;
      if (isSocial) {
        renderSocialProfile(data);
      } else {
        render(data, { name: data.name, url: data.url });
      }
    } catch (err) { showError(err.message); }
    setBusy(false);
  });
}
wireRefreshButton();

$("fuse-btn").addEventListener("click", async () => {
  if (!current) return;
  setBusy(true);
  try {
    const data = await api(`/api/import/fusion/${current.provider}/${encodeURIComponent(current.id)}`);
    current = data;
    profileRaw = data;
    render(data, { name: data.name, url: data.url });
  } catch (err) { showError(err.message); }
  setBusy(false);
});

$("toggle-raw").addEventListener("click", () => {
  $("raw-panel").hidden = !$("raw-panel").hidden;
  $("toggle-raw").textContent = $("raw-panel").hidden ? "Raw JSON" : "Hide JSON";
});

$("apply-btn").addEventListener("click", async () => {
  try {
    const out = await api("/api/import/apply", {
      method: "POST",
      body: JSON.stringify({ provider: current.provider, id: current.id, confirmed_fields: [] }),
    });
    $("apply-output").textContent = JSON.stringify(out, null, 2);
    $("apply-output").hidden = false;
  } catch (err) { showError(err.message); }
});

const devPrevBtn = $("device-preview-btn");
if (devPrevBtn) {
  devPrevBtn.addEventListener("click", () => {
    if (window.DevicePreview && current.id) {
      DevicePreview.open({
        defaultTarget: "link",
        provider: current.provider,
        id: current.id,
      });
    }
  });
}

/* ---------- Spotify-anchored artist socials panel ---------- */
// Triggered when a social tab gets an unresolved query (an artist name).
// GET /api/social/artist?name=... derives handles from the artist's Spotify
// external_links: Instagram/Facebook are fetched, X/Twitter + SoundCloud are
// surfaced as "unsupported" markers with the derived handle, YouTube comes
// back as candidates that need confirmation. Nothing is silently dropped.
const SOCIAL_PLATFORM_META = {
  instagram: { label: "Instagram", color: "#e1306c", url: (h) => `https://www.instagram.com/${h}/` },
  facebook: { label: "Facebook", color: "#1877f2", url: (h) => `https://www.facebook.com/${h}` },
  twitter: { label: "X / Twitter", color: "#0f172a", url: (h) => `https://x.com/${h}` },
  soundcloud: { label: "SoundCloud", color: "#ff5500", url: (h) => `https://soundcloud.com/${h}` },
  youtube: { label: "YouTube", color: "#ff0000", url: (h) => `https://www.youtube.com/${h.startsWith("UC") ? "channel/" : ""}${h}` },
};

async function findArtistSocials(name) {
  hideError();
  $("candidates").hidden = true;
  setBusy(true);
  try {
    const data = await api("/api/social/artist?name=" + encodeURIComponent(name));
    renderArtistSocials(data, name);
  } catch (err) {
    showError(err.message);
  }
  setBusy(false);
}

function renderArtistSocials(data, query) {
  $("results").hidden = false;
  $("toggle-raw").hidden = false;
  if (_STATIC_RESULTS_HTML === null) {
    _STATIC_RESULTS_HTML = $("results").innerHTML;
  }

  const anchor = data.anchor || {};
  const platforms = data.platforms || {};
  const ytCandidates = data.youtube_candidates || [];

  let html = '';
  html += `<div class="card artist-card">`;
  html += `<div class="artist-meta">`;
  html += `<div class="artist-name-row">`;
  html += `<h2>${esc(anchor.name || query)}</h2>`;
  html += `<span class="badge" data-provider="spotify" style="background:#1db954; color:white;">spotify anchor</span>`;
  html += `</div>`;
  html += `<p class="muted small">Handles derived from this artist's Spotify external links (best-effort). Fetchable platforms are linked below; platforms without a free scraper are shown with their handle — omitted data, never zeroed.</p>`;
  html += `<div class="artist-id-row">`;
  if (anchor.id) {
    html += `<span class="id-pill"><span class="id-label">Spotify ID:</span> <span class="mono">${esc(anchor.id)}</span></span>`;
  }
  html += `<a href="https://open.spotify.com/artist/${encodeURIComponent(anchor.id || "")}" target="_blank" rel="noopener" class="artist-source-link">open Spotify ↗</a>`;
  html += `</div>`;
  if (anchor.note) {
    html += `<p class="muted small">${esc(anchor.note)}</p>`;
  }
  html += `</div>`;
  html += `</div>`;

  // Platform cards grid
  html += `<div class="card section wide">`;
  html += `<h3>Derived socials <span class="tag">${Object.keys(platforms).length + (ytCandidates.length ? 1 : 0)} platforms</span></h3>`;
  html += `<div class="socials-grid">`;

  for (const [key, p] of Object.entries(platforms)) {
    const meta = SOCIAL_PLATFORM_META[key] || { label: key, color: "#555", url: () => "#" };
    const unsupported = p.status === "unsupported";
    const failed = p.status === "not_found" || p.status === "error";

    html += `<div class="social-card${unsupported ? " social-card-unsupported" : ""}"${unsupported ? "" : ` style="border-left:6px solid ${meta.color}"`}>`;
    html += `<div class="social-card-head">`;
    html += `<span class="social-card-title">${esc(meta.label)}</span>`;
    if (unsupported) {
      html += `<span class="badge badge-ghost">no free source</span>`;
    } else if (failed) {
      html += `<span class="badge badge-ghost">${p.status === "not_found" ? "not found" : "error"}</span>`;
    } else {
      html += `<span class="badge" style="background:${meta.color}; color:white;">resolved</span>`;
    }
    html += `</div>`;

    if (!failed && p.handle) {
      html += `<a class="social-handle" href="${esc(meta.url(p.handle))}" target="_blank" rel="noopener">@${esc(p.handle)} ↗</a>`;
    } else if (p.handle) {
      html += `<span class="social-handle">@${esc(p.handle)}</span>`;
    }

    if (!failed && !unsupported) {
      if (p.name) html += `<div class="social-name">${esc(p.name)}</div>`;
      if (p.followers != null || p.followers_raw) {
        const disp = p.followers_approx && p.followers_raw ? esc(p.followers_raw) : fmt(p.followers);
        html += `<div class="social-followers"><b>${disp}</b> followers${p.followers_approx ? " (approx)" : ""}</div>`;
      }
      if (p.is_verified) html += `<div class="social-verified">✓ verified</div>`;
    }

    if (unsupported && p.note) {
      html += `<p class="social-note">${esc(p.note)}</p>`;
    }
    if (failed && p.error) {
      html += `<p class="social-note">${esc(p.error)}</p>`;
    }

    if (!failed && !unsupported && p.handle) {
      html += `<button class="action-btn action-btn-outline social-open-btn" data-provider="${esc(key)}" data-handle="${esc(p.handle)}">open profile ↗</button>`;
    }
    html += `</div>`;
  }

  if (ytCandidates.length) {
    const meta = SOCIAL_PLATFORM_META.youtube;
    html += `<div class="social-card" style="border-left:6px solid ${meta.color}">`;
    html += `<div class="social-card-head">`;
    html += `<span class="social-card-title">YouTube</span>`;
    html += `<span class="badge badge-ghost">needs confirmation</span>`;
    html += `</div>`;
    html += `<p class="social-note">No YouTube anchor on Spotify — pick the right channel:</p>`;
    for (const c of ytCandidates) {
      html += `<button class="action-btn action-btn-outline social-open-btn" data-provider="youtube" data-handle="${esc(c.id)}">${esc(c.name || c.id)} ↗</button>`;
    }
    html += `</div>`;
  }

  if (!Object.keys(platforms).length && !ytCandidates.length) {
    html += `<p class="muted">No social links found on the artist's Spotify profile — paste individual handles on the provider tabs above.</p>`;
  }

  html += `</div>`;
  html += `</div>`;

  $("results").innerHTML = html;
  $("results").scrollIntoView({ behavior: "smooth", block: "start" });

  // Wire "open profile" buttons -> switch tab + fetch that handle
  document.querySelectorAll(".social-open-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      provider = btn.dataset.provider;
      document.querySelectorAll(".provider-tab").forEach((t) => t.classList.toggle("active", t.dataset.provider === provider));
      $("query").value = btn.dataset.handle;
      updateHint();
      loadEngineNote();
      doFetch();
    });
  });

  // Raw JSON
  $("raw").textContent = JSON.stringify(data, null, 2);
}

/* ---------- social profile rendering ---------- */
// The streaming layout's skeleton (avatar/artist-name/... nodes) is static HTML
// inside #results. renderSocialProfile() replaces #results' content, so we
// snapshot the skeleton once and restore it in render() when the user switches
// back to a streaming provider after viewing a social profile.
let _STATIC_RESULTS_HTML = null;

function renderSocialProfile(p) {
  $("results").hidden = false;
  $("toggle-raw").hidden = false;

  // Clear streaming-specific sections, show social card
  if (_STATIC_RESULTS_HTML === null) {
    _STATIC_RESULTS_HTML = $("results").innerHTML;
  }
  $("results").innerHTML = "";

  let html = '';

  // Avatar
  const avatarUrl = p.avatar_url || "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E%3Crect fill='%23f4ede9' width='140' height='140'/%3E%3C/svg%3E";
  html += `<div class="avatar-wrap"><img src="${esc(avatarUrl)}" alt="${esc(p.name)}" onerror="this.style.opacity='0.25'" /></div>`;

  // Name + badges
  html += `<div class="artist-meta">`;
  html += `<div class="artist-name-row">`;
  html += `<h2>${esc(p.name)}</h2>`;
  html += `<span class="badge" data-provider="${esc(p.provider)}" style="background:${p.provider === 'instagram' ? '#e1306c' : p.provider === 'facebook' ? '#1877f2' : '#ff0000'}; color:white;">${esc(p.provider)}</span>`;
  if (p.is_verified) {
    html += `<span class="badge badge-fused">✓ Verified</span>`;
  }
  html += `<span class="badge badge-ghost" hidden>cached</span>`;  // cache_hit not wired yet on social
  html += `</div>`;

  // ID + URL
  html += `<div class="artist-id-row">`;
  html += `<span class="id-pill"><span class="id-label">ID:</span> <span class="mono">${esc(p.id)}</span></span>`;
  html += `<a href="${esc(p.url)}" target="_blank" rel="noopener" class="artist-source-link">open profile ↗</a>`;
  html += `</div>`;

  // Action toolbar: refresh only (no fuse/epk/embed for social)
  html += `<div class="artist-actions-toolbar">`;
  html += `<button id="refresh-btn" class="action-btn action-btn-outline">↻ Refresh</button>`;
  html += `</div>`;
  html += `</div>`;
  html += `</div>`;  // close artist-card

  // Follower block
  html += `<div class="card section">`;
  html += `<h3>Followers</h3>`;
  const followersDisplay = p.followers_approx && p.followers_raw
    ? esc(p.followers_raw)
    : p.followers != null ? fmt(p.followers) : "—";
  html += `<div class="kv-list">`;
  html += `<span class="k">Followers</span><span class="v"><b>${followersDisplay}</b></span>`;
  if (p.fetched_at) {
    const d = new Date(p.fetched_at);
    html += `<span class="k">As of</span><span class="v">${d.toLocaleString()}</span>`;
  }
  if (p.followers_approx) {
    html += `<span class="k">Note</span><span class="v">Approximate (rounded by source)</span>`;
  }
  html += `</div>`;
  html += `</div>`;

  // Bio
  html += `<div class="card section">`;
  html += `<h3>Biography</h3>`;
  html += `<p class="bio">${p.bio ? esc(p.bio) : '<span class="muted">—</span>'}</p>`;
  html += `</div>`;

  // Category
  if (p.category) {
    html += `<div class="card section">`;
    html += `<h3>Category</h3>`;
    html += `<div class="kv-list"><span class="v">${esc(p.category)}</span></div>`;
    html += `</div>`;
  }

  // Platform extras
  const stats = p.stats || {};
  let extras = [];
  if (p.provider === "instagram") {
    if (stats.post_count != null) extras.push(["Posts", fmt(stats.post_count)]);
    if (stats.following_count != null) extras.push(["Following", fmt(stats.following_count)]);
    if (stats.account_type) extras.push(["Account type", esc(stats.account_type)]);
    if (stats.is_private != null) extras.push(["Private", stats.is_private ? "Yes" : "No"]);
  } else if (p.provider === "facebook") {
    if (stats.page_talking_count != null) extras.push(["Talking about", fmt(stats.page_talking_count)]);
    if (stats.is_business_page != null) extras.push(["Business page", stats.is_business_page ? "Yes" : "No"]);
    if (stats.page_creation_date) extras.push(["Created", esc(String(stats.page_creation_date))]);
  } else if (p.provider === "youtube") {
    if (stats.videos != null) extras.push(["Videos", fmt(stats.videos)]);
    if (stats.joined_date) extras.push(["Joined", esc(stats.joined_date)]);
    if (stats.handle_canonical) extras.push(["Canonical handle", esc(stats.handle_canonical)]);
  }

  if (extras.length) {
    html += `<div class="card section">`;
    html += `<h3>${p.provider === 'instagram' ? 'Account Details' : p.provider === 'facebook' ? 'Page Details' : 'Channel Details'}</h3>`;
    html += `<div class="kv-list">`;
    for (const [k, v] of extras) {
      html += `<span class="k">${k}</span><span class="v">${v}</span>`;
    }
    html += `</div>`;
    html += `</div>`;
  }

  // External links
  if (p.external_links && p.external_links.length) {
    html += `<div class="card section">`;
    html += `<h3>External Links</h3>`;
    html += `<div class="link-list">`;
    for (const l of p.external_links) {
      html += `<a href="${esc(l)}" target="_blank" rel="noopener">${esc(l)}</a>`;
    }
    html += `</div>`;
    html += `</div>`;
  }

  // Engagement card (Instagram only)
  if (p.provider === "instagram" && p.engagement && p.engagement.median_plays != null) {
    const eg = p.engagement;
    html += `<div class="card section" style="border:2px solid #e1306c">`;
    html += `<h3>Engagement <span class="tag">median-based</span></h3>`;
    html += `<div class="kv-list">`;
    html += `<span class="k">Avg. plays/reel</span><span class="v"><b>${fmt(eg.median_plays)}</b></span>`;
    html += `<span class="k">Engagement rate</span><span class="v"><b>${eg.er_pct != null ? eg.er_pct + '%' : '—'}</b></span>`;
    html += `<span class="k">Reels analyzed</span><span class="v">${eg.reels_analyzed} (${eg.window})</span>`;
    if (eg.pinned_excluded > 0) {
      html += `<span class="k">Pinned excluded</span><span class="v">${eg.pinned_excluded} reels</span>`;
    }
    html += `</div>`;
    html += `<p class="muted small" style="margin-top:8px">Median (not mean) across ${eg.window}. Pinned reels excluded — they are curated back-catalogue hits.</p>`;
    html += `</div>`;
  }

  // 30-day growth card (all social providers)
  if (p.growth_30d && p.growth_30d.followers_current != null) {
    const g = p.growth_30d;
    html += `<div class="card section">`;
    html += `<h3>30-Day Growth <span class="tag">${esc(g.source || 'snapshot_only')}</span></h3>`;
    html += `<div class="kv-list">`;
    if (g.followers_prev != null && g.delta_followers != null) {
      const deltaCls = g.delta_followers >= 0 ? 'v-positive' : 'v-negative';
      const sign = g.delta_followers >= 0 ? '+' : '';
      html += `<span class="k">Follower change</span><span class="v ${deltaCls}"><b>${sign}${fmt(g.delta_followers)}</b> (${g.delta_pct != null ? sign + g.delta_pct + '%' : '—'})</span>`;
      html += `<span class="k">Per-day est.</span><span class="v"><b>${fmt(g.per_day_est)}</b> / day</span>`;
    } else {
      html += `<span class="k">Follower change</span><span class="v"><span class="muted">First seen — no baseline yet</span></span>`;
    }
    html += `<span class="k">Followers now</span><span class="v"><b>${g.followers_current != null ? fmt(g.followers_current) : '—'}</b></span>`;
    html += `<span class="k">As of</span><span class="v">${p.fetched_at ? new Date(p.fetched_at).toLocaleString() : '—'}</span>`;
    html += `</div>`;
    html += `<p class="muted small" style="margin-top:8px">Rounded-source platforms (Facebook, YouTube free path) show approximate deltas. First fetch has no baseline — refresh after 30 days for a real trend.</p>`;
    html += `</div>`;
  }

  // Cover image (Facebook)
  if (p.cover_url) {
    html += `<div class="card section wide">`;
    html += `<h3>Cover Photo</h3>`;
    html += `<img src="${esc(p.cover_url)}" alt="Cover photo" style="width:100%;max-height:300px;object-fit:cover;border:2px solid black" onerror="this.style.display='none'" />`;
    html += `</div>`;
  }

  // Recent posts / reels embed widget (Instagram only)
  if (p.provider === "instagram" && p.recent_posts && p.recent_posts.length) {
    html += `<div class="card section wide">`;
    html += `<h3>Recent Posts <span class="tag">embed</span></h3>`;
    html += `<div class="post-grid">`;
    for (const post of p.recent_posts) {
      const dur = post.duration_seconds ? `${Math.floor(post.duration_seconds / 60)}:${(Math.floor(post.duration_seconds) % 60).toString().padStart(2, '0')}` : '';
      const likes = post.stats.like_count != null ? fmt(post.stats.like_count) : '—';
      const plays = post.stats.play_count != null ? fmt(post.stats.play_count) : (post.stats.view_count != null ? fmt(post.stats.view_count) : '—');
      // For Instagram reels, render an inline playable card. The primary
      // video source is the poster thumb + the CDN video_url already present in
      // the profile payload; /api/social/ig-media/{code} is used only as a
      // refresh path when playback fails or the user re-probes.
      const isIGReel = p.provider === 'instagram' && post.type === 'reel' && post.code;
      if (isIGReel) {
        html += `<div class="post-card" data-post-code="${esc(post.code)}">`;
        html += `<div class="post-video-shell">`;
        html += `<video class="post-video" preload="metadata" playsinline muted loop poster="${esc(post.thumbnail_url || '')}"></video>`;
        html += `<button class="post-play-btn" type="button" aria-label="Play reel"></button>`;
        html += `<div class="post-play-fallback" hidden>`;
        html += `<a href="${esc(post.link)}" target="_blank" rel="noopener" class="post-fallback-link">Open on Instagram ↗</a>`;
        html += `</div>`;
        html += `</div>`;
        html += `<div class="post-info">`;
        if (dur) html += `<span class="post-dur">${esc(dur)}</span>`;
        html += `<span class="post-code">${esc(post.code)}</span>`;
        if (post.caption) html += `<p class="post-cap">${esc(post.caption)}</p>`;
        html += `<div class="post-stats"><span>▶ ${plays}</span><span>♥ ${likes}</span></div>`;
        html += `</div>`;
        html += `</div>`;
        // Inline playback source of truth:
        // 1) video_url already in the profile payload (canonical CDN MP4)
        // 2) lazily re-resolved via /api/social/ig-reel/{code}?username=<h>
        //    (same get_reels source of truth, populated on first request)
        // 3) legacy /api/social/ig-media/{code} only for non-reel/partial cases
        // The primary path uses the payload's video_url directly so reels play
        // inline on the site instead of redirecting to instagram.com.
        const sourceVideoUrl = post.video_url;
        requestAnimationFrame(() => wireIGReel(post.code, sourceVideoUrl, post.thumbnail_url));
      } else {
        const thumb = post.thumbnail_url ? esc(post.thumbnail_url) : '';
        html += `<div class="post-card">`;
        if (thumb) {
          html += `<a href="${esc(post.link)}" target="_blank" rel="noopener" class="post-thumb-link"><img src="${thumb}" alt="" class="post-thumb" onerror="this.style.display='none'" /></a>`;
        }
        html += `<div class="post-info">`;
        if (dur) html += `<span class="post-dur">${esc(dur)}</span>`;
        html += `<a href="${esc(post.link)}" target="_blank" rel="noopener" class="post-link">${esc(post.code)} ↗</a>`;
        if (post.caption) html += `<p class="post-cap">${esc(post.caption)}</p>`;
        html += `<div class="post-stats"><span>▶ ${plays}</span><span>♥ ${likes}</span></div>`;
        html += `</div>`;
        html += `</div>`;
      }
    }
    html += `</div>`;
    html += `<p class="muted small" style="margin-top:8px">Last up to 5 public reels/posts. Instagram reels play inline when a public CDN source is available; otherwise use the Instagram link. Facebook/YouTube posts link out.</p>`;
    html += `</div>`;
  }

  $("results").innerHTML = html;

  // Wire refresh button (fresh element after the innerHTML swap)
  wireRefreshButton();

  // Show cache badge if cache hit
  if (p.cache_hit) {
    const badge = document.querySelector("#results .badge-ghost");
    if (badge) badge.hidden = false;
  }
}

// Per-reel media wiring: attach a playable <video> to the matching card.
// Primary source is the profile payload's video_url (already the canonical CDN
// MP4 from get_reels). If the profile payload did not include one, we re-resolve
// via /api/social/ig-reel/{code}?username=<h> (same source of truth, lazily
// populated), falling back to the legacy /api/social/ig-media/{code} probe only
// for non-reel/partial cases. Deduplicated via a weakmap so a card is wired once.
const _wiredCards = new WeakMap();
let _pendingReels = 0;

async function wireIGReel(code, srcVideoUrl, srcThumbUrl) {
  const card = document.querySelector('.post-card[data-post-code="' + esc(code) + '"]');
  if (!card || _wiredCards.has(card)) return;
  _wiredCards.set(card, true);

  const video = card.querySelector('video.post-video');
  if (!video) return;

  // Primary source: the video_url + thumbnail already in the profile payload.
  if (srcVideoUrl) {
    video.src = srcVideoUrl;
    if (srcThumbUrl) video.poster = srcThumbUrl;
    video.load();
    attachPlayButton(card, video);
    return;
  }

  // Re-resolve from the canonical shortcode->media map (same get_reels source).
  // The profile fetch has already run, so we can pass the username from the
  // current profile. If there is no current profile, degrade to the legacy probe.
  // NOTE: api() returns the parsed JSON body (and throws on non-2xx), so these
  // branches consume the object directly — no res.json() second unwrap.
  const username = (typeof current !== 'undefined' && current && current.handle) ? current.handle : null;
  _pendingReels++;
  try {
    let wireOk = false;
    let videoEl = video;

    // 1) canonical shortcode map from the profile scrape source of truth
    if (username) {
      try {
        const j = await api('/api/social/ig-reel/' + encodeURIComponent(code) + '?username=' + encodeURIComponent(username));
        if (j?.video_url) {
          videoEl.src = j.video_url;
          if (j.poster_url) videoEl.poster = j.poster_url;
          videoEl.load();
          wireOk = true;
        }
      } catch (reelErr) {
        // ig-reel returns 404 when the reel is not in the user's recent reels;
        // that is fine — fall through to the legacy probe, then to fallback.
      }
    }
    // 2) if the canonical map did not yield a playable URL, try the legacy
    //    best-effort web-page probe (still useful for non-reel/partial cases).
    if (!wireOk) {
      try {
        const j = await api('/api/social/ig-media/' + encodeURIComponent(code));
        if (j?.playable && j?.video_url) {
          videoEl.src = j.video_url;
          if (j.poster_url) videoEl.poster = j.poster_url;
          videoEl.load();
          wireOk = true;
        }
      } catch (mediaErr) { /* degrade below */ }
    }
    // 3) if neither route gave us a playable URL, degrade to the Instagram link.
    if (!wireOk) {
      showFallback(card);
    } else {
      attachPlayButton(card, videoEl);
    }
  } catch (err) {
    showFallback(card);
  } finally {
    _pendingReels--;
  }
}

function attachPlayButton(card, video) {
  const btn = card.querySelector('.post-play-btn');
  const fallback = card.querySelector('.post-play-fallback');
  if (!btn) return;
  btn.addEventListener('click', function (e) {
    e.stopPropagation();
    if (video.paused) {
      video.play();
      btn.classList.add('playing');
    } else {
      video.pause();
      btn.classList.remove('playing');
    }
  });
  video.addEventListener('play', function () { if (btn) btn.classList.add('playing'); }, false);
  video.addEventListener('pause', function () { if (btn) btn.classList.remove('playing'); }, false);
  video.addEventListener('ended', function () { if (btn) btn.classList.remove('playing'); }, false);
  video.addEventListener('error', function () { showFallback(card); }, true);
}

function showFallback(card) {
  const fallback = card.querySelector('.post-play-fallback');
  const btn = card.querySelector('.post-play-btn');
  if (fallback) fallback.hidden = false;
  if (btn) btn.style.display = 'none';
  const video = card.querySelector('video.post-video');
  if (video) video.remove();
}

/* ---------- rendering ---------- */
function render(p) {
  $("results").hidden = false;
  $("toggle-raw").hidden = false;

  // If a social profile previously replaced the streaming skeleton, restore it.
  if (!_STATIC_RESULTS_HTML && !$("avatar")) {
    $("results").innerHTML = _STATIC_RESULTS_HTML;
  }

  // header
  $("avatar").src = p.image_url || "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E%3Crect fill='%23f4ede9' width='140' height='140'/%3E%3C/svg%3E";
  $("avatar").onerror = () => { $("avatar").style.opacity = "0.25"; };
  $("artist-name").textContent = p.name;
  const badge = $("provider-badge");
  badge.textContent = p.provider === "apple" ? "Apple Music" : (p.provider === "spotify" ? "Spotify" : p.provider);
  badge.dataset.provider = p.provider;
  badge.removeAttribute("style");
  $("cache-badge").hidden = !p.cache_hit;
  $("artist-id").textContent = p.id;
  $("artist-link").href = p.url;
  $("artist-link").textContent = p.provider === "spotify" ? "open Spotify ↗" : "open Apple Music ↗";
  $("refresh-btn").style.display = "inline-flex";

  // Fused status and Provenance
  const isFused = Boolean(p.fused);
  const fusedBadge = $("fused-badge");
  if (fusedBadge) fusedBadge.hidden = !isFused;
  const provBox = $("fusion-provenance");
  if (provBox) {
    if (isFused && p.fusion_sources) {
      const src = p.fusion_sources;
      provBox.innerHTML = `<b>⚡ Cross-Platform Fused:</b> Genres from <b>${esc(src.genres || 'Apple Music')}</b> · Audience stats &amp; top cities from <b>${esc(src.stats || 'Spotify')}</b>`;
      provBox.hidden = false;
    } else {
      provBox.hidden = true;
    }
  }
  const fuseBtn = $("fuse-btn");
  if (fuseBtn) {
    if (isFused) {
      fuseBtn.style.display = "none";
    } else {
      fuseBtn.style.display = "inline-flex";
      fuseBtn.textContent = `⚡ Fuse with ${p.provider === 'spotify' ? 'Apple Music' : 'Spotify'}`;
    }
  }
  const epkBtn = $("epk-btn");
  if (epkBtn) {
    epkBtn.href = `/epk/${encodeURIComponent(p.provider)}/${encodeURIComponent(p.id)}`;
    epkBtn.style.display = "inline-flex";
  }
  const smartlinkBtn = $("smartlink-btn");
  if (smartlinkBtn) {
    smartlinkBtn.href = `/link/${encodeURIComponent(p.provider)}/${encodeURIComponent(p.id)}`;
    smartlinkBtn.style.display = "inline-flex";
  }
  const devPrevBtnEl = $("device-preview-btn");
  if (devPrevBtnEl) {
    devPrevBtnEl.style.display = "inline-flex";
  }

  $("stats-list").closest(".section").style.display = p.availability.stats ? "" : "none";

  // stat chips
  const chips = $("stat-chips");
  chips.innerHTML = "";
  const stats = [
    ["Followers", p.stats.followers],
    ["Monthly listeners", p.stats.monthly_listeners],
    ["World rank", p.stats.world_rank ? "#" + fmt(p.stats.world_rank) : null],
  ];
  stats.forEach(([label, val]) => {
    if (val == null) return;
    const chip = document.createElement("div");
    chip.className = "stat-chip";
    chip.innerHTML = `<b>${fmt(val)}</b>${esc(label)}`;
    chips.appendChild(chip);
  });

  // genre & region
  $("genre-region").innerHTML = kvRows([
    ["Genre", p.genres.length ? p.genres.join(", ") : "<span class='muted'>Not available on " + p.provider + " — use the other provider tab</span>"],
    ["Region hint", p.region_hint || "<span class='muted'>—</span>"],
    ["Concert-derived cities", p.events.filter((e) => e.city).map((e) => e.city).join(", ") || "<span class='muted'>—</span>"],
  ]);

  // bio
  $("bio-source").textContent = p.biography_source ? p.biography_source : "";
  $("bio").textContent = p.biography || "No curated biography available.";
  $("bio-warning").hidden = true;

  // stats list
  $("stats-list").innerHTML = kvRows(Object.entries(p.stats).map(([k, v]) => [k, fmt(v)]));

  // where they listen (top cities)
  const cities = p.top_cities || [];
  $("cities-count").textContent = cities.length ? `${cities.length} cities` : "";
  $("cities-list").closest(".section").style.display = cities.length ? "" : "none";
  $("cities-list").innerHTML = cities.length
    ? cities.map((c) => {
        const where = [c.city, c.country, c.region].filter(Boolean).join(", ");
        return kvRows([[where, `<b>${fmt(c.listeners)}</b>`]]);
      }).join("")
    : '<span class="muted">Not available on this provider</span>';

  // tracks
  const tcount = $("tracks-count");
  tcount.textContent = p.top_tracks.length ? `${p.top_tracks.length} tracks` : "none";
  $("tracks").innerHTML = p.top_tracks.length
    ? p.top_tracks.map((t) => `
        <div class="track">
          ${t.image_url ? `<img src="${esc(t.image_url)}" alt="" onerror="this.style.visibility='hidden'" />` : "<img alt='' />"}
          <div>
            <div class="track-name">${esc(t.name)}</div>
            <div class="track-meta">${esc(t.album || "")}${t.explicit ? " · <b>E</b>" : ""}${fmtDuration(t.duration_ms) ? " · " + fmtDuration(t.duration_ms) : ""}</div>
          </div>
          <div class="track-play">
            ${t.play_count ? `▶ ${fmt(t.play_count)}` : ""}
            ${t.preview_url ? `<audio controls preload="none" src="${esc(t.preview_url)}"></audio>` : ""}
          </div>
        </div>`).join("")
    : "<span class='muted'>No top tracks returned.</span>";

  // albums
  const acount = $("albums-count");
  acount.textContent = p.albums.length ? `${p.albums.length} releases` : "none";
  $("albums").innerHTML = p.albums.length
    ? p.albums.map((a) => `
        <div class="album">
          ${a.image_url ? `<img src="${esc(a.image_url)}" alt="" onerror="this.style.visibility='hidden'" />` : "<img alt='' />"}
          <div>
            <div class="album-name">${esc(a.name)}</div>
            <div class="album-meta">${esc([a.type, a.year].filter(Boolean).join(" · ") || "—")}</div>
          </div>
        </div>`).join("")
    : "<span class='muted'>No releases returned.</span>";

  // related
  const rcount = $("related-count");
  rcount.textContent = p.related_artists.length ? `${p.related_artists.length} artists` : "none";
  $("related").innerHTML = p.related_artists.length
    ? p.related_artists.map((r) => {
        const rawName = String(r.name || "").replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"');
        const words = rawName.trim().split(/\s+/);
        const initials = words.length >= 2 ? (words[0][0] + words[words.length - 1][0]).toUpperCase() : rawName.slice(0, 2).toUpperCase();
        const imgBlock = r.image_url
          ? `<img src="${esc(r.image_url)}" alt="${esc(rawName)}" onerror="this.parentElement.innerHTML='<span class=\\'related-avatar-fallback\\'>${esc(initials)}</span>'" />`
          : `<span class="related-avatar-fallback">${esc(initials || "♫")}</span>`;
        return `
          <div class="related-item">
            <div class="related-avatar-box">${imgBlock}</div>
            <div class="related-name">${esc(rawName)}</div>
          </div>`;
      }).join("")
    : "<span class='muted'>No similar artists found.</span>";

  // events
  const ecount = $("events-count");
  ecount.textContent = p.events.length ? `${p.events.length} events` : "none";
  $("events").innerHTML = p.events.length
    ? p.events.map((e) => `
        <div class="event">
          <div class="event-title">${esc(e.title)}</div>
          <div class="event-meta">${esc([e.city, e.start_date].filter(Boolean).join(" · ") || "—")}</div>
        </div>`).join("")
    : p.provider === "apple"
      ? "<span class='muted'>Not available on Apple Music — use the Spotify tab.</span>"
      : "<span class='muted'>No upcoming concerts found.</span>";

  // links
  $("links").innerHTML = p.external_links.length
    ? p.external_links.map((l) => `<a href="${esc(l)}" target="_blank" rel="noopener">${esc(l)}</a>`).join("")
    : "<span class='muted'>No external links on this provider.</span>";

  // banner
  const banners = p.banner_images || [];
  const bannerSec = $("banner-section");
  if (banners.length) {
    bannerSec.style.display = "";
    const best = banners.reduce((a, b) => (a.width || 0) > (b.width || 0) ? a : b, banners[0]);
    $("banner-preview").innerHTML = `<img src="${esc(best.url)}" alt="Profile banner" onerror="this.parentElement.style.display='none'" />`;
  } else {
    bannerSec.style.display = "none";
  }

  // gallery
  const gallery = p.gallery_images || [];
  const galSec = $("gallery-section");
  if (gallery.length) {
    galSec.style.display = "";
    $("gallery-count").textContent = `${gallery.length} photos`;
    $("gallery-grid").innerHTML = gallery.map((g) => `<img src="${esc(g.url)}" alt="Gallery" onerror="this.style.display='none'" />`).join("");
  } else {
    galSec.style.display = "none";
  }

  // credibility & collaboration
  const credRows = [];
  if (p.is_verified) credRows.push(["Verified", "<span style='color:var(--color-shop-violet)'>✓ Spotify Verified</span>"]);
  if (p.appears_on_count) credRows.push(["Appears On", fmt(p.appears_on_count) + " releases"]);
  if (p.featuring_count) credRows.push(["Featuring", fmt(p.featuring_count) + " collaborations"]);
  $("cred-collab").innerHTML = credRows.length ? kvRows(credRows) : '<span class="muted">—</span>';

  // pinned item
  const pinned = p.pinned_item;
  const pinSec = $("pinned-section");
  if (pinned && (pinned.name || pinned.comment)) {
    pinSec.style.display = "";
    $("pinned-item").innerHTML = `${pinned.image_url ? `<img src="${esc(pinned.image_url)}" alt="" onerror="this.style.display='none'" />` : ""}<div class="pin-info"><div class="pin-name">${esc(pinned.name || "—")}</div><div class="pin-comment">${esc(pinned.comment || "")}</div></div>`;
  } else {
    pinSec.style.display = "none";
  }

  // copyright
  const cpSec = $("copyright-section");
  if (p.copyright) {
    cpSec.style.display = "";
    $("copyright-text").textContent = p.copyright;
  } else {
    cpSec.style.display = "none";
  }

  // pre-fill preview
  renderPrefill(p.prefilled);

  // raw
  $("raw").textContent = JSON.stringify(p.raw ?? {}, null, 2);
  $("apply-output").hidden = true;

  // Fan Map & Tour Routing
  renderFanMapAndTour(p);

  // The skeleton may have been restored from the snapshot — re-bind controls
  // that live inside it (wired flags make double-binding impossible).
  wireRefreshButton();
}

let leafletMap = null;

async function renderFanMapAndTour(p) {
  const mapSec = $("geo-tour-section");
  if (!mapSec) return;

  if ((!p.top_cities || !p.top_cities.length) && (!p.events || !p.events.length)) {
    mapSec.style.display = "none";
    return;
  }
  mapSec.style.display = "block";

  try {
    const data = await api(`/api/geo/tour-analysis/${encodeURIComponent(p.provider)}/${encodeURIComponent(p.id)}`);
    
    // Tour insight banner
    const banner = $("tour-insight-banner");
    if (banner && data.insight_headline) {
      $("tour-insight-title").textContent = data.insight_headline;
      $("tour-insight-desc").textContent = data.insight_detail;
      banner.style.display = "flex";
    }

    // Render opportunities cards
    const oppsBox = $("tour-opportunities-box");
    if (oppsBox && data.opportunities && data.opportunities.length) {
      oppsBox.innerHTML = `
        <h4 style="font-size:13px; font-weight:700; margin:12px 0 8px; color:#0f172a">🎯 Identified Tour Opportunity Markets:</h4>
        <div class="tour-opps-grid">
          ${data.opportunities.slice(0, 4).map(opp => `
            <div class="tour-opp-card">
              <div style="display:flex; justify-content:space-between; align-items:center">
                <b>${esc(opp.city)}${opp.country ? ', ' + esc(opp.country) : ''}</b>
                <span class="tour-opp-tag">${esc(opp.opportunity_score)} Opportunity</span>
              </div>
              <div style="color:var(--color-shop-violet); font-weight:600; margin:4px 0">${fmt(opp.listeners)} monthly listeners</div>
              <div style="color:#64748b; font-size:11px">${esc(opp.recommended_capacity)}</div>
            </div>
          `).join('')}
        </div>
      `;
    } else if (oppsBox) {
      oppsBox.innerHTML = '<p class="small muted" style="margin-top:6px">No unserved tour markets detected — concerts cover audience concentrations.</p>';
    }

    // Leaflet Map
    if (typeof L !== "undefined") {
      const mapDiv = $("fan-map");
      if (leafletMap) {
        leafletMap.remove();
        leafletMap = null;
      }
      mapDiv.innerHTML = "";

      const firstCity = (data.cities || []).find(c => c.lat != null && c.lon != null);
      const defaultCenter = firstCity ? [firstCity.lat, firstCity.lon] : [20, 0];
      const defaultZoom = firstCity ? 4 : 2;

      leafletMap = L.map(mapDiv, { scrollWheelZoom: false }).setView(defaultCenter, defaultZoom);

      L.tileLayer("https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png", {
        attribution: '&copy; OpenStreetMap contributors &copy; CARTO',
        maxZoom: 18,
      }).addTo(leafletMap);

      const bounds = [];

      // Plot Audience Cities (pulsing violet circle markers)
      (data.cities || []).forEach(c => {
        if (c.lat != null && c.lon != null) {
          const latlng = [c.lat, c.lon];
          bounds.push(latlng);
          const radius = Math.max(12, Math.min(30, Math.sqrt(c.listeners || 1000) / 16));

          const circle = L.circleMarker(latlng, {
            radius: radius,
            color: "#8c52ff",
            weight: 2,
            fillColor: "#8c52ff",
            fillOpacity: 0.35,
          }).addTo(leafletMap);

          circle.bindPopup(`
            <div style="font-family:sans-serif; font-size:12px; line-height:1.4">
              <b style="font-size:13px">${esc(c.city)}</b><br>
              <span style="color:#8c52ff; font-weight:600">${fmt(c.listeners)} Monthly Listeners</span><br>
              <span style="color:#64748b">Audience Concentration</span>
            </div>
          `);
        }
      });

      // Plot Scheduled Concerts (Green circle pins)
      (data.events || []).forEach(ev => {
        if (ev.lat != null && ev.lon != null) {
          const latlng = [ev.lat, ev.lon];
          bounds.push(latlng);

          const marker = L.circleMarker(latlng, {
            radius: 8,
            color: "#10b981",
            weight: 3,
            fillColor: "#ffffff",
            fillOpacity: 1,
          }).addTo(leafletMap);

          marker.bindPopup(`
            <div style="font-family:sans-serif; font-size:12px; line-height:1.4">
              <span style="background:#dcfce7; color:#15803d; font-size:10px; font-weight:700; padding:2px 6px; border-radius:4px">CONCERT DATE</span><br>
              <b style="font-size:13px">${esc(ev.title)}</b><br>
              <span>${esc(ev.city || 'Venue')}</span><br>
              <span style="color:#64748b">${esc(ev.start_date || 'Upcoming')}</span>
            </div>
          `);
        }
      });

      if (bounds.length > 1) {
        leafletMap.fitBounds(bounds, { padding: [30, 30], maxZoom: 6 });
      }

      setTimeout(() => { if (leafletMap) leafletMap.invalidateSize(); }, 350);
    }
  } catch (err) {
    console.warn("Tour routing error:", err);
  }
}

// Embed Modal handlers
const embedBtn = $("embed-btn");
const embedModal = $("embed-modal");
const closeEmbedBtn = $("close-embed-modal");
const embedThemeSelect = $("embed-theme-select");
const embedHeightSelect = $("embed-height-select");
const embedIframePreview = $("embed-iframe-preview");
const embedCodeText = $("embed-code-text");
const copyEmbedCodeBtn = $("copy-embed-code-btn");

function updateEmbedSnippet() {
  if (!current) return;
  const theme = embedThemeSelect.value;
  const height = embedHeightSelect.value;
  const embedUrl = `${window.location.origin}/embed/${encodeURIComponent(current.provider)}/${encodeURIComponent(current.id)}?theme=${theme}`;
  const iframeHtml = `<iframe src="${embedUrl}" width="100%" height="${height}" frameborder="0" allow="autoplay; encrypted-media"></iframe>`;
  
  embedIframePreview.src = embedUrl;
  embedIframePreview.height = height;
  embedCodeText.value = iframeHtml;
}

if (embedBtn && embedModal) {
  embedBtn.addEventListener("click", () => {
    if (!current) return;
    updateEmbedSnippet();
    embedModal.hidden = false;
  });

  closeEmbedBtn.addEventListener("click", () => {
    embedModal.hidden = true;
    embedIframePreview.src = "";
  });

  embedModal.addEventListener("click", (e) => {
    if (e.target === embedModal) {
      embedModal.hidden = true;
      embedIframePreview.src = "";
    }
  });

  embedThemeSelect.addEventListener("change", updateEmbedSnippet);
  embedHeightSelect.addEventListener("change", updateEmbedSnippet);

  copyEmbedCodeBtn.addEventListener("click", () => {
    navigator.clipboard.writeText(embedCodeText.value);
    const origText = copyEmbedCodeBtn.textContent;
    copyEmbedCodeBtn.textContent = "✓ Copied to Clipboard!";
    setTimeout(() => { copyEmbedCodeBtn.textContent = origText; }, 2200);
  });
}

function kvRows(rows) {
  return rows.map(([k, v]) => `<span class="k">${esc(k)}</span><span class="v">${v}</span>`).join("");
}

function renderPrefill(fields) {
  const box = $("prefill-table");
  box.innerHTML = fields.length
    ? fields.map((f) => `
        <div class="prefill-row">
          <div>
            <div class="prefill-q">${esc(f.question)}</div>
            <div class="prefill-target">${esc(f.target)}</div>
          </div>
          <div class="prefill-val">${esc(f.value || "—")}</div>
          <span class="prefill-status ${f.available ? "ok" : "na"}">${f.available ? "✓ auto-fill" : "✗ n/a"}</span>
        </div>`).join("")
    : "<span class='muted'>No pre-fill candidates.</span>";
  $("apply-btn").hidden = false;
}

/* ---------- busy / error ---------- */
function setBusy(on) {
  const btn = $("fetch-btn");
  btn.disabled = on;
  btn.classList.toggle("loading", on);
  btn.setAttribute("aria-busy", String(on));
}

function showError(msg) {
  const el = $("error");
  el.textContent = msg;
  el.hidden = false;
}

function hideError() {
  $("error").hidden = true;
}

/* ---------- hero floating constellation ---------- */
const HERO_ARTISTS = [
  { provider: "spotify", id: "4YRxDV8wJFPHPTeXepOstw" }, // Arijit Singh
  { provider: "spotify", id: "6M2wZ9GZgrQXHCFfjv46we" }, // Dua Lipa
  { provider: "spotify", id: "6eUKZXaKkcviH0Ku9w2n3V" }, // Ed Sheeran
  { provider: "apple", id: "484568188" }, // Arijit Singh
  { provider: "apple", id: "159260351" }, // Taylor Swift
  { provider: "apple", id: "376564133" }, // Dermot Kennedy
];

async function loadHeroCards() {
  const box = $("constellation");
  const results = await Promise.allSettled(
    HERO_ARTISTS.map((a) => api(`/api/import/${a.provider}/${encodeURIComponent(a.id)}`))
  );
  let idx = 0;
  results.forEach((r) => {
    if (r.status !== "fulfilled" || !r.value.image_url) return;
    const p = r.value;
    const card = document.createElement("div");
    card.className = `hero-card pos${(idx % 6) + 1}`;
    card.dataset.provider = p.provider;
    card.dataset.url = p.url;
    card.dataset.name = p.name;
    const caption =
      p.provider === "spotify"
        ? `♪ ${fmt(p.stats.monthly_listeners || 0)} listeners`
        : `Apple Music · ${p.genres[0] || "—"}`;
    card.innerHTML = `
      <div class="hero-card-img"><img src="${esc(p.image_url)}" alt="${esc(p.name)}" loading="lazy" onerror="this.closest('.hero-card').style.display='none'"/></div>
      <div class="hero-card-name">${esc(p.name)}</div>
      <div class="hero-card-meta">${esc(caption)}</div>`;
    card.title = `Import ${p.name}`;
    card.addEventListener("click", () => loadFromHero(card));
    box.appendChild(card);
    idx++;
  });
  if (box.children.length > 0) box.classList.add("loaded");
}

function loadFromHero(card) {
  provider = card.dataset.provider;
  document.querySelectorAll(".provider-tab").forEach((t) => t.classList.toggle("active", t.dataset.provider === provider));
  $("query").value = card.dataset.url;
  updateHint();
  loadEngineNote();
  doFetch();
}

/* ---------- deep links:
     ?q=spotify:<query> | ?q=apple:<query>
     ?provider=<provider>&query=<query>  (works for all providers incl. social)
   ---------- */
function applyDeepLink() {
  const params = new URLSearchParams(location.search);

  // New-style: ?provider=instagram&query=arijitsingh
  const provParam = (params.get("provider") || "").toLowerCase();
  const queryParam = params.get("query");
  const knownProviders = ["spotify", "apple", "fused", ...SOCIAL_PROVIDERS];
  if (provParam && queryParam && knownProviders.includes(provParam)) {
    provider = provParam;
    document.querySelectorAll(".provider-tab").forEach((t) => t.classList.toggle("active", t.dataset.provider === provParam));
    $("query").value = queryParam;
    updateHint();
    loadEngineNote();
    setTimeout(doFetch, 150);
    return;
  }

  const q = params.get("q");
  if (!q) return;
  const colon = q.indexOf(":");
  const prov = colon === -1 ? null : q.slice(0, colon);
  const rest = colon === -1 ? q : q.slice(colon + 1);
  if (prov !== "spotify" && prov !== "apple") return;
  provider = prov;
  document.querySelectorAll(".provider-tab").forEach((t) => t.classList.toggle("active", t.dataset.provider === prov));
  $("query").value = rest;
  updateHint();
  loadEngineNote();
  setTimeout(doFetch, 150);
}

/* ---------- init ---------- */
updateHint();
loadEngineNote();
loadHeroCards();
applyDeepLink();


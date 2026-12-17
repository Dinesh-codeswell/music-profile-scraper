# Implementation Brief — Social Scrapers (YouTube, Instagram, Facebook) for Artist Import Studio

**Audience:** an AI coding assistant implementing end-to-end inside this repo (`C:\songdew-import-studio`). Every network behavior below was verified by live tests on 23–24 Oct 2026 — the "Verified evidence" values are what working code must reproduce. Follow the existing codebase conventions exactly (module layout, pydantic models, TTL cache, `sync def` FastAPI endpoints, unittest + TestClient tests).

---

## 1. What exists today (do not rebuild)

| Piece | Location | Notes |
|---|---|---|
| FastAPI app | `backend/app.py` | `/api/health`, `/api/providers`, `POST /api/import/resolve`, `GET /api/import/{provider}/{id}`, `GET /api/import/fusion/{provider}/{id}`, `GET /api/epk/{provider}/{id}`, `POST /api/import/refresh`, `POST /api/import/apply`, `/api/geo/tour-analysis/...`, `/api/oembed`; serves `../frontend` statically; `_PROVIDERS` dict feeds `/api/providers` (the UI's capability matrix) |
| Provider pattern | `backend/spotify_provider.py`, `backend/apple_provider.py` | each exposes `resolve(query: str) -> ResolveResponse` and `fetch_artist(id: str, *, include_raw=True) -> ArtistProfile` |
| Models | `backend/models.py` | pydantic `BaseModel`s; `ArtistProfile`, `ResolveRequest/Response`, `Candidate`, `Availability`, `PrefillField`, … |
| Cache | `backend/cache.py` | `TTLCache(ttl_positive=86400, ttl_negative=7200)`; keys like `f"{provider}:profile:{obj_id}"` |
| Fusion / geo | `backend/fusion.py`, `backend/geo.py` | Spotify↔Apple enrichment; tour-desert analysis |
| CLI | `backend/cli.py` | argparse subcommands `search/info/tour/epk/mcp` |
| MCP server | `backend/mcp_server.py` | JSON-RPC stdio, 5 tools |
| Frontend | `frontend/` — **vanilla HTML/JS/CSS, no framework** | `index.html` (provider tabs `.provider-tab[data-provider]`, `#studio` search card, `#capabilities` grid), `app.js` (plain functions, `api()` fetch helper, `provider` variable, `doFetch()` → resolve → `fetchProfile()`), `styles.css` |
| Tests | `tests/test_features.py` | `unittest` + `fastapi.testclient.TestClient`; logic tests use mock `ArtistProfile` objects; 11 tests |
| Deps | `requirements.txt` + `pyproject.toml [project].dependencies` | fastapi, uvicorn, httpx, spotifyscraper, openpyxl, python-multipart. Keep both files in sync |
| Run | `uvicorn backend.app:app --reload --host 127.0.0.1 --port 8000` | `.env.example` has HOST/PORT/SP_DC |

---

## 2. Scope (what to build)

1. **New models** — `SocialProfile`, `SocialCandidate` (reuse `ResolveResponse`/`Candidate` shapes) in `backend/models.py`.
2. **Three provider modules** following the existing provider pattern:
   - `backend/youtube_provider.py` — curl_cffi + regex on public channel pages (no library, no key).
   - `backend/instagram_provider.py` — wraps a **vendored** copy of `omkarcloud/instagram-scraper` (see §4).
   - `backend/facebook_provider.py` — wraps PyPI `facebook-pages-scraper` (**must pin `selectolax<1.0`**).
3. **`backend/social_resolver.py`** — Spotify-anchored artist→social-handles resolution (demo of "identity resolution").
4. **`backend/engagement.py`** — Instagram reel engagement aggregation (median-based; see §7).
5. **API routes** in `backend/app.py` under `/api/social/...` (§8) + `_PROVIDERS` entries (§9).
6. **Frontend**: three new provider tabs + a social-profile renderer (§10).
7. **CLI**: `python -m backend.cli social <provider> <handle>` subcommand.
8. **Tests**: `tests/test_social_providers.py` (§11).
9. **Docs/config**: `requirements.txt`, `pyproject.toml`, `.env.example`, README section.

**Out of scope:** historical trend storage (production concern), X/Twitter (no viable free source), paid APIs (YouTube Data API v3 is an *optional* enhancement — §5.4), TikTok, any login/cookie-based scraping.

---

## 3. New dependencies

`requirements.txt` and `pyproject.toml` (keep identical):

```
facebook-pages-scraper>=0.3.0
selectolax<1.0          # HARD PIN — selectolax>=1.0 removed the Modest backend this lib imports; import crashes without the pin (verified)
curl_cffi>=0.7          # TLS browser impersonation, also required by the vendored Instagram scraper
```

No other new deps. `bottle`/`cheroot` are **not** needed (we import the vendored `instagram` package directly, never its HTTP server).

---

## 4. Instagram: vendor `omkarcloud/instagram-scraper`

The library is **not on PyPI** — it is used as a git source and vendored:

```
git clone --depth 1 https://github.com/omkarcloud/instagram-scraper /tmp/igscraper
mkdir -p backend/vendor/instagram_scraper
cp -r /tmp/igscraper/instagram backend/vendor/instagram_scraper/instagram
cp /tmp/igscraper/config.py    backend/vendor/instagram_scraper/config.py
```

Layout matters: the vendored `instagram/fetch.py` does `sys.path.insert(0, <its repo root>)` then `import config` — with `config.py` sitting next to the `instagram/` package, that import resolves to the vendored file. Do not restructure or "clean up" the vendored tree.

Then in `backend/instagram_provider.py`:

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor" / "instagram_scraper"))

from instagram.refs import resolve_user            # noqa: E402
from instagram.users import get_profile, get_reels  # noqa: E402
from instagram.fetch import (                       # noqa: E402
    InstagramNotFound, InstagramGated, InstagramBlocked,
    InstagramBadRequest, InstagramUpstreamError,
)
```

**What it provides (verified):** logged-out GraphQL + unsigned mobile API + SSR fallbacks; its own retry/backoff, UA rotation, optional proxy (`INSTAGRAM_PROXY` env), in-process cache tiers (profile 30 min / resolve 24 h — see `cache_config.py`), and a 5-class failure taxonomy (`Upstream` retryable · `Blocked` retryable-new-exit · `Gated` fallback · `BadRequest` never-retry · `NotFound` never-retry).

**Verified outputs for `arijitsingh`** (1.3–1.8 s per call, 4 back-to-back with no rate limiting):

- `get_profile(resolve_user("arijitsingh"))` → `id` (pk), `username`, `full_name`, `link`, `profile_picture`, `is_verified`, `is_private`, `biography`, `external_link`, `category`, `account_type`, `follower_count` (exact int, e.g. `12479826`), `following_count`, `post_count`, `bio_links[]` (`{title, link, type, is_pinned}`), `pronouns`, `highlights`, `has_reels`.
- `get_reels(ref)` → 12 reels/page + `next_cursor`/`has_more`; each reel has `stats` `{like_count, comment_count, play_count, view_count, repost_count}`, `caption`, `published_at`, `is_pinned`, `code`, `link`, `audio`, `video{duration_seconds,…}`. `play_count`/`like_count` present on **24/24** reels tested across two pages and three artists.

**Known traps (verified):** grid-post endpoints (`get_posts`) are login-gated (`InstagramGated`) — do not call them; numeric-ID resolution (`resolve_user("8179014770")`) is flaky — treat username as canonical; Windows console needs UTF-8 (`sys.stdout.reconfigure`) only for printing emoji, the scraper itself is fine.

---

## 5. Shared models (add to `backend/models.py`)

```python
class EngagementStats(BaseModel):
    """Instagram reel engagement (computed, see backend/engagement.py)."""
    median_plays: Optional[int] = None
    median_likes: Optional[int] = None
    median_comments: Optional[int] = None
    er_pct: Optional[float] = None          # (median likes + median comments) / followers * 100
    reels_analyzed: int = 0                 # non-pinned reels with play_count in the window
    pinned_excluded: int = 0
    window: str = "last 10 non-pinned reels"


class SocialProfile(BaseModel):
    provider: str                    # "youtube" | "instagram" | "facebook"
    id: str                          # platform-native id: YT channel UC..., IG pk, FB page_id
    handle: str                      # @handle / username / page username
    url: str
    name: str
    avatar_url: Optional[str] = None
    cover_url: Optional[str] = None  # FB cover photo, YT banner if ever exposed
    followers: Optional[int] = None      # parsed integer (approximate for FB/YT)
    followers_raw: Optional[str] = None  # source string as received, e.g. "28M followers"
    followers_approx: bool = False       # True when the source only gives a rounded string
    is_verified: Optional[bool] = None   # IG only
    bio: Optional[str] = None
    category: Optional[str] = None       # IG category / FB page category / YT channel title type
    external_links: list[str] = []
    stats: dict[str, Any] = {}           # platform extras: posts/videos/talking_count/joined_date/handle_canonical...
    engagement: Optional[EngagementStats] = None   # IG only
    fetched_at: str = ""
    cache_hit: bool = False
    raw: dict[str, Any] = {}
```

`ResolveResponse`/`Candidate` are reused unchanged (`provider="youtube"|"instagram"|"facebook"`).

---

## 6. Provider modules

All three follow the same contract as the streaming providers:

```python
def resolve(query: str) -> ResolveResponse: ...   # URL / @handle / bare id / name -> id or candidates
def fetch(handle_or_id: str) -> SocialProfile: ...
```

### 6.1 `backend/facebook_provider.py`

```python
from facebook_page_scraper import FacebookPageScraper
```

- **resolve**: any of page URL (`facebook.com/<page>`, `web.facebook.com/...`, `m.facebook.com/...`) or bare username is accepted by the lib; detect URL with a regex, else pass through as username. Name search does **not** exist — for a non-handle name return `ResolveResponse(resolved=False, candidates=[])` (FB handles must be derived or pasted, never guessed).
- **fetch**: `FacebookPageScraper.PageInfo(url_or_username)` (sync, runs in FastAPI's threadpool). ~9 s single / ~2.1 s per page in `PageInfoAsync` batch mode. Nonexistent page → returns `None` (verified clean) → raise `NotFound`-style error → HTTP 404 mapping.
- **Field mapping** (verified for `arijitsingh` / `taylorswift`):

| SocialProfile field | source key | rule |
|---|---|---|
| `name` | `page_name` | |
| `id` | `page_id` | stable — store it |
| `handle` | parsed from `page_url` last path segment | |
| `url` | `page_url` | |
| `avatar_url` / `cover_url` | `profile_pic` / `cover_photo` | |
| `followers_raw` | `page_followers` | e.g. `"28M followers"` |
| `followers` | parsed from `followers_raw` | see parser below; `followers_approx=True` |
| `bio` | `page_intro` or `page_about` | |
| `category` | `page_category` (e.g. `"Page · Musician/band"`) | |
| `external_links` | `page_website`, `page_email`, `page_social_accounts` values | |
| `stats` | `page_talking_count`, `page_creation_date`, `is_business_page` | **`page_likes` is always `None`** (FB omits it from public HTML, verified) — do not display |
| `is_verified` | leave `None` | not exposed |

**Verified follower-string parser** (handles all observed forms `"28M followers"`, `"154K followers"`, `"1,234 followers"`):

```python
import re

def parse_count(raw: str | None) -> tuple[int | None, bool]:
    """'28M followers' -> (28_000_000, True); '1,234 followers' -> (1234, False)."""
    if not raw:
        return None, False
    m = re.search(r"([\d,.]+)\s*([KMB])?", raw, re.IGNORECASE)
    if not m:
        return None, False
    num = float(m.group(1).replace(",", ""))
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get((m.group(2) or "").upper(), 1)
    approx = bool(m.group(2)) or "," in m.group(1)
    return int(num * mult), approx
```

### 6.2 `backend/youtube_provider.py` (no library — curl_cffi + regex, fully verified)

Import `from curl_cffi import requests`, `IMPERSONATE = "chrome"`, `timeout=30`. **Never guess handles** — verified: `@arijitsingh` and `@ArijitSinghOfficial` both 404; the real handle is `@Official_ArijitSingh`. Resolve by URL/handle page-fetch, or by name→search.

**fetch — verified extraction (paste-level reference):**

```python
def fetch(channel_ref: str) -> SocialProfile:
    # channel_ref: https://www.youtube.com/channel/UC... | /@handle | UC... id
    url = channel_ref if channel_ref.startswith("http") else (
        f"https://www.youtube.com/channel/{channel_ref}"
        if channel_ref.startswith("UC") else f"https://www.youtube.com/{channel_ref}")
    r = requests.get(url if url.endswith("/about") else url.rstrip("/") + "/about",
                     impersonate="chrome", timeout=30)
    if r.status_code != 200:
        raise NotFound...
    html = r.text
    channel_id = _re(html, r'"externalId":"(UC[\w-]{22})"') or _re(html, r'"browseId":"(UC[\w-]{22})"')
    name       = _re(html, r'"title":"([^"]{1,80})","description"')
    subs_raw   = _re(html, r'([\d\.]+[KM]?)\s*subscribers')          # e.g. "6.54M subscribers"
    videos     = _re(html, r'([\d,]+)\s*videos')                     # exact, e.g. "174 videos"
    handle     = _re(html, r'"canonicalBaseUrl":"/(@[^"]+)"')         # e.g. "@Official_ArijitSingh"
    joined     = _re(html, r'"content":"Joined ([^"]+)"')             # e.g. "Sep 20, 2006"
    avatar     = _re(html, r'"avatar":\{"thumbnails":\[\{"url":"([^"]+)"')
```

- `followers`: parse `"6.54M"` with the same `parse_count` helper → `(6_540_000, approx=True)` — the free path only ever exposes 3 significant figures (verified: no exact count anywhere in page JSON; keep `followers_approx=True`).
- `videos`: exact int (strip commas).
- **Do not extract "total views"** — the `NNN views` text on `/about` is not the channel total and raw `viewCount` is absent (verified). Optional stretch: if env `YOUTUBE_API_KEY` is set, call Data API v3 `channels.list?part=statistics` for exact `subscriberCount/viewCount/videoCount` and set `followers_approx=False`; otherwise skip.
- **resolve**: (a) URL/`UC`/`@handle` → fetch page → resolved; (b) name → `GET https://www.youtube.com/results?search_query=<urlencoded>` → regex `'"channelId":"(UC[\w-]{22})"'` (dedupe, cap 6) → candidates (each `Candidate(id=UC…, name=?, image_url=None)`); ambiguity is expected and normal (verified: 2+ channels for every tested name) — the UI shows a picker.

### 6.3 `backend/instagram_provider.py`

- **resolve**: `resolve_user(query)` accepts URL, `@handle`, bare username (verified). Wrap `InstagramNotFound` → `resolved=False`. No name search exists — non-handle names return no candidates (documented behavior; handles are derived via §7 or pasted).
- **fetch(username)**:
  ```python
  ref = resolve_user(username)
  prof = get_profile(ref)                     # ~1.5 s
  reels = get_reels(ref)                      # ~1.3 s, 12 reels — only if prof["has_reels"]
  engagement = engagement.aggregate(reels["reels"], followers=prof.get("follower_count"))  # §8
  ```
- **Field mapping**: `id`=pk, `handle`=username, `name`=full_name, `url`=link, `avatar_url`=profile_picture, `followers`=follower_count (exact int → `followers_approx=False`), `is_verified`, `bio`=biography, `category`, `external_links`=[external_link]+`[l["link"] for l in bio_links]`, `stats`={following_count, post_count, account_type, is_private, has_reels}, `engagement`.
- Error mapping: `InstagramGated`/`InstagramBlocked` → HTTP 502 `PROVIDER_ERROR` (retryable upstream); `InstagramNotFound` → 404.

---

## 7. `backend/engagement.py` — reel engagement (median-based, verified)

Design constraint proven by live data: **mean is unsafe — median is mandatory.** Verified `prateekkuhad`: mean 48,007 plays vs median 2,468 (19.45× divergence from one outlier reel); `anirudhofficial`: 1.00×. Also: pinned reels are curated back-catalogue hits and must be excluded (payload flags `is_pinned`).

```python
import statistics
from .models import EngagementStats

def aggregate(reels: list[dict], followers: int | None, window: int = 10) -> EngagementStats:
    active = [r for r in reels if not r.get("is_pinned")]
    pinned = len(reels) - len(active)
    window_reels = active[:window]
    plays = [r["stats"]["play_count"] for r in window_reels if (r.get("stats") or {}).get("play_count")]
    likes = [r["stats"]["like_count"] for r in window_reels if (r.get("stats") or {}).get("like_count") is not None]
    comments = [r["stats"].get("comment_count") for r in window_reels if (r.get("stats") or {}).get("comment_count") is not None]
    if len(plays) < 5:
        return EngagementStats(reels_analyzed=len(plays), pinned_excluded=pinned)  # too few -> omit display
    med_likes = statistics.median(likes) if likes else 0
    med_comments = statistics.median(comments) if comments else 0
    er = round((med_likes + med_comments) / followers * 100, 2) if followers else None
    return EngagementStats(
        median_plays=int(statistics.median(plays)),
        median_likes=int(med_likes), median_comments=int(med_comments),
        er_pct=er, reels_analyzed=len(plays), pinned_excluded=pinned)
```

Rules encoded above (all from live evidence): median not mean; pinned excluded; minimum 5 reels with `play_count` or the block renders empty; window = last 10 non-pinned. Verified reference values for regression tests: `prateekkuhad` → `median_plays≈2468`, `er_pct≈0.01`; `anirudhofficial` → `median_plays≈6_674_328`, `er_pct≈3.67`; `arijitsingh` page-1 → `median_plays≈5_087_821` with 3 pinned excluded.

---

## 8. `backend/social_resolver.py` — Spotify-anchored artist resolution (MR-1 demo)

Verified fact this is built on: a Spotify artist profile's `external_links` contains the artist's own Facebook/Instagram/Twitter URLs **when the artist has filled them in** — Prateek Kuhad: 4 links (`facebook.com/prateekkuhadmusic`, `instagram.com/prateekkuhad`, `twitter.com/prateekkuhad`, Wikipedia); **Arijit Singh: zero links**. So the anchor is best-effort and every derived handle is a *candidate* to confirm, never a certainty.

```python
def resolve_artist_socials(artist_name: str) -> dict:
    """
    1. spotify_provider.resolve(name) -> top candidate id
    2. spotify_provider.fetch_artist(id) -> external_links
    3. regex facebook.com/<h>, instagram.com/<h>, twitter.com/<h> -> handles
    4. for each derived handle: try the matching social provider fetch()
       (each independent; failure -> {"status": "not_found"|"error", ...})
    5. youtube: no anchor in Spotify links (verified) -> youtube_provider.resolve(name)
       -> top candidates with subscriber counts, flagged needs_confirmation=True
    Returns:
    { "anchor": {"provider": "spotify", "id": ..., "name": ...},
      "derived_from": "spotify_external_links",
      "platforms": {"instagram": {...SocialProfile}|{status}, "facebook": {...}, "twitter": {"handle": h, "status": "unsupported"}},
      "youtube_candidates": [ {id, name, followers_raw?} ... ] }
    """
```

Twitter/X is deliberately returned as `{"handle": …, "status": "unsupported"}` — no free source exists; this demonstrates the "omitted, not zeroed" principle.

---

## 9. API routes (add to `backend/app.py`)

Mirror the existing style exactly (sync `def`, `_cache`, typed `HTTPException` like `_provider_http_error`):

```
POST /api/social/resolve          {provider, query}                -> ResolveResponse
GET  /api/social/{provider}/{handle}                                -> SocialProfile   (cache key f"social:{provider}:{handle}", TTL 86400/7200)
POST /api/social/refresh          {provider, query}                -> SocialProfile   (bypass cache)
GET  /api/social/engagement/{username}                              -> EngagementStats (IG only; reuses cache)
GET  /api/social/artist?name=...                                    -> §8 anchor result
```

Provider dispatch helper:

```python
def _social_module(provider: str):
    if provider == "youtube":    return youtube_provider
    if provider == "instagram":  return instagram_provider
    if provider == "facebook":   return facebook_provider
    raise HTTPException(400, detail={"code": "INVALID_PROVIDER", ...})
```

Timestamp with `profile.fetched_at = dt.datetime.now(dt.timezone.utc).isoformat()` and set `cache_hit=True` on cache serves — identical to the import routes.

**`_PROVIDERS` additions** (so `/api/providers` — the UI capability grid — includes them):

```python
"instagram": {"label": "Instagram", "engine": "vendored omkarcloud/instagram-scraper (anonymous, no key)",
    "capabilities": {"followers": True, "verified": True, "bio": True, "avatar": True,
                     "posts": True, "reels": True, "engagement": True, "name_search": False},
    "note": "Profile + reels are logged-out; grid posts are login-walled (by design, unused). Engagement is median-based."},
"facebook": {"label": "Facebook", "engine": "facebook-pages-scraper (PyPI, no key)",
    "capabilities": {"followers": True, "verified": False, "bio": True, "avatar": True, "cover": True,
                     "talking_about": True, "name_search": False},
    "note": "Followers arrive rounded ('28M followers') -> followers_approx=True. page_likes is never present."},
"youtube": {"label": "YouTube", "engine": "public channel page parse (curl_cffi, no key)",
    "capabilities": {"followers": True, "verified": False, "bio": True, "avatar": True,
                     "videos": True, "joined_date": True, "name_search": True, "exact_stats": False},
    "note": "Subscribers rounded to 3 sig figs on the free path; total views not extractable without the optional Data API v3 key."},
```

---

## 10. Frontend changes (`frontend/index.html` + `frontend/app.js`, vanilla JS)

1. **Tabs**: add three buttons next to the existing `.provider-tab` set in the search card:
   ```html
   <button class="provider-tab" data-provider="instagram">Instagram</button>
   <button class="provider-tab" data-provider="facebook">Facebook</button>
   <button class="provider-tab" data-provider="youtube">YouTube</button>
   ```
   The existing tab handler already switches the `provider` variable.
2. **Routing in `app.js`**: in `doFetch()`/`fetchProfile()`, branch on `["instagram","facebook","youtube"].includes(provider)`:
   - resolve via `POST /api/social/resolve` (same body shape), render candidates with the existing `renderCandidates` (they carry `image_url`/`name`),
   - fetch via `GET /api/social/${provider}/${encodeURIComponent(id)}`,
   - refresh button → `POST /api/social/refresh`.
3. **Renderer** `renderSocialProfile(p)`: avatar, name + verified ✓ (IG), handle, follower block — **display `followers_raw` when `followers_approx` is true** (e.g. "28M followers"), exact formatted number otherwise, sub-line `as of <fetched_at date>`; bio; category; platform extras (posts count / videos count / talking-about / joined); external links; and for Instagram an **Engagement card**: `Avg. {median_plays} plays per reel` + `Engagement {er_pct}%` + sub-line `{window} · {reels_analyzed} reels` — omit the card entirely when `median_plays` is null (never render zeros; this mirrors the product's omit-not-zero rule).
4. **Capabilities grid**: it renders from `/api/providers` — the three new `_PROVIDERS` entries appear automatically; verify layout wraps.
5. Update hero stat `2 providers` → `5 providers` and the hero subtitle to mention Instagram, Facebook, YouTube.
6. Styling: reuse existing `.card`, `.pill-btn`, stat-row classes in `styles.css`; no new CSS framework.

---

## 11. Tests — `tests/test_social_providers.py` (unittest + TestClient, mirror `test_features.py`)

Network-free tests (mock/fixture everything):

1. `parse_count` table test: `"28M followers"→(28_000_000, True)`, `"154K followers"→(154_000, True)`, `"1,234 followers"→(1234, True)`, `"63.5M subscribers"→(63_500_000, True)`, `"987 followers"→(987, False)`, `None→(None, False)`.
2. `engagement.aggregate` with a synthetic reel list containing one 19×-outlier + 1 pinned reel: assert `median_plays` equals the median (not the mean), pinned excluded from `reels_analyzed`.
3. `engagement.aggregate` with 3 reels → all-`None` stats (minimum-window rule).
4. YT extraction: save one real `/about` HTML snippet to `tests/fixtures/yt_about.html` (or inline a minimal string with the five regex anchors) → assert channel id/subs/videos/handle/joined parse.
5. Resolve routing: IG URL / `@handle` / bare username normalize identically (mock `resolve_user`).
6. Endpoint tests via `TestClient` with `unittest.mock.patch` on the provider `fetch` functions: `/api/social/resolve` shape, `/api/social/instagram/x` returns `SocialProfile` JSON with `fetched_at` set, unknown provider → 400, provider raising NotFound → 404, `/api/providers` contains the three new keys.
7. `social_resolver.resolve_artist_socials` with mocked Spotify provider returning Prateek-Kuhad-like links → derived IG/FB handles present, twitter marked unsupported, youtube flagged `needs_confirmation`.

Optional live smoke (skip-unless-env, not part of default run): `@unittest.skipUnless(os.getenv("LIVE_SMOKE"), …)` hitting `arijitsingh` on all three providers.

---

## 12. Verification checklist (run after implementation; expected values are live-verified)

```bash
uvicorn backend.app:app --reload --port 8000
```

| Call | Expected (measured 23–24 Oct; counts drift slightly — verify magnitude + all fields present) |
|---|---|
| `GET /api/providers` | contains `instagram`, `facebook`, `youtube` |
| `POST /api/social/resolve {"provider":"instagram","query":"https://www.instagram.com/arijitsingh/"}` | resolved, id ≈ 8179014770 |
| `GET /api/social/instagram/arijitsingh` | followers ≈ 12,479,8xx exact (`followers_approx=false`), `is_verified=true`, bio "Musician", category "Musician/band", `engagement.median_plays` ≈ 5,087,821, `engagement.er_pct` ≈ 1.4, `pinned_excluded=3`; ~3 s |
| `GET /api/social/engagement/prateekkuhad` | `median_plays` ≈ 2,468 (NOT ≈ 48,007 — that is the mean; median is the spec), `er_pct` ≈ 0.01 |
| `GET /api/social/facebook/arijitsingh` | `followers_raw="28M followers"`, `followers=28_000_000`, `followers_approx=true`, `stats.page_talking_count` ≈ 23,787–24,049, `id=1377543162484906`; ~9 s |
| `GET /api/social/facebook/taylorswift` | `followers_raw="78M followers"`, `id=19614945368` |
| `GET /api/social/youtube/@TaylorSwift` | name "Taylor Swift", `followers` ≈ 63,500,000 approx, videos ≈ 667, handle `@TaylorSwift`, joined "Sep 20, 2006" |
| `GET /api/social/youtube/UCtFOW7jJXChfFNoucRFqRmw` | name "Arijit Singh", `followers` ≈ 6,540,000 approx, videos ≈ 174, handle `@Official_ArijitSingh` |
| `GET /api/social/artist?name=Prateek%20Kuhad` | anchor = Spotify Prateek Kuhad; derived instagram `prateekkuhad` + facebook `prateekkuhadmusic` fetch OK; twitter unsupported; youtube candidates ≥1 with `needs_confirmation` |
| `GET /api/social/artist?name=Arijit%20Singh` | anchor OK but **zero derived handles** (Spotify links empty — the documented best-effort case); youtube candidates listed |
| `python -m backend.cli social instagram arijitsingh` | prints follower count + engagement line |

Failure-mode spot checks: `GET /api/social/facebook/arijitsinghxxyz` → 404 (verified clean `None` upstream); `GET /api/social/youtube/@arijitsingh` → 404 (handle guess — documented trap); any `/api/social/instagram/<unknown>` → 404 via `InstagramNotFound`.

---

## 13. Pitfalls already hit (do not rediscover)

1. **`selectolax>=1.0` breaks facebook-pages-scraper** (ImportError: Modest backend deprecated) — the `<1.0` pin is mandatory.
2. **Do not use yt-dlp for channel stats** — full channel extraction timed out >300 s (enumerates uploads). The `/about` page parse is the verified path.
3. **Never guess YouTube handles** — verified two plausible guesses 404 for the same artist.
4. **YouTube total views is not free-path extractable** — don't build UI for it without the optional API key.
5. **FB `page_likes` is always None** — the field exists in the lib but FB doesn't publish it anymore.
6. **IG grid posts (`get_posts`) are login-walled** — profile + reels are not; build only on those.
7. **IG numeric-ID lookup is flaky** — usernames are canonical.
8. **Mean reel plays lie (19.45× verified)** — median only.
9. **Spotify `external_links` anchor is best-effort** — 0 links on a top artist is normal; never hard-depend on it.
10. **Windows console**: `sys.stdout.reconfigure(encoding="utf-8")` in scripts printing scraped emoji; the server itself is unaffected.
11. Vendored `instagram` package **must keep `config.py` beside the `instagram/` dir** (its `fetch.py` inserts that parent into `sys.path` and imports `config`).

## 14. Config & docs to update

- `.env.example`: add `INSTAGRAM_PROXY=` (optional proxy for the IG scraper), `YOUTUBE_API_KEY=` (optional exact-stats path), keep existing entries.
- `README.md`: new "Social scrapers" section — three providers, no keys, the `/api/social/*` endpoints, the vendoring note for Instagram, the engagement explanation, and the verification examples from §12.
- Docstrings: match the existing tone (what it does, which upstream surfaces, what is verified vs gated) — see `backend/apple_provider.py` header for the house style.

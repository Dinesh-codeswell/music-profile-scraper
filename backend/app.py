"""Streaming Import Test Dashboard — FastAPI backend.

Endpoints:
  GET  /api/health
  GET  /api/providers                      capability matrix (for the UI)
  POST /api/import/resolve                 query -> id or disambiguation candidates
  GET  /api/import/{provider}/{id}         full scraped profile (cached 24h)
  POST /api/import/refresh                 force re-scrape (bypass cache)
  POST /api/import/apply                   test-mode: what would be written to onboarding/EPK

Serves the static frontend from ../frontend.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any, Optional

import json
import re
import tempfile

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
import httpx
from fastapi.staticfiles import StaticFiles
from spotify_scraper.errors import (
    NetworkError as SpotifyNetworkError,
    NotFoundError as SpotifyNotFoundError,
    ParsingError as SpotifyParsingError,
    URLError as SpotifyURLError,
)

from . import apple_provider, fusion, geo, spotify_provider
from .cache import TTLCache
from .models import (
    ApplyRequest,
    ApplyResponse,
    ArtistProfile,
    EngagementStats,
    ResolveRequest,
    ResolveResponse,
    SocialProfile,
)
from .filter_api import router as filter_router
from .live_api import router as live_router
from .opportunity_live_api import router as opportunity_live_router
from . import facebook_provider, instagram_provider, social_resolver, youtube_provider
from . import email_finder
from . import artist_discovery
from . import email_verifier
from . import export_excel

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(
    title="Artist Import Studio",
    description="Streaming profile ingestion, cross-platform fusion (Spotify + Apple Music), "
    "and Electronic Press Kit (EPK) generator.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(filter_router)
app.include_router(live_router)
app.include_router(opportunity_live_router)

_cache = TTLCache(ttl_positive=86400, ttl_negative=7200)

_PROVIDERS = {
    "spotify": {
        "label": "Spotify",
        "engine": "spotifyscraper (anonymous, no API key)",
        "capabilities": {
            "genre": False,
            "biography": True,
            "image": True,
            "top_tracks": True,
            "albums": True,
            "related_artists": True,
            "events": True,
            "external_links": True,
            "stats": True,
            "region_hint": False,
        },
        "note": "Genres removed from Spotify's public payloads (repo CHANGELOG); no location.",
    },
    "apple": {
        "label": "Apple Music",
        "engine": "iTunes Search/Lookup (free, no key) + music.apple.com page scrape (ported from Go plugin)",
        "capabilities": {
            "genre": True,
            "biography": True,
            "image": True,
            "top_tracks": True,
            "albums": True,
            "related_artists": True,
            "events": False,
            "external_links": False,
            "stats": False,
            "region_hint": True,
        },
        "note": "Genre via primaryGenreName; region hint from storefront match; no concerts/stats.",
    },
    "fused": {
        "label": "⚡ Fused (Spotify + Apple)",
        "engine": "Dual-Provider Real-Time Fusion",
        "capabilities": {
            "genre": True,
            "biography": True,
            "image": True,
            "top_tracks": True,
            "albums": True,
            "related_artists": True,
            "events": True,
            "external_links": True,
            "stats": True,
            "region_hint": True,
        },
        "note": "Cross-platform synthesis: Apple Music genres & storefronts merged with Spotify listeners, top cities & audio previews.",
    },
    "instagram": {
        "label": "Instagram",
        "engine": "vendored omkarcloud/instagram-scraper (anonymous, no key)",
        "capabilities": {
            "followers": True,
            "verified": True,
            "bio": True,
            "avatar": True,
            "posts": True,
            "reels": True,
            "engagement": True,
            "name_search": False,
        },
        "note": "Profile + reels are logged-out; grid posts are login-walled (by design, unused). Engagement is median-based.",
    },
    "facebook": {
        "label": "Facebook",
        "engine": "facebook-pages-scraper (PyPI, no key)",
        "capabilities": {
            "followers": True,
            "verified": False,
            "bio": True,
            "avatar": True,
            "cover": True,
            "talking_about": True,
            "name_search": False,
        },
        "note": "Followers arrive rounded ('28M followers') -> followers_approx=True. page_likes is never present.",
    },
    "youtube": {
        "label": "YouTube",
        "engine": "public channel page parse (curl_cffi, no key)",
        "capabilities": {
            "followers": True,
            "verified": False,
            "bio": True,
            "avatar": True,
            "videos": True,
            "joined_date": True,
            "name_search": True,
            "exact_stats": False,
        },
        "note": "Subscribers rounded to 3 sig figs on the free path; total views not extractable without the optional Data API v3 key.",
    },
}


def _provider_module(provider: str):
    if provider == "spotify":
        return spotify_provider
    if provider == "apple":
        return apple_provider
    raise HTTPException(status_code=400, detail={"code": "INVALID_PROVIDER", "message": f"Unknown provider: {provider}"})


def _social_module(provider: str):
    """Dispatch to the matching social provider module."""
    if provider == "youtube":
        return youtube_provider
    if provider == "instagram":
        return instagram_provider
    if provider == "facebook":
        return facebook_provider
    raise HTTPException(status_code=400, detail={"code": "INVALID_PROVIDER", "message": f"Unknown social provider: {provider}"})


def _cache_key(provider: str, obj_id: str) -> str:
    return f"{provider}:profile:{obj_id}"


@app.get("/api/health")
@app.get("/health", include_in_schema=False)
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "time": dt.datetime.now(dt.timezone.utc).isoformat(),
        "cache": _cache.stats(),
    }


@app.get("/api/providers")
def providers() -> dict[str, Any]:
    return {"providers": _PROVIDERS}


@app.post("/api/import/resolve")
def resolve(req: ResolveRequest) -> ResolveResponse:
    prov = req.provider.lower().strip()
    if prov == "fused":
        is_apple = "music.apple.com" in req.query.lower() or (req.query.isdigit() and len(req.query) > 5)
        primary = "apple" if is_apple else "spotify"
        mod = apple_provider if primary == "apple" else spotify_provider
        try:
            result = mod.resolve(req.query)
            if not result.resolved and not result.candidates:
                alt_mod = spotify_provider if primary == "apple" else apple_provider
                alt_res = alt_mod.resolve(req.query)
                if alt_res.resolved or alt_res.candidates:
                    result = alt_res
                    primary = "spotify" if primary == "apple" else "apple"
            result.provider = primary
            return result
        except Exception as exc:
            raise HTTPException(status_code=502, detail={"code": "PROVIDER_ERROR", "message": str(exc)}) from exc

    mod = _provider_module(prov)
    try:
        result = mod.resolve(req.query)
    except Exception as exc:  # noqa: BLE001 — map any provider error to a typed failure
        raise HTTPException(status_code=502, detail={"code": "PROVIDER_ERROR", "message": str(exc)}) from exc
    return result


@app.get("/api/import/{provider}/{obj_id}")
def fetch(provider: str, obj_id: str) -> ArtistProfile:
    mod = _provider_module(provider.lower().strip())

    key = _cache_key(provider, obj_id)
    cached = _cache.get(key)
    if cached is not None:
        if _cache.is_negative(cached):
            raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": f"{provider}: artist {obj_id} not found (negative cache)"})
        profile = cached
        profile.cache_hit = True
        return profile

    try:
        profile = mod.fetch_artist(obj_id)
    except Exception as exc:  # noqa: BLE001
        raise _provider_http_error(exc, provider, obj_id, set_negative_key=key) from exc

    profile.fetched_at = dt.datetime.now(dt.timezone.utc).isoformat()
    _cache.set(key, profile)
    return profile


@app.get("/api/import/fusion/{provider}/{obj_id}")
def fetch_fused(provider: str, obj_id: str) -> ArtistProfile:
    """Fetch profile and cross-enrich with the other streaming provider."""
    primary_profile = fetch(provider, obj_id)
    key = f"fused:{provider}:{obj_id}"
    cached = _cache.get(key)
    if cached is not None:
        cached.cache_hit = True
        return cached

    try:
        fused = fusion.fuse_profiles(primary_profile)
    except Exception as exc:
        raise HTTPException(status_code=502, detail={"code": "FUSION_ERROR", "message": str(exc)}) from exc

    fused.fetched_at = dt.datetime.now(dt.timezone.utc).isoformat()
    _cache.set(key, fused)
    return fused


@app.get("/api/epk/{provider}/{obj_id}")
def epk_data(provider: str, obj_id: str, fuse: bool = True) -> dict[str, Any]:
    """Return high-fidelity Electronic Press Kit (EPK) structured payload."""
    if fuse:
        try:
            profile = fetch_fused(provider, obj_id)
        except Exception:
            profile = fetch(provider, obj_id)
    else:
        profile = fetch(provider, obj_id)

    stats = profile.stats or {}
    monthly_listeners = stats.get("monthly_listeners")
    followers = stats.get("followers")
    world_rank = stats.get("world_rank")
    top_city = profile.top_cities[0].city if profile.top_cities else None

    parts = [profile.name]
    if profile.genres:
        parts.append(f"is a {profile.genres[0]} artist")
    else:
        parts.append("is an independent recording artist")
    if profile.region_hint:
        parts.append(f"based in or connected to {profile.region_hint.upper()}")
    summary = " ".join(parts) + "."
    if monthly_listeners:
        summary += f" Currently reaching over {monthly_listeners:,} monthly listeners"
        if top_city:
            summary += f", with a strong audience base in {top_city}."
        else:
            summary += " worldwide."

    return {
        "artist": profile.model_dump(),
        "highlights": {
            "name": profile.name,
            "provider": profile.provider,
            "id": profile.id,
            "genres": profile.genres,
            "primary_genre": profile.genres[0] if profile.genres else "Independent",
            "region": profile.region_hint,
            "monthly_listeners": monthly_listeners,
            "followers": followers,
            "world_rank": world_rank,
            "top_city": top_city,
            "is_verified": profile.is_verified,
            "fused": profile.fused,
            "fused_providers": profile.fused_providers,
            "fusion_sources": profile.fusion_sources,
        },
        "one_sheet_summary": summary,
        "press_bio": profile.biography or f"{profile.name} is a recording artist streaming across global platforms.",
        "featured_tracks": [t.model_dump() for t in profile.top_tracks[:10]],
        "discography": [a.model_dump() for a in profile.albums[:12]],
        "top_cities": [c.model_dump() for c in profile.top_cities],
        "tour_dates": [e.model_dump() for e in profile.events],
        "press_assets": {
            "avatar": profile.image_url,
            "images": [img.model_dump() for img in profile.images],
            "banner_images": [img.model_dump() for img in profile.banner_images],
            "gallery_images": [img.model_dump() for img in profile.gallery_images],
        },
        "contact": {
            "external_links": profile.external_links,
            "streaming_url": profile.url,
            "booking_email": "booking@artist-press.com",
        },
    }


@app.post("/api/import/refresh")
def refresh(req: ResolveRequest) -> ArtistProfile:
    """Force a fresh scrape for an already-resolved id (bypasses cache)."""
    mod = _provider_module(req.provider.lower().strip())
    obj_id = req.query
    _cache.delete(_cache_key(req.provider, obj_id))
    _cache.delete(f"fused:{req.provider}:{obj_id}")
    try:
        profile = mod.fetch_artist(obj_id)
    except Exception as exc:  # noqa: BLE001
        raise _provider_http_error(exc, req.provider, obj_id) from exc
    profile.fetched_at = dt.datetime.now(dt.timezone.utc).isoformat()
    _cache.set(_cache_key(req.provider, obj_id), profile)
    return profile


@app.post("/api/import/apply")
def apply(req: ApplyRequest) -> ApplyResponse:
    """Test-mode apply: shows what would be written to onboarding/EPK. No real writes."""
    mod = _provider_module(req.provider.lower().strip())

    # Reuse cache if present, else fetch
    cached = _cache.get(_cache_key(req.provider, req.id))
    if cached is not None and not _cache.is_negative(cached):
        profile = cached
    else:
        try:
            profile = mod.fetch_artist(req.id)
        except Exception as exc:  # noqa: BLE001
            raise _provider_http_error(exc, req.provider, req.id) from exc

    allowed = {"Q1 — Genre", "Q3 — Influencing artists", "Q8 — Bio", "Profile pic",
               "EPK Music", "Q10 — Performances", "Q12 — Contact links", "EPK stats",
               "Q0a — Location"}
    wanted = set(req.confirmed_fields)
    chosen = [f for f in profile.prefilled if f.available and (not wanted or f.question in wanted)]

    applied: dict[str, Any] = {}
    for f in chosen:
        applied[f.question] = {
            "target": f.target,
            "value": f.value,
            "note": f.note,
        }

    has_pic = any(f.question == "Profile pic" and f.available for f in chosen)
    has_story = any(f.question == "Q8 — Bio" and f.available for f in chosen)
    has_content = any(f.question == "EPK Music" and f.available for f in chosen)

    north_star = {
        "1_profile_info": "Real name present (already captured at signup)",
        "2_pic_or_banner": has_pic,
        "3_story": has_story,
        "4_content": has_content,
        "meets_all": bool(has_pic and has_story and has_content),
        "comment": "Import alone satisfies criteria 2–4 when pic + bio + tracks are confirmed.",
    }

    return ApplyResponse(provider=req.provider, id=req.id, applied=applied, north_star_impact=north_star)


def _provider_http_error(exc: Exception, provider: str, obj_id: str, set_negative_key: Optional[str] = None):
    """Map provider exceptions to typed HTTP errors."""
    code = "PROVIDER_ERROR"
    status = 502
    message = str(exc) or exc.__class__.__name__
    if isinstance(exc, SpotifyURLError):
        code, status = "INVALID_INPUT", 400
        message = f"Invalid Spotify reference: {obj_id}"
    elif isinstance(exc, SpotifyNotFoundError):
        code, status = "NOT_FOUND", 404
        message = f"spotify: artist {obj_id} not found"
        if set_negative_key:
            _cache.set_negative(set_negative_key)
    elif isinstance(exc, SpotifyNetworkError) or "timed out" in message.lower() or "timeout" in message.lower():
        code = "TIMEOUT" if "timeout" in message.lower() else "NETWORK"
        status = 504 if code == "TIMEOUT" else 502
    elif isinstance(exc, SpotifyParsingError):
        code, status = "PARSE", 502
    elif "rate" in message.lower():
        code, status = "RATE_LIMITED", 429
    elif "not found" in message.lower():
        code, status = "NOT_FOUND", 404
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _social_error_code(exc_message: str) -> str:
    """Map social provider ValueError messages to typed error codes."""
    low = exc_message.lower()
    if "not found" in low:
        return "NOT_FOUND"
    if any(phrase in low for phrase in (
        "user must be an instagram username",                "post must be an instagram post",
        "tag must not be empty",
        "location must be a numeric id",
        "invalid instagram username",
        "no username in link",
        "no post code in link",
        "no hashtag in link",
        "invalid hashtag",
        "instagram: user must be an instagram username",
        "facebook: page must be a facebook page",
        "youtube: children must be one of",
    )):
        return "INVALID_PROVIDER"
    return "PROVIDER_ERROR"


@app.get("/api/geo/tour-analysis/{provider}/{obj_id}")
def tour_analysis(provider: str, obj_id: str) -> dict[str, Any]:
    """Return geographic audience heatmap and unserved tour opportunity analysis."""
    try:
        profile = fetch_fused(provider, obj_id)
    except Exception:
        profile = fetch(provider, obj_id)
    return geo.analyze_tour_opportunities(profile)


@app.get("/api/oembed")
def oembed_endpoint(url: str, format: str = "json", maxwidth: int = 480, maxheight: int = 160) -> dict[str, Any]:
    """Standard oEmbed endpoint for publishing platforms and CMS embeds."""
    # Example URL: http://domain/epk/spotify/4tZwfgrHOc3mvqYlEYSvVi or /embed/...
    parts = url.split("?")[0].rstrip("/").split("/")
    obj_id = parts[-1] if parts else ""
    provider = parts[-2] if len(parts) >= 2 and parts[-2] in ("spotify", "apple", "fused") else "spotify"

    try:
        profile = fetch(provider, obj_id)
        artist_name = profile.name
    except Exception:
        artist_name = "Artist Preview"

    embed_src = f"/embed/{provider}/{obj_id}"
    html = f'<iframe src="{embed_src}" width="{maxwidth}" height="{maxheight}" frameborder="0" allow="autoplay; encrypted-media"></iframe>'

    return {
        "version": "1.0",
        "type": "rich",
        "provider_name": "Artist Import Studio",
        "provider_url": "/",
        "title": f"{artist_name} — Streaming Preview & EPK",
        "author_name": artist_name,
        "width": maxwidth,
        "height": maxheight,
        "html": html,
    }


# --- Social API routes ----------------------------------------------------------------

@app.post("/api/social/resolve")
def social_resolve(req: ResolveRequest) -> ResolveResponse:
    """Resolve a social handle/URL/id on YouTube, Instagram, or Facebook."""
    mod = _social_module(req.provider.lower().strip())
    try:
        result = mod.resolve(req.query)
    except ValueError as exc:
        code = _social_error_code(str(exc))
        raise HTTPException(status_code=400, detail={"code": code, "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail={"code": "PROVIDER_ERROR", "message": str(exc)}) from exc
    return result


@app.get("/api/social/engagement/{username}")
def social_engagement(username: str) -> EngagementStats:
    """Return Instagram reel engagement stats for a username (IG only; reuses cache).

    Registered *before* the generic ``/api/social/{provider}/{handle}`` route —
    otherwise 'engagement' is captured as a provider name and the endpoint 400s.
    """
    from .instagram_provider import fetch as ig_fetch

    username = username.strip()
    try:
        profile = ig_fetch(username)
    except ValueError as exc:
        code = _social_error_code(str(exc))
        if code == "NOT_FOUND":
            _cache.set_negative(f"social:instagram:{username}")
        status = {"NOT_FOUND": 404, "INVALID_PROVIDER": 400}.get(code, 502)
        raise HTTPException(status_code=status, detail={"code": code, "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail={"code": "PROVIDER_ERROR", "message": str(exc)}) from exc
    if profile.engagement is not None:
        return profile.engagement
    return EngagementStats()


# --- Instagram reel media (inline embed) ---

# Single-user shortcode -> reel media descriptor cache. Built lazily from the
# live profile scrape (get_reels) on the first reel request and reused for
# later reel lookups of the same username (cleared when the username changes).
# This keeps us from scraping the profile for every card while still serving
# the canonical CDN video URL (not a web-page probe).
_ig_reel_cache: dict[str, dict[str, Any]] = {}
_ig_reel_username: str | None = None


def _ig_reel_map_for(username: str) -> dict[str, dict[str, Any]]:
    """Build (or refresh) the shortcode->media map for an Instagram username.

    Source of truth: ``instagram.users.get_reels`` on the user's ref, which
    returns each reel's ``code`` + ``video.link`` (direct CDN MP4) + ``image``
    (thumbnail) + ``caption`` + ``published_at`` + ``stats``. The CDN MP4 is
    directly playable (verified: 200, video/mp4, cacheable).

    Returns the map as code -> descriptor. When the scrape fails, returns an
    empty map so callers degrade to a link-only card.
    """
    global _ig_reel_cache, _ig_reel_username
    if _ig_reel_username == username and _ig_reel_cache:
        return _ig_reel_cache
    try:
        from instagram.refs import resolve_user
        from instagram.users import get_reels

        ref = resolve_user(username)
        reels_data = get_reels(ref)
    except Exception:  # noqa: BLE001 — best-effort; empty map = fallback
        _ig_reel_cache = {}
        _ig_reel_username = username
        return _ig_reel_cache

    new_map: dict[str, dict[str, Any]] = {}
    for r in (reels_data.get("reels") or []):
        code = r.get("code")
        if not code:
            continue
        video = r.get("video") or {}
        new_map[code] = {
            "code": code,
            "video_url": video.get("link") if isinstance(video, dict) else None,
            "poster_url": r.get("image"),
            "caption": (r.get("caption") or "").split("\n")[0].strip() or None,
            "published_at": r.get("published_at"),
            "stats": r.get("stats") or {},
            "duration_seconds": video.get("duration_seconds") if isinstance(video, dict) else None,
            "is_pinned": bool(r.get("is_pinned")),
            "source": "profile_scrape_get_reels",
            "reel_link": f"https://www.instagram.com/reel/{code}/",
        }
    _ig_reel_cache = new_map
    _ig_reel_username = username
    return _ig_reel_cache


@app.get("/api/social/ig-reel/{code}")
def ig_reel(
    code: str,
    username: str = Query(
        ..., description="Instagram username, used to locate the reel in the profile scrape."
    ),
    link: str | None = Query(
        None, description="Optional: pass an instagram.com/reel/<code>/ link instead of the bare shortcode."
    ),
):
    """Return the canonical CDN media for an Instagram reel shortcode.

    Returns the direct MP4 video URL plus a poster thumbnail, so the frontend
    can render an inline <video> embed without redirecting the user to
    instagram.com. Source of truth is the profile's ``get_reels`` payload
    (the CDN MP4 is already directly playable there).

    Accepts a bare shortcode, an instagram.com/reel/<code>/ link, or a numeric
    media id. Returns 404 when the shortcode is not recognised or is not in the
    requesting user's reels; returns playable=true only when a CDN video URL is
    present.
    """
    from urllib.parse import unquote
    from instagram.refs import resolve_post, _CODE_RE

    raw = (link or "").strip() or unquote(code).strip()
    if raw.lower().startswith("https://") or raw.lower().startswith("http://"):
        parsed = raw.split("/reel/")
        if len(parsed) == 2:
            raw = parsed[1].split("/")[0].split("?")[0].split("#")[0]
        else:
            return Response(
                content=json.dumps({"error": "unrecognised instagram reel link"}),
                status_code=400,
                media_type="application/json",
            )

    if not raw or not re.fullmatch(_CODE_RE, raw):
        return Response(
            content=json.dumps({"error": "unrecognisable instagram reel shortcode"}),
            status_code=404,
            media_type="application/json",
        )

    try:
        ref = resolve_post(raw)
    except ValueError:
        return Response(
            content=json.dumps({"error": "unrecognisable instagram reel shortcode"}),
            status_code=404,
            media_type="application/json",
        )
    code_lower = ref.get("code") or raw

    # The map must be built for a username. The frontend will have already
    # fetched the profile and therefore knows the username; pass it through the
    # query string so we can populate the same shortcode->media map the profile
    # payload used.
    reel_map = _ig_reel_map_for(username)
    reel = reel_map.get(code_lower)
    if not reel:
        return Response(
            content=json.dumps({"error": "reel not in user's recent reels"}),
            status_code=404,
            media_type="application/json",
        )

    return reel


@app.get("/api/social/ig-media/{code}")
def ig_media(code: str):
    """Legacy probe route for an Instagram reel media descriptor.

    DEPRECATED: this probes the Instagram web page and does not reliably extract
    the CDN MP4 from the current React shell. Prefer
    ``/api/social/ig-reel/{code}?username=<h>``, which serves the canonical CDN
    URL directly from the profile's ``get_reels`` payload.
    """
    from urllib.parse import unquote
    from instagram.refs import resolve_post, _CODE_RE

    raw = unquote(code).strip()
    # Accept a bare shortcode or an instagram.com/reel/<code>/ link.
    if raw.lower().startswith("https://") or raw.lower().startswith("http://"):
        parsed = raw.split("/reel/")
        if len(parsed) == 2:
            raw = parsed[1].split("/")[0].split("?")[0].split("#")[0]
        else:
            return Response(
                content=json.dumps({"error": "unrecognised instagram reel link"}),
                status_code=400,
                media_type="application/json",
            )

    if not raw or not re.fullmatch(_CODE_RE, raw):
        return Response(
            content=json.dumps({"error": "unrecognisable instagram reel shortcode"}),
            status_code=404,
            media_type="application/json",
        )

    code_lower = raw
    # Normalize the code through the vendored Instagram ref parser so link forms
    # (/reel/<code>/, /p/<code>/, bare shortcode, numeric media id) are accepted.
    try:
        ref = resolve_post(code_lower)
    except ValueError:
        return Response(
            content=json.dumps({"error": "unrecognisable instagram reel shortcode"}),
            status_code=404,
            media_type="application/json",
        )
    code_lower = ref.get("code") or code_lower
    del ref
    # Best-effort probe of the public reel page to extract og:video / json-ld
    # video src + og:image poster. The CDN MP4 is directly playable (verified:
    # 200, video/mp4, cacheable). This is intentionally best-effort: the
    # returned video_url may still be geo/session-gated for some reels, so the
    # frontend treats 200 here as 'best-effort playable' and keeps the
    # instagram.com reel link as the canonical CTA.
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as cli:
            r = cli.get(
                f"https://www.instagram.com/reel/{code_lower}/",
                headers={"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail={"code": "UPSTREAM_UNAVAILABLE", "message": str(exc)},
        ) from exc

    if r.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail={"code": "UPSTREAM_UNAVAILABLE", "message": f"instagram returned {r.status_code}"},
        )

    body = r.text

    # Try to extract a direct CDN MP4 from the page markup. The public CDN
    # URLs look like https://<cdn>/...<hash>.mp4?<params> and are directly
    # playable (verified: 200, video/mp4, cacheable).
    video_url = _extract_first_group(
        r"(https://[^\"' ]+\.mp4[^\"' ]*)",
        body,
    )
    if not video_url:
        video_url = (
            _extract_first_group(
                r'"video_url"\s*:\s*"([^"]+)"',
                body,
            )
            or _extract_first_group(
                r'og:video"\s+content="([^"]+)"',
                body,
            )
        )

    poster = (
        _extract_first_group(
            r'og:image"\s+content="([^"]+)"',
            body,
        )
        or _extract_first_group(
            r'"display_url"\s*:\s*"([^"]+)"',
            body,
        )
    )
    return {
        "code": code_lower,
        "video_url": video_url,
        "poster_url": poster,
        "playable": bool(video_url),
        "source": "best_effort_cdn_probe",
        "reel_link": f"https://www.instagram.com/reel/{code_lower}/",
        "video_from_profile": False,
    }


@app.get("/api/social/{provider}/{handle}")
def social_fetch(provider: str, handle: str) -> SocialProfile:
    """Fetch a social profile (cached 24h). Cache key: ``social:{provider}:{handle}``."""
    mod = _social_module(provider.lower().strip())
    key = f"social:{provider}:{handle}"
    cached = _cache.get(key)
    if cached is not None:
        if _cache.is_negative(cached):
            raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": f"{provider}: profile '{handle}' not found (negative cache)"})
        profile = cached
        profile.cache_hit = True
        return profile
    try:
        profile = mod.fetch(handle)
    except ValueError as exc:
        code = _social_error_code(str(exc))
        if code == "INVALID_PROVIDER":
            # Malformed input (e.g. a non-Instagram link) is a client error —
            # do not negative-cache it.
            raise HTTPException(status_code=400, detail={"code": code, "message": str(exc)}) from exc
        if code == "NOT_FOUND":
            _cache.set_negative(key)
            raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
        raise HTTPException(status_code=502, detail={"code": code, "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise _provider_http_error(exc, provider, handle, set_negative_key=key) from exc
    profile.fetched_at = dt.datetime.now(dt.timezone.utc).isoformat()
    _cache.set(key, profile)
    return profile


@app.post("/api/social/refresh")
def social_refresh(req: ResolveRequest) -> SocialProfile:
    """Force a fresh scrape for a social profile (bypasses cache)."""
    mod = _social_module(req.provider.lower().strip())
    handle = req.query
    _cache.delete(f"social:{req.provider}:{handle}")
    try:
        profile = mod.fetch(handle)
    except ValueError as exc:
        code = _social_error_code(str(exc))
        if code == "INVALID_PROVIDER":
            raise HTTPException(status_code=400, detail={"code": code, "message": str(exc)}) from exc
        if code == "NOT_FOUND":
            raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
        raise HTTPException(status_code=502, detail={"code": code, "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise _provider_http_error(exc, req.provider, handle) from exc
    profile.fetched_at = dt.datetime.now(dt.timezone.utc).isoformat()
    _cache.set(f"social:{req.provider}:{handle}", profile)
    return profile


@app.get("/api/social/artist")
def social_artist(name: str) -> dict[str, Any]:
    """Spotify-anchored artist social resolution."""
    if not name or not name.strip():
        raise HTTPException(status_code=400, detail={"code": "INVALID_PROVIDER", "message": "artist name is required"})
    name = name.strip()
    try:
        result = social_resolver.resolve_artist_socials(name)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail={"code": "PROVIDER_ERROR", "message": str(exc)}) from exc
    if result.get("error"):
        raise HTTPException(status_code=400, detail={"code": "NO_ANCHOR", "message": result["error"]}) from None
    return result


@app.get("/api/emails/artist")
def emails_artist(name: str, max_pages: int = 8, verify_mx: bool = False) -> dict[str, Any]:
    """Spotify-anchored email discovery waterfall (cached 24h).

    Free sources only: Spotify bio, IG bio/bio-links, FB page_email, Twitter/X
    bio (FxEmbed), YT about description/links, and a bounded website/link-in-bio
    crawl. ``verify_mx=true`` adds an opt-in MX existence check per address.
    """
    if not name or not name.strip():
        raise HTTPException(status_code=400, detail={"code": "INVALID_PROVIDER", "message": "artist name or Spotify URL is required"})
    name = name.strip()
    max_pages = max(0, min(max_pages, 20))
    key = f"emails:{name}:{max_pages}:{int(verify_mx)}"
    cached = _cache.get(key)
    if cached is not None:
        return {**cached, "cache_hit": True}
    try:
        result = email_finder.find_artist_emails(name, max_web_pages=max_pages)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail={"code": "PROVIDER_ERROR", "message": str(exc)}) from exc
    if result.get("error"):
        raise HTTPException(status_code=400, detail={"code": "NO_ANCHOR", "message": result["error"]}) from None
    if verify_mx:
        mx = email_verifier.verify_emails([e["email"] for e in result.get("emails") or []])
        for e in result.get("emails") or []:
            e["mx"] = mx.get(e["email"])
    result["fetched_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    _cache.set(key, result)
    return result


def _run_discovery(
    niche, platforms, extra, max_per_query, region, with_emails, max_email_artists,
    max_pages, curated, location, cities, genres, negatives, categories, year,
    enrich, max_enrich, skip_scraped=False, history=None,
) -> dict[str, Any]:
    """Shared discovery runner (parsed params + 2h cache) for JSON and export."""
    niche = (niche or "").strip()
    use_curated = curated or bool(location)
    if not niche and not use_curated:
        raise HTTPException(status_code=400, detail={"code": "INVALID_PROVIDER", "message": "niche keyword phrase (or location for curated mode) is required"})
    max_per_query = max(1, min(max_per_query, 50))
    max_email_artists = max(0, min(max_email_artists, 50))
    max_enrich = max(0, min(max_enrich, 50))
    max_pages = max(0, min(max_pages, 20))
    plat_tuple = tuple(p.strip() for p in platforms.split(",") if p.strip()) if platforms else artist_discovery._DEFAULT_PLATFORMS
    extra_terms = [t.strip() for t in extra.split(",") if t.strip()] if extra else None
    cities_l = [c.strip() for c in cities.split(",") if c.strip()] if cities else None
    genres_l = [g.strip() for g in genres.split(",") if g.strip()] if genres else None
    negatives_l = [n.strip() for n in negatives.split(",") if n.strip()] if negatives else None
    cats_t = tuple(c.strip() for c in categories.split(",") if c.strip()) if categories else None
    key = (f"discover:{niche}:{plat_tuple}:{extra}:{max_per_query}:{region}:{int(with_emails)}:"
           f"{max_email_artists}:{max_pages}:{int(use_curated)}:{location}:{cities}:{genres}:"
           f"{negatives}:{categories}:{year}:{int(enrich)}:{max_enrich}")
    # History filtering must reflect the live store on every run — never cached.
    cached = None if skip_scraped else _cache.get(key)
    if cached is not None:
        return {**cached, "cache_hit": True}
    try:
        result = artist_discovery.discover_artists(
            niche, platforms=plat_tuple, extra_terms=extra_terms,
            max_per_query=max_per_query, region=region, with_emails=with_emails,
            max_email_artists=max_email_artists, max_web_pages=max_pages,
            curated=curated, location=location, cities=cities_l, genres=genres_l,
            negatives=negatives_l, categories=cats_t, year=year,
            enrich=enrich, max_enrich=max_enrich,
            skip_scraped=skip_scraped, history_path=history,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail={"code": "PROVIDER_ERROR", "message": str(exc)}) from exc
    result["fetched_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    if not skip_scraped:
        _cache.set(key, result)
    return result


@app.get("/api/discover/artists")
def discover_artists(
    niche: str = "",
    platforms: Optional[str] = None,
    extra: Optional[str] = None,
    max_per_query: int = 10,
    region: str = "us-en",
    with_emails: bool = False,
    max_email_artists: int = 3,
    max_pages: int = 8,
    curated: bool = False,
    location: Optional[str] = None,
    cities: Optional[str] = None,
    genres: Optional[str] = None,
    negatives: Optional[str] = None,
    categories: Optional[str] = None,
    year: Optional[int] = None,
    enrich: bool = False,
    max_enrich: int = 5,
    skip_scraped: bool = False,
    history: Optional[str] = None,
) -> dict[str, Any]:
    """Discover artist profile URLs from free web search (cached 2h).

    Generic mode: ``niche`` keyword phrase + optional ``platforms``/``extra``
    (comma-separated). Curated mode (``curated=true`` or ``location`` given):
    vetted location/genre library with ``cities``/``genres``/``negatives``/
    ``categories`` (comma-separated) and ``year``. ``with_emails`` runs the
    Spotify waterfall; ``enrich`` gathers emails + socials for the top leads.
    ``skip_scraped`` filters out previously-scraped artists (persistent history,
    never cached); ``history`` overrides the store path.
    """
    return _run_discovery(
        niche, platforms, extra, max_per_query, region, with_emails, max_email_artists,
        max_pages, curated, location, cities, genres, negatives, categories, year,
        enrich, max_enrich, skip_scraped, history,
    )


@app.get("/api/discover/artists/export")
def discover_artists_export(
    niche: str = "",
    platforms: Optional[str] = None,
    extra: Optional[str] = None,
    max_per_query: int = 10,
    region: str = "us-en",
    max_pages: int = 4,
    curated: bool = False,
    location: Optional[str] = None,
    cities: Optional[str] = None,
    genres: Optional[str] = None,
    negatives: Optional[str] = None,
    categories: Optional[str] = None,
    year: Optional[int] = None,
    max_enrich: int = 50,
    skip_scraped: bool = False,
    history: Optional[str] = None,
) -> FileResponse:
    """Discover + enrich artists and download an .xlsx (Artists + Emails sheets)."""
    result = _run_discovery(
        niche, platforms, extra, max_per_query, region, False, 0,
        max_pages, curated, location, cities, genres, negatives, categories, year,
        True, max_enrich, skip_scraped, history,
    )
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False, prefix="artist_discovery_")
    tmp.close()
    export_excel.export_xlsx(result, tmp.name)
    filename = f"artists_{(location or niche or 'discovery').replace(' ', '_')[:40]}.xlsx"
    return FileResponse(
        tmp.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=filename,
    )


def _extract_first_group(pattern: str, text: str) -> str | None:
    m = re.search(pattern, text)
    return m.group(1) if m else None


# --- Static frontend, EPK & Embed routes -------------------------------------------

PUBLIC_DIR = Path(__file__).resolve().parent.parent / "public"
STATIC_DIR = FRONTEND_DIR if (FRONTEND_DIR / "index.html").exists() else PUBLIC_DIR

if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")

    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    @app.get("/frontend/index.html", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/epk", include_in_schema=False)
    @app.get("/epk/{provider}/{obj_id}", include_in_schema=False)
    def epk_page(provider: Optional[str] = None, obj_id: Optional[str] = None) -> FileResponse:
        epk_file = STATIC_DIR / "epk.html"
        if epk_file.exists():
            return FileResponse(epk_file)
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/embed", include_in_schema=False)
    @app.get("/embed/{provider}/{obj_id}", include_in_schema=False)
    def embed_page(provider: Optional[str] = None, obj_id: Optional[str] = None) -> FileResponse:
        embed_file = STATIC_DIR / "embed.html"
        if embed_file.exists():
            return FileResponse(embed_file)
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/link", include_in_schema=False)
    @app.get("/link/{provider}/{obj_id}", include_in_schema=False)
    @app.get("/smart-link", include_in_schema=False)
    @app.get("/smart-link/{provider}/{obj_id}", include_in_schema=False)
    def smart_link_page(provider: Optional[str] = None, obj_id: Optional[str] = None) -> FileResponse:
        link_file = STATIC_DIR / "link.html"
        if link_file.exists():
            return FileResponse(link_file)
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/filter", include_in_schema=False)
    @app.get("/csv-filter", include_in_schema=False)
    @app.get("/filter-studio", include_in_schema=False)
    def filter_page() -> FileResponse:
        filter_file = STATIC_DIR / "filter.html"
        if filter_file.exists():
            return FileResponse(filter_file)
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/live", include_in_schema=False)
    @app.get("/live-scrape", include_in_schema=False)
    @app.get("/scrape-studio", include_in_schema=False)
    def live_page() -> FileResponse:
        live_file = STATIC_DIR / "live.html"
        if live_file.exists():
            return FileResponse(live_file)
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/live-opportunities", include_in_schema=False)
    @app.get("/live-opps", include_in_schema=False)
    @app.get("/opportunity-studio", include_in_schema=False)
    def live_opportunities_page() -> FileResponse:
        opps_file = STATIC_DIR / "live-opportunities.html"
        if opps_file.exists():
            return FileResponse(opps_file)
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/frontend/{file_path:path}", include_in_schema=False)
    def frontend_fallback(file_path: str) -> FileResponse:
        f = STATIC_DIR / file_path
        if f.exists() and f.is_file():
            return FileResponse(f)
        raise HTTPException(status_code=404, detail="File not found")

    @app.get("/favicon.ico", include_in_schema=False)
    @app.get("/favicon.png", include_in_schema=False)
    @app.get("/favicon.jpg", include_in_schema=False)
    def favicon() -> FileResponse:
        fav = PUBLIC_DIR / "favicon.jpg"
        if not fav.exists():
            fav = STATIC_DIR / "favicon.jpg"
        if fav.exists():
            return FileResponse(fav)
        raise HTTPException(status_code=404, detail="Favicon not found")
else:
    @app.get("/", include_in_schema=False)
    def index() -> dict[str, str]:
        return {"message": "frontend/ not found; API is available under /api"}


# --- Controllable in-page reel video smoke harness ---
#
# This is a tiny debugging harness that renders an untrusted HTML snippet inside
# a hidden browser context and returns evidence from the rendered DOM after a
# short wait. It is intended for tests / manual verification of the inline reel
# playback path only. It is NOT a public API surface.
import contextlib
from collections import OrderedDict
import uuid
import urllib.parse

_REEL_SMOKE: dict[str, dict[str, Any]] = {}

SMOKE_BASE = "data:text/html,PLACEHOLDER"


def _smoke_html_for(fid: str, body_html: str, wait_ms: int) -> str:
    """Wrap an HTML snippet in a minimal report harness.

    The harness runs the snippet, waits ``wait_ms``, then POSTs a JSON evidence
    blob to ``/api/reel-smoke?kind=evidence&fid=<fid>`` and redirects the
    top-level frame to a harmless about:blank so the tab does not hang.
    """
    wait_s = max(500, min(wait_ms, 60000))
    def _js():
        return (
            "(function(){\n"
            "  try {\n"
            "    window.__smoke_body = document.documentElement.innerHTML;\n"
            "    window.__smoke_fid = '" + fid + "';\n"
            "    setTimeout(function(){ window.__smoke_done = true; }, " + str(int(wait_s)) + ");\n"
            "  } catch(e){ window.__smoke_error = String(e); }\n"
            "})();"
        )
    return (
        "data:text/html;charset=utf-8,"
        + urllib.parse.quote(
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<script>" + _js() + "</script></head><body>"
            + body_html
            + "</body></html>"
        )
    )


@contextlib.contextmanager
def _temp_smoke_context(fid: str):
    token = str(uuid.uuid4())
    _REEL_SMOKE.setdefault(fid, {})
    _REEL_SMOKE[fid]["start"] = dt.datetime.now(dt.timezone.utc).isoformat()
    _REEL_SMOKE[fid]["context"] = token
    _REEL_SMOKE[fid]["done"] = False
    _REEL_SMOKE[fid]["evidence"] = None
    _REEL_SMOKE[fid]["error"] = None
    _REEL_SMOKE[fid]["ticks"] = 0
    try:
        yield
    finally:
        if _REEL_SMOKE.get(fid, {}).get("context") == token:
            _REEL_SMOKE[fid].pop("context", None)


@app.get("/api/reel-smoke")
def reel_smoke_get(fid: str, kind: str):
    """Read evidence from a running smoke context."""
    mission = _REEL_SMOKE.get(fid)
    if not mission:
        raise HTTPException(status_code=404, detail={"code":"NO_SMOKE","message":f"no smoke context for fid={fid}"})
    if kind == "evidence":
        mission["ticks"] = mission.get("ticks",0) + 1
        if mission.get("done"):
            return {"ok": True, "done": True, "ticks": mission["ticks"], "evidence": mission.get("evidence")}
        return {"ok": True, "done": False, "ticks": mission["ticks"], "evidence": mission.get("evidence")}
    if kind == "cancel":
        mission["done"] = True
        return {"ok": True, "cancelled": True}
    raise HTTPException(status_code=400, detail={"code":"BAD_KIND","message":f"unknown kind={kind}"})


@app.post("/api/reel-smoke")
async def reel_smoke_post(req: dict):
    """Start / inject into / wait on a smoke context."""
    fid = req.get("fid")
    kind = req.get("kind")
    if not fid or not isinstance(fid, str):
        raise HTTPException(status_code=400, detail={"code":"BAD_FID","message":"fid is required"})

    if kind == "setup":
        mission = _REEL_SMOKE.get(fid)
        if mission:
            return {"ok": False, "error": "fid already in use", "reused": True}
        _REEL_SMOKE[fid] = {
            "start": dt.datetime.now(dt.timezone.utc).isoformat(),
            "done": False,
            "evidence": None,
            "error": None,
            "ticks": 0,
            "kind": "setup",
        }
        return {"ok": True, "fid": fid}

    if kind in ("inject", "wait"):
        mission = _REEL_SMOKE.get(fid)
        if not mission:
            raise HTTPException(status_code=404, detail={"code":"NO_SMOKE","message":f"no smoke context for fid={fid}"})
        if mission.get("done"):
            return {"ok": False, "error":"already completed"}

        html = req.get("html") or ""
        wait_ms = int(req.get("wait_ms") or 3000)
        wait_ms = max(500, min(wait_ms, 60000))
        evidence_mask = req.get("evidence_mask") or []

        if kind == "inject":
            mission["html"] = html
            mission["wait_ms"] = wait_ms
            mission["evidence_mask"] = evidence_mask
            mission["start"] = dt.datetime.now(dt.timezone.utc).isoformat()
            return {"ok": True, "injected": True, "wait_ms": wait_ms}

        # kind == "wait": run the context
        async with _temp_smoke_context(fid):
            html = mission.get("html") or ""
            wait_ms = mission.get("wait_ms", wait_ms)
            evidence_mask = mission.get("evidence_mask", evidence_mask)

            try:
                from playwright.sync_api import sync_playwright

                # Playwright page expects a real URL. Use a data: URI so we do
                # not need to write anything to disk.
                page_url = _smoke_html_for(fid, html, wait_ms)
                evidence = _run_smoke_page(fid, page_url, wait_ms, evidence_mask)
                mission["evidence"] = evidence
                mission["done"] = True
                return {"ok": True, "done": True, "evidence": evidence}
            except Exception as exc:
                mission["error"] = f"{type(exc).__name__}: {exc}"
                mission["done"] = True
                return {"ok": False, "error": mission["error"]}

    raise HTTPException(status_code=400, detail={"code":"BAD_KIND","message":f"unknown kind={kind}"})


def _run_smoke_page(fid: str, page_url: str, wait_ms: int, evidence_mask: list[str]) -> dict[str, Any]:
    """Blocking helper that drives playwright for one smoke context."""
    out: dict[str, Any] = {"error": None, "evidence": {}}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox","--disable-dev-shm-usage"])
            try:
                ctx = browser.new_context()
                try:
                    page = ctx.new_page()
                    try:
                        page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
                        page.wait_for_timeout(wait_ms)
                        # evidence is extracted from the in-page JS flags that the
                        # snippet is expected to set. If the snippet renders the
                        # normal reel widget DOM instead, we also probe that DOM
                        # so the harness is usable even when the embedded snippet
                        # is the real frontend markup.
                        body = page.evaluate("() => window.__smoke_body || document.documentElement.innerHTML || ''")
                        done = page.evaluate("() => window.__smoke_done === true")
                        err = page.evaluate("() => window.__smoke_error || null")
                        raw: dict[str, Any] = {}
                        if isinstance(body, str):
                            raw["body_len"] = len(body)
                        if done:
                            raw["done"] = True
                        if err:
                            raw["js_error"] = err

                        # Also probe the real reel widget DOM if present.
                        dom = page.evaluate("""
                          () => {
                            const cards = Array.from(document.querySelectorAll('.post-card[data-post-code]'));
                            return cards.map(c => {
                              const video = c.querySelector('video.post-video');
                              const btn = c.querySelector('.post-play-btn');
                              const fallback = c.querySelector('.post-play-fallback');
                              const fallbackLink = c.querySelector('.post-fallback-link');
                              return {
                                code: c.getAttribute('data-post-code'),
                                video_src: video ? video.src : null,
                                poster_src: video ? video.poster : null,
                                readyState: video ? video.readyState : null,
                                networkState: video ? video.networkState : null,
                                duration: video ? video.duration : null,
                                fallback_hidden: fallback ? fallback.hidden : null,
                                fallback_link: fallbackLink ? fallbackLink.href : null,
                                play_button_visible: btn && btn.style.display !== 'none' && btn.offsetParent !== null,
                                play_button_playing: btn ? btn.classList.contains('playing') : false,
                              };
                            });
                          }
                        """)
                        if isinstance(dom, list):
                            raw["cards"] = dom

                        # Build final evidence only from the requested mask.
                        evidence: dict[str, Any] = OrderedDict()
                        if "body_len" in evidence_mask or not evidence_mask:
                            evidence["body_len"] = raw.get("body_len")
                        if "done" in evidence_mask or not evidence_mask:
                            evidence["done"] = raw.get("done")
                        if "js_error" in evidence_mask or not evidence_mask:
                            evidence["js_error"] = raw.get("js_error")
                        if "cards" in evidence_mask or not evidence_mask:
                            evidence["cards"] = raw.get("cards")
                        out["evidence"] = dict(evidence)
                    finally:
                        try:
                            page.close()
                        except Exception:
                            pass
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out

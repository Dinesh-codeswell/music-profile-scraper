"""Spotify-anchored artist → social-handles resolution (MR-1 demo of "identity resolution").

Verified fact this is built on: a Spotify artist profile's ``external_links``
contains the artist's own Facebook/Instagram/Twitter URLs **when the artist has
filled them in** — Prateek Kuhad: 4 links (``facebook.com/prateekkuhadmusic``,
``instagram.com/prateekkuhad``, ``twitter.com/prateekkuhad``, Wikipedia);
**Arijit Singh: zero links**. So the anchor is best-effort and every derived
handle is a *candidate* to confirm, never a certainty.

Anchor resolution order:
1. A pasted Spotify artist URL / URI is trusted directly — the id in the URL
   is the anchor, no name search needed.
2. ``spotify_provider.resolve(name)`` — exact match → anchor.
3. Ambiguous name search (normal for popular names) → best candidate: exact
   name match preferred, else the top candidate.

Enrichment around the anchor (profile fetch, handle derivation, provider
fetches, YouTube search) is all best-effort: a failure degrades that branch
only, never the whole result.

Twitter/X and SoundCloud are deliberately returned as
``{"handle": …, "status": "unsupported", "note": …}`` — no working free source
exists for either yet (see ``backend/provider_probes.py``). The handle is still
surfaced so the frontend can show it with a manual link instead of dropping it:
the "omitted, not zeroed" principle.
"""
from __future__ import annotations

import re
from typing import Any

from . import spotify_provider, youtube_provider, facebook_provider, instagram_provider

# Direct Spotify artist references (URL paste is a valid anchor on its own).
# Real artist ids are 22 base62 chars; we accept a looser shape so any pasted
# artist URL anchors the resolution — enrichment around it is best-effort.
_SPOTIFY_URL_RE = re.compile(r"open\.spotify\.com/(?:intl-[a-z]{2}/)?artist/([A-Za-z0-9]{4,24})")
_SPOTIFY_URI_RE = re.compile(r"spotify:artist:([A-Za-z0-9]{4,24})")

# Match handles in social URLs extracted from Spotify external_links.
_HANDLE_RE = {
    "instagram": re.compile(r"instagram\.com/([A-Za-z0-9_](?:[A-Za-z0-9_]|\.){0,29})"),
    "facebook": re.compile(r"facebook\.com/([A-Za-z0-9.](?:[A-Za-z0-9.]|_){0,39})"),
    # X rebranded but Spotify links still use either domain.
    "twitter": re.compile(r"(?:twitter\.com|x\.com)/([A-Za-z0-9_]{1,15})"),
    "soundcloud": re.compile(r"soundcloud\.com/(?:[\w-]+/)?([A-Za-z0-9_-]{1,31})"),
}

# Platforms with a working free provider — these get fetched when derived.
_FETCHABLE_PLATFORMS = ("instagram", "facebook")
# Recognised from Spotify links but with no working free provider wired in yet.
# Emitted as status markers carrying the derived handle (never fetched).
_UNSUPPORTED_PLATFORMS = {
    "twitter": "no free source — X requires account cookies (see backend/provider_probes.py)",
    "soundcloud": "recognised, but no SoundCloud provider is wired in yet (see backend/provider_probes.py)",
}


def _extract_handle(url: str, platform: str) -> str | None:
    """Try to pull a bare username from a social URL."""
    m = _HANDLE_RE[platform].search(url)
    return m.group(1) if m else None


def _collect_links(external_links: Any) -> list[str]:
    """Normalize Spotify external_links (strings or link dicts) to URL strings."""
    links: list[str] = []
    for item in external_links or []:
        if isinstance(item, str):
            links.append(item)
        elif isinstance(item, dict):
            u = item.get("url") or item.get("href")
            if isinstance(u, str):
                links.append(u)
    return links


def _fetch_platform(provider_name: str, handle: str, mod) -> dict[str, Any]:
    """Fetch one derived handle; failure yields a status dict, not an exception."""
    try:
        prof = mod.fetch(handle)
        prof.fetched_at = ""  # keep consistent with API layer timestamping
        return prof.model_dump()
    except Exception as exc:  # noqa: BLE001 — each platform is independent
        code = "not_found" if "not found" in str(exc).lower() else "error"
        return {"handle": handle, "status": code, "error": str(exc)}


def resolve_artist_socials(artist_name: str) -> dict[str, Any]:
    """Resolve an artist's social media profiles anchored on their Spotify profile.

    Workflow:
    1. Anchor: a pasted Spotify artist URL/URI is used directly, otherwise
       ``spotify_provider.resolve(name)`` — exact match, or the best candidate
       (exact name preferred, else top result) when the search is ambiguous.
    2. ``spotify_provider.fetch_artist(id)`` → ``external_links`` (best-effort).
    3. regex ``instagram.com/<h>``, ``facebook.com/<h>``, ``twitter.com|x.com/<h>``
       → handles.
    4. for each derived handle: try the matching social provider ``fetch()``
       (each independent; failure → ``{"status": "not_found"|"error", …}``).
    5. YouTube: no anchor in Spotify links (verified) →
       ``youtube_provider.resolve(name)`` → top candidates, flagged
       ``needs_confirmation=True``.

    Twitter/X and SoundCloud are recognised from the artist's Spotify links and
    surfaced in ``platforms`` as ``status: "unsupported"`` markers carrying the
    derived handle — there is no working free provider wired in yet (see
    ``backend/provider_probes.py``), so they are never fetched, only shown.

    Returns:
        A dict with keys ``anchor``, ``derived_from``, ``platforms``, and
        ``youtube_candidates``. ``error`` is present only when no anchor could
        be established at all.
    """
    query = artist_name.strip()

    # 1. Establish the anchor.
    anchor_id: str | None = None
    anchor_name: str | None = None
    from_url = False
    m = _SPOTIFY_URL_RE.search(query) or _SPOTIFY_URI_RE.search(query)
    if m:
        anchor_id = m.group(1)
        anchor_name = query  # best label until the profile fetch fills it in
        from_url = True
    else:
        sp_resolve = spotify_provider.resolve(query)
        if sp_resolve.resolved and sp_resolve.id:
            anchor_id = sp_resolve.id
            anchor_name = sp_resolve.name or query
        elif sp_resolve.candidates:
            # Ambiguity is normal for name searches — take the best match and
            # let the caller confirm (the UI shows candidates for direct
            # resolves; here we anchor on the best one and stay best-effort).
            exact = [c for c in sp_resolve.candidates if (c.name or "").casefold() == query.casefold()]
            best = exact[0] if exact else sp_resolve.candidates[0]
            anchor_id = best.id
            anchor_name = best.name or query

    if not anchor_id:
        return {
            "anchor": None,
            "derived_from": "spotify_external_links",
            "platforms": {},
            "youtube_candidates": [],
            "error": f"Could not resolve '{artist_name}' on Spotify",
        }

    # 2. Enrichment: the Spotify profile gives us external_links (best-effort —
    #    0 links on a top artist is normal, and a pasted URL may not resolve).
    links: list[str] = []
    fetch_error: str | None = None
    try:
        sp_profile = spotify_provider.fetch_artist(anchor_id)
        anchor_name = sp_profile.name or anchor_name
        links = _collect_links(sp_profile.external_links)
    except Exception as exc:  # noqa: BLE001 — anchor stands on its own
        fetch_error = str(exc)

    anchor: dict[str, Any] = {"provider": "spotify", "id": anchor_id, "name": anchor_name}
    if from_url and fetch_error:
        anchor["note"] = f"URL anchor; Spotify profile enrichment failed: {fetch_error}"

    # 3. Derive handles from external_links (each is a URL string).
    derived: dict[str, str] = {}  # platform -> handle
    for url in links:
        for platform in (*_FETCHABLE_PLATFORMS, *_UNSUPPORTED_PLATFORMS):
            if platform in derived:
                continue
            h = _extract_handle(url, platform)
            if h:
                derived[platform] = h

    # 4. Try to fetch each derived social handle (independent, best-effort).
    platforms: dict[str, Any] = {}
    if derived.get("instagram"):
        platforms["instagram"] = _fetch_platform(
            "instagram", derived["instagram"], instagram_provider
        )
    if derived.get("facebook"):
        platforms["facebook"] = _fetch_platform(
            "facebook", derived["facebook"], facebook_provider
        )
    # Unsupported platforms: surface the derived handle + why it is not fetched.
    for platform, note in _UNSUPPORTED_PLATFORMS.items():
        handle = derived.get(platform)
        if handle:
            platforms[platform] = {"handle": handle, "status": "unsupported", "note": note}

    # 5. YouTube — resolve by name (no Spotify anchor for YouTube, verified).
    #    A pasted Spotify URL is not a YouTube query, so skip it there.
    yt_candidates: list[dict[str, Any]] = []
    if not from_url:
        try:
            yt_resolve = youtube_provider.resolve(query)
            for c in yt_resolve.candidates[:6]:
                yt_candidates.append(
                    {"id": c.id, "name": c.name, "needs_confirmation": True}
                )
        except Exception:  # noqa: BLE001 — YouTube is best-effort in this flow
            pass

    return {
        "anchor": anchor,
        "derived_from": "spotify_external_links",
        "platforms": platforms,
        "youtube_candidates": yt_candidates,
    }

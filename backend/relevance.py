"""Indie relevance gate — keep mid-tier / starting independents, drop giants.

The outreach target is emerging and mid-level independent artists, NOT mainstream
giants (A.R. Rahman, playback singers, charting acts). Free signals only:

* Spotify ``monthly_listeners`` + ``world_rank`` (via ``spotify_provider``). A
  world rank is only published for charting artists, so its mere presence is a
  giant signal; a listener ceiling separates mid/emerging from established.
* Genre tags (e.g. from MusicBrainz) — playback / Bollywood / film music are
  excluded outright.

``classify`` is pure (no network). ``fetch_popularity`` is a best-effort Spotify
lookup. ``assess`` combines them, using injected stats when already available so
we never double-fetch. No logins, no API keys.
"""
from __future__ import annotations

from typing import Any

DEFAULT_LISTENER_CEILING = 500_000  # keep <= this many monthly listeners (mid + emerging)
EMERGING_MAX = 50_000               # below this == starting / emerging
GIANT_MIN = 5_000_000               # above this == giant regardless of ceiling

_MAINSTREAM_GENRES = (
    "playback", "playback singer", "bollywood", "filmi", "film music",
    "film soundtrack", "hindi film", "tamil film", "telugu film",
)


def _mainstream_genre(genres: Any) -> str | None:
    for g in genres or []:
        gl = str(g).casefold()
        if any(bad in gl for bad in _MAINSTREAM_GENRES):
            return str(g)
    return None


def classify(
    monthly_listeners: int | None = None,
    world_rank: int | None = None,
    genres: Any = None,
    *,
    ceiling: int = DEFAULT_LISTENER_CEILING,
) -> dict[str, Any]:
    """Pure tier + relevance decision. ``relevant=False`` means drop from outreach."""
    base = {"monthly_listeners": monthly_listeners, "world_rank": world_rank, "ceiling": ceiling}

    mg = _mainstream_genre(genres)
    if mg:
        return {**base, "tier": "mainstream", "relevant": False, "reason": f"mainstream genre: {mg}"}
    if world_rank is not None:
        return {**base, "tier": "giant", "relevant": False, "reason": f"Spotify world rank #{world_rank} (charting)"}
    if monthly_listeners is None:
        return {**base, "tier": "unknown", "relevant": True, "reason": "no popularity data — kept (indie intent assumed)"}
    if monthly_listeners > GIANT_MIN:
        return {**base, "tier": "giant", "relevant": False, "reason": f"{monthly_listeners:,} monthly listeners (> {GIANT_MIN:,})"}
    if monthly_listeners > ceiling:
        return {**base, "tier": "established", "relevant": False, "reason": f"{monthly_listeners:,} monthly listeners above ceiling {ceiling:,}"}
    if monthly_listeners >= EMERGING_MAX:
        return {**base, "tier": "mid", "relevant": True, "reason": f"{monthly_listeners:,} monthly listeners (mid-tier)"}
    return {**base, "tier": "emerging", "relevant": True, "reason": f"{monthly_listeners:,} monthly listeners (emerging)"}


def fetch_popularity(name: str | None) -> dict[str, Any]:
    """Best-effort Spotify popularity lookup by artist name. {} on any failure."""
    if not name:
        return {}
    try:
        from . import spotify_provider
        res = spotify_provider.resolve(name)
        aid = res.id or (res.candidates[0].id if res.candidates else None)
        if not aid:
            return {}
        prof = spotify_provider.fetch_artist(aid)
        return {
            "monthly_listeners": prof.stats.get("monthly_listeners"),
            "followers": prof.stats.get("followers"),
            "world_rank": prof.stats.get("world_rank"),
        }
    except Exception:  # noqa: BLE001 — relevance must never break discovery
        return {}


def assess(
    name: str | None = None,
    *,
    monthly_listeners: int | None = None,
    world_rank: int | None = None,
    genres: Any = None,
    ceiling: int = DEFAULT_LISTENER_CEILING,
    lookup: bool = True,
) -> dict[str, Any]:
    """Classify, fetching Spotify popularity only when stats weren't supplied."""
    if monthly_listeners is None and world_rank is None and lookup and name:
        pop = fetch_popularity(name)
        monthly_listeners = pop.get("monthly_listeners")
        world_rank = pop.get("world_rank")
    return classify(monthly_listeners, world_rank, genres, ceiling=ceiling)
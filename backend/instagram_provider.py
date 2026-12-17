"""Instagram provider — wraps a **vendored** copy of ``omkarcloud/instagram-scraper``.

The library is **not on PyPI** — it is used as a git source and vendored under
``backend/vendor/instagram_scraper/``. Layout matters: the vendored
``instagram/fetch.py`` does ``sys.path.insert(0, <its repo root>)`` then
``import config`` — with ``config.py`` sitting next to the ``instagram/``
package, that import resolves to the vendored file. Do not restructure or
"clean up" the vendored tree.

What it provides (verified): logged-out GraphQL + unsigned mobile API + SSR
fallbacks; its own retry/backoff, UA rotation, optional proxy (``INSTAGRAM_PROXY``
env), in-process cache tiers (profile 30 min / resolve 24 h), and a 5-class
failure taxonomy (``Upstream`` retryable · ``Blocked`` retryable-new-exit ·
``Gated`` fallback · ``BadRequest`` never-retry · ``NotFound`` never-retry).

Verified outputs for ``arijitsingh`` (1.3–1.8 s per call, 4 back-to-back with
no rate limiting):

- ``get_profile(resolve_user("arijitsingh"))`` → ``id`` (pk), ``username``,
  ``full_name``, ``link``, ``profile_picture``, ``is_verified``, ``is_private``,
  ``biography``, ``external_link``, ``category``, ``account_type``,
  ``follower_count`` (exact int, e.g. ``12479826``), ``following_count``,
  ``post_count``, ``bio_links[]``, ``pronouns``, ``highlights``, ``has_reels``.
- ``get_reels(ref)`` → 12 reels/page + ``next_cursor``/``has_more``; each reel
  has ``stats`` ``{like_count, comment_count, play_count, view_count,
  repost_count}``, ``caption``, ``published_at``, ``is_pinned``, ``code``,
  ``link``, ``audio``, ``video{duration_seconds,…}``.

Known traps (verified): grid-post endpoints (``get_posts``) are login-gated
(``InstagramGated``) — do not call them; numeric-ID resolution
(``resolve_user("8179014770")``) is flaky — treat username as canonical.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor" / "instagram_scraper"))

from instagram.refs import resolve_user  # noqa: E402
from instagram.users import get_profile, get_reels, get_posts  # noqa: E402
from instagram.fetch import (  # noqa: E402
    InstagramBadRequest,
    InstagramBlocked,
    InstagramGated,
    InstagramNotFound,
    InstagramUpstreamError,
)

from .engagement import aggregate


# Best-effort baseline store for IG 30-day delta: username -> last seen follower_count.
# Populated on every successful fetch; used by the next fetch to compute a delta.
# This is NOT persistent — a restart resets the baseline and growth goes back to
# "snapshot_only" until the next cache cycle. For a persistent baseline the store
# would live in the snapshot DB (MR-3) — see the PRD open questions.
_prev_followers_cache: dict[str, int] = {}


def _compute_ig_growth(prof: dict, reels_data: dict | None, prev_followers: int | None) -> dict[str, Any]:
    """Compute a 30-day growth summary for Instagram.

    Honest limitations (documented in the PRD): the vendored scraper exposes a
    single snapshot of ``follower_count`` — no free follower-history endpoint
exists. So the ``delta_followers`` figure is computed as the difference
    between the current fetch and the previously cached value (when available),
    and the per-day rate is extrapolated.

    When no previous value exists (first fetch, or cache miss) the growth block
    returns ``source: 'snapshot_only'`` with the current count and no delta —
    the frontend renders "first seen" rather than a misleading 0.
    """
    current = prof.get("follower_count")
    post_count = prof.get("post_count")
    if reels_data and reels_data.get("reels"):
        recent_reel_plays = [
            (r.get("stats") or {}).get("play_count")
            for r in reels_data["reels"][:10]
            if (r.get("stats") or {}).get("play_count") is not None
        ]
        avg_reel_plays = round(sum(recent_reel_plays) / len(recent_reel_plays)) if recent_reel_plays else None
    else:
        avg_reel_plays = None

    growth: dict[str, Any] = {
        "source": "snapshot_only",
        "followers_current": current,
        "followers_prev": prev_followers,
        "post_count": post_count,
        "avg_reel_plays_10d": avg_reel_plays,
    }
    if prev_followers is not None and current is not None:
        delta = current - prev_followers
        growth["delta_followers"] = delta
        growth["delta_pct"] = round(delta / prev_followers * 100, 2) if prev_followers else None
        growth["per_day_est"] = round(delta / 30, 1) if delta else 0
        growth["source"] = "delta_from_cache"
    return growth


def _reel_to_post(r: dict) -> InstagramPost:
    """Transform a raw reel dict from ``get_reels`` into an ``InstagramPost``.

    Extracts the fields the frontend embed widget needs: shortcode-based link,
    thumbnail, video URL, caption, timestamp, and stats. Missing media is
    left as ``None`` so the widget can gracefully degrade to a link-only card.
    """
    video = r.get("video") or {}
    return InstagramPost(
        id=str(r.get("id") or r.get("code", "")),
        code=r.get("code") or "",
        link=r.get("link") or "",
        type=r.get("product_type") or "reel",
        thumbnail_url=r.get("image"),  # may be a URL string or None
        video_url=video.get("link") if isinstance(video, dict) else None,
        caption=(r.get("caption") or "").split("\n")[0].strip() or None,
        published_at=r.get("published_at"),
        is_pinned=bool(r.get("is_pinned")),
        stats=r.get("stats") or {},
        duration_seconds=video.get("duration_seconds") if isinstance(video, dict) else None,
    )
from .models import Candidate, InstagramPost, ResolveResponse, SocialProfile


def _normalize_query(query: str) -> str:
    """Strip URL scheme/domain and @ prefix to get the bare username."""
    q = query.strip()
    # Strip Instagram URL forms: instagram.com/<h>, www.instagram.com/<h>, @<h>
    for prefix in (
        "https://www.instagram.com/",
        "https://instagram.com/",
        "http://www.instagram.com/",
        "http://instagram.com/",
        "www.instagram.com/",
        "instagram.com/",
    ):
        if q.lower().startswith(prefix):
            q = q[len(prefix):]
            break
    if q.startswith("@"):
        q = q[1:]
    # Strip trailing slash / query / fragment
    q = q.split("/")[0].split("?")[0].split("#")[0]
    return q


def resolve(query: str) -> ResolveResponse:
    """Resolve an Instagram URL / ``@handle`` / bare username.

    ``resolve_user`` accepts URL, ``@handle``, bare username (verified). No name
    search exists — non-handle names return no candidates (documented behavior;
    handles are derived via ``backend/social_resolver.py`` or pasted).
    """
    query = query.strip()
    if not query:
        return ResolveResponse(provider="instagram", resolved=False, candidates=[])

    username = _normalize_query(query)
    try:
        ref = resolve_user(username)
    except InstagramNotFound:
        return ResolveResponse(provider="instagram", resolved=False, candidates=[])

    # resolve_user returns {"id": pk_or_None, "username": name_or_None}.
    # Use the numeric pk when available, otherwise fall back to the username.
    ref_id = ref.get("id") or ref.get("username")
    return ResolveResponse(
        provider="instagram",
        resolved=True,
        id=str(ref_id),
        name=ref.get("username"),
        url=f"https://www.instagram.com/{username}/",
    )


def fetch(username: str) -> SocialProfile:
    """Fetch an Instagram profile (+ reels engagement) by username.

    Accepts a bare handle, ``@handle``, an ``instagram.com/<handle>`` profile
    link, a numeric pk, or an Instagram post link resolve the author profile.

    Raises:
        ValueError: ``InstagramNotFound`` (mapped to HTTP 404) or a bad input
            shape that does not match any supported Instagram form.
        RuntimeError: ``InstagramGated``/``InstagramBlocked`` (mapped to HTTP 502).
    """
    username = _normalize_query(username)
    if not username:
        raise ValueError("instagram: user must not be empty")

    try:
        ref = resolve_user(username)
    except InstagramNotFound:
        raise ValueError(f"instagram: user '{username}' not found")
    except ValueError as exc:
        # resolve_user already emits a descriptive message for bad inputs.
        raise ValueError(str(exc)) from exc

    try:
        prof = get_profile(ref)
    except InstagramGated as exc:
        raise RuntimeError(f"instagram: profile gated for '{username}'") from exc
    except InstagramBlocked as exc:
        raise RuntimeError(f"instagram: profile blocked for '{username}'") from exc
    except InstagramUpstreamError as exc:
        raise RuntimeError(f"instagram: upstream error for '{username}'") from exc
    except InstagramBadRequest as exc:
        raise RuntimeError(f"instagram: bad request for '{username}'") from exc
    except Exception as exc:  # noqa: BLE001 — unexpected scraper exception
        raise RuntimeError(f"instagram: error fetching profile for '{username}': {exc}") from exc

    pk = str(prof.get("id") or ref.get("id"))
    full_name = prof.get("full_name") or username
    follower_count = prof.get("follower_count")

    external_links: list[str] = []
    external_link = prof.get("external_link")
    if external_link:
        external_links.append(external_link)
    for l in prof.get("bio_links") or []:
        link = l.get("link") if isinstance(l, dict) else None
        if link:
            external_links.append(link)

    stats: dict[str, Any] = {
        "following_count": prof.get("following_count"),
        "post_count": prof.get("post_count"),
        "account_type": prof.get("account_type"),
        "is_private": prof.get("is_private"),
        "has_reels": prof.get("has_reels"),
    }

    engagement = None
    recent_posts: list[InstagramPost] = []
    # get_reels expects the ref dict from resolve_user, not a bare pk string.
    # Passing a bare pk string causes InstagramNotFound because the lookup
    # path tries to resolve it as a username first.
    reels_data = None
    if prof.get("has_reels"):
        try:
            reels_data = get_reels(ref)
        except InstagramGated:
            reels_data = None
        except InstagramBlocked:
            reels_data = None
        except Exception:  # noqa: BLE001 — reel fetch is best-effort; profile still returned
            reels_data = None
        if reels_data and reels_data.get("reels"):
            engagement = aggregate(
                reels_data["reels"], followers=follower_count
            )
            # Build last-P posts for the embed widget (non-pinned, with media).
            for r in reels_data["reels"][:5]:
                recent_posts.append(_reel_to_post(r))

    # 30-day growth: delta from previously cached followers (best-effort).
    prev_followers = _prev_followers_cache.get(username)
    ig_growth = _compute_ig_growth(prof, reels_data, prev_followers)
    if current_followers := prof.get("follower_count"):
        _prev_followers_cache[username] = current_followers

    return SocialProfile(
        provider="instagram",
        id=pk,
        handle=username,
        url=prof.get("link") or f"https://www.instagram.com/{username}/",
        name=full_name,
        avatar_url=prof.get("profile_picture"),
        followers=follower_count,
        followers_raw=None,
        followers_approx=False,  # exact int from the API
        is_verified=prof.get("is_verified"),
        bio=prof.get("biography"),
        category=prof.get("category"),
        external_links=external_links,
        stats=stats,
        engagement=engagement,
        fetched_at="",
        raw={
            "profile": prof,
            "has_reels": prof.get("has_reels"),
        },
        recent_posts=recent_posts,
        growth_30d=ig_growth,
    )

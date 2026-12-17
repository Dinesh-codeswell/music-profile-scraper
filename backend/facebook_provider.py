"""Facebook provider — wraps PyPI ``facebook-pages-scraper`` (no key).

Resolve-only-by-handle: name search does not exist in this library, so a bare
artist name that is not itself a page username returns no candidates. Handles
must be derived (e.g. via ``backend/social_resolver.py``) or pasted.

Follower counts arrive rounded as strings like ``"28M followers"`` and are
parsed with ``parse_count`` → ``followers_approx=True``. The field
``page_likes`` exists in the library but Facebook no longer publishes it in
public HTML, so it is always ``None`` and not displayed.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from facebook_page_scraper import FacebookPageScraper

from .models import Candidate, ResolveResponse, SocialProfile


_fb_prev_cache: dict[str, int] = {}


def parse_count(raw: str | None) -> tuple[int | None, bool]:
    """Parse a Facebook-style follower string into an integer and an approx flag.

    Examples::
        "28M followers"   -> (28_000_000, True)
        "154K followers"  -> (154_000, True)
        "1,234 followers" -> (1234, True)
        "987 followers"   -> (987, False)
        None              -> (None, False)
    """
    if not raw:
        return None, False
    m = re.search(r"([\d,.]+)\s*([KMB])?", raw, re.IGNORECASE)
    if not m:
        return None, False
    num = float(m.group(1).replace(",", ""))
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(
        (m.group(2) or "").upper(), 1
    )
    approx = bool(m.group(2)) or "," in m.group(1)
    return int(num * mult), approx


def _extract_handle_from_url(page_url: str) -> str:
    """Pull the page username from a Facebook page URL."""
    m = re.search(r"facebook\.com/(?:[^\s/]*?/)?([^/?#\s]+)", page_url)
    if m:
        seg = m.group(1)
        # Strip query/hash fragments that sneak into the segment
        seg = seg.split("?")[0].split("#")[0]
        if seg and seg not in ("plugins", "sharer", "like", "login"):
            return seg
    return ""


def resolve(query: str) -> ResolveResponse:
    """Resolve a Facebook page URL or bare username.

    Accepted forms: ``facebook.com/<page>``, ``web.facebook.com/...``,
    ``m.facebook.com/...``, or a bare username. Name search is not available.
    """
    query = query.strip()
    if not query:
        return ResolveResponse(provider="facebook", resolved=False, candidates=[])

    # Detect whether the query looks like a URL; otherwise treat as username.
    if re.match(r"https?://(?:www\.|web\.|m\.)?facebook\.com/", query, re.IGNORECASE):
        username = _extract_handle_from_url(query)
        if not username:
            return ResolveResponse(provider="facebook", resolved=False, candidates=[])
        try:
            info = FacebookPageScraper.PageInfo(username)
        except Exception:
            return ResolveResponse(provider="facebook", resolved=False, candidates=[])
        if info is None:
            return ResolveResponse(provider="facebook", resolved=False, candidates=[])
        return ResolveResponse(
            provider="facebook",
            resolved=True,
            id=info.get("page_id") or username,
            name=info.get("page_name"),
            url=info.get("page_url"),
        )

    # Bare username or page id
    try:
        info = FacebookPageScraper.PageInfo(query)
    except Exception:
        return ResolveResponse(provider="facebook", resolved=False, candidates=[])
    if info is None:
        return ResolveResponse(provider="facebook", resolved=False, candidates=[])
    return ResolveResponse(
        provider="facebook",
        resolved=True,
        id=info.get("page_id") or query,
        name=info.get("page_name"),
        url=info.get("page_url") or f"https://www.facebook.com/{query}",
    )


def fetch(handle_or_id: str) -> SocialProfile:
    """Fetch a Facebook page profile by URL or username.

    Raises ``ValueError`` (mapped to HTTP 404 by the API layer) when the page
    does not exist (``PageInfo`` returns ``None``).
    """
    info = FacebookPageScraper.PageInfo(handle_or_id)
    if info is None:
        raise ValueError(f"facebook: page '{handle_or_id}' not found")

    followers_raw = info.get("page_followers")
    followers, followers_approx = parse_count(followers_raw)

    handle = _extract_handle_from_url(info.get("page_url") or "")
    if not handle:
        handle = info.get("page_id") or handle_or_id

    # Build external links list from whatever the library exposes.
    external_links: list[str] = []
    for key in ("page_website", "page_email", "page_social_accounts"):
        val = info.get(key)
        if val:
            if isinstance(val, str):
                external_links.append(val)
            elif isinstance(val, list):
                external_links.extend(str(v) for v in val if v)

    raw: dict[str, Any] = {}
    for k in info:
        raw[k] = info[k]

    # 30-day growth: snapshot-only (no free Facebook follower-history API).
    # Delta is best-effort from the in-memory baseline; first fetch returns
    # source='snapshot_only' with no delta.
    growth_30d: dict[str, Any] | None = None
    if followers is not None:
        prev = _fb_prev_cache.get(handle_or_id)
        growth_30d = {
            "source": "snapshot_only",
            "followers_current": followers,
            "followers_prev": prev,
            "followers_raw": followers_raw,
            "is_approximate": followers_approx,
        }
        if prev is not None:
            delta = followers - prev
            growth_30d["delta_followers"] = delta
            growth_30d["delta_pct"] = round(delta / prev * 100, 2) if prev else None
            growth_30d["per_day_est"] = round(delta / 30, 1) if delta else 0
            growth_30d["source"] = "delta_from_cache"
        _fb_prev_cache[handle_or_id] = followers

    return SocialProfile(
        provider="facebook",
        id=info.get("page_id") or handle,
        handle=handle,
        url=info.get("page_url") or f"https://www.facebook.com/{handle}",
        name=info.get("page_name") or handle,
        avatar_url=info.get("profile_pic"),
        cover_url=info.get("cover_photo"),
        followers=followers,
        followers_raw=followers_raw,
        followers_approx=followers_approx,
        is_verified=None,  # not exposed by the public scraper
        bio=info.get("page_intro") or info.get("page_about"),
        category=info.get("page_category"),
        external_links=external_links,
        stats={
            "page_talking_count": info.get("page_talking_count"),
            "page_creation_date": info.get("page_creation_date"),
            "is_business_page": info.get("is_business_page"),
            # page_likes is always None (FB omits it from public HTML) — do not store
        },
        fetched_at="",
        raw=raw,
        growth_30d=growth_30d,
    )

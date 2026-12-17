"""Twitter/X provider — free, no-auth profile reads via the FxEmbed public API.

FxEmbed (the FixTweet worker, vendored reference at
``Useful OS Projects/FxEmbed-main``) exposes ``https://api.fxtwitter.com/<handle>``
which returns a public profile JSON **without any login, cookie or API key**:

- ``user.description`` — the bio text (often carries a booking email).
- ``user.website.url`` — the profile's external link, **already expanded** from
  t.co to the real destination (a web-crawl seed).
- ``user.raw_description.facets`` — links embedded in the bio itself.
- ``user.followers`` / ``name`` / ``avatar_url`` / ``banner_url`` / ``location``.

Verified live: ``charlieputh`` → bio "Music enjoyer!", website ``charlieputh.com``;
``spotify`` → 21.7M followers. This supersedes cookie-based X scrapers (xfetch /
twitter-cli) for the free waterfall — no account, no ban risk.

Limits (honest): no name search (X search is auth-gated), so handles must be
derived from Spotify external_links or artist discovery, never guessed. The
public instance is rate-limited and best-effort; a failure degrades this branch
only. Suspended/missing handles return ``code != 200`` → mapped to ValueError.
"""
from __future__ import annotations

from typing import Any

from curl_cffi import requests as cffi_requests

from .models import SocialProfile

_API = "https://api.fxtwitter.com/{handle}"
_TIMEOUT = 15


def _normalize_query(query: str) -> str:
    """Strip X/Twitter URL forms and @ prefix to a bare handle."""
    q = query.strip()
    for prefix in (
        "https://www.twitter.com/", "https://twitter.com/",
        "https://www.x.com/", "https://x.com/",
        "http://www.twitter.com/", "http://twitter.com/",
        "http://www.x.com/", "http://x.com/",
        "www.twitter.com/", "twitter.com/", "www.x.com/", "x.com/",
    ):
        if q.lower().startswith(prefix):
            q = q[len(prefix):]
            break
    if q.startswith("@"):
        q = q[1:]
    return q.split("/")[0].split("?")[0].split("#")[0]


def _facet_urls(facets: Any) -> list[str]:
    """Pull destination URLs out of bio facets, defensively (shape varies)."""
    urls: list[str] = []
    for f in facets or []:
        if not isinstance(f, dict):
            continue
        for key in ("url", "expanded_url", "display_url"):
            v = f.get(key)
            if isinstance(v, str) and v.startswith(("http://", "https://")):
                urls.append(v)
                break
    return urls


def fetch(handle: str) -> SocialProfile:
    """Fetch a public X/Twitter profile by handle via the free FxEmbed API.

    Accepts a bare handle, ``@handle``, or a twitter.com/x.com profile URL.

    Raises:
        ValueError: empty input, or the handle is missing/suspended (code 404).
        RuntimeError: upstream/rate-limit/transport failure (mapped to HTTP 502).
    """
    handle = _normalize_query(handle)
    if not handle:
        raise ValueError("twitter: handle must not be empty")

    try:
        resp = cffi_requests.get(
            _API.format(handle=handle), impersonate="chrome", timeout=_TIMEOUT
        )
    except Exception as exc:  # noqa: BLE001 — transport failure
        raise RuntimeError(f"twitter: request failed for '{handle}': {exc}") from exc

    if resp.status_code == 404:
        raise ValueError(f"twitter: user '{handle}' not found")
    if resp.status_code != 200:
        raise RuntimeError(f"twitter: upstream HTTP {resp.status_code} for '{handle}'")

    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"twitter: invalid JSON for '{handle}': {exc}") from exc

    code = data.get("code", 200)
    if code == 404:
        raise ValueError(f"twitter: user '{handle}' not found")
    if code != 200:
        raise RuntimeError(f"twitter: API code {code} for '{handle}': {data.get('message')}")

    user = data.get("user") or {}
    if not user:
        raise ValueError(f"twitter: user '{handle}' not found")

    screen_name = user.get("screen_name") or handle
    bio = user.get("description") or None

    external_links: list[str] = []
    website = user.get("website")
    if isinstance(website, dict) and website.get("url"):
        external_links.append(str(website["url"]))
    elif isinstance(website, str) and website:
        external_links.append(website)
    for u in _facet_urls((user.get("raw_description") or {}).get("facets")):
        if u not in external_links:
            external_links.append(u)

    followers = user.get("followers")
    stats: dict[str, Any] = {
        "following": user.get("following"),
        "tweets": user.get("tweets"),
        "media_count": user.get("media_count"),
        "location": user.get("location"),
        "joined": user.get("joined"),
        "protected": user.get("protected"),
    }

    return SocialProfile(
        provider="twitter",
        id=str(user.get("id") or screen_name),
        handle=screen_name,
        url=user.get("url") or f"https://x.com/{screen_name}",
        name=user.get("name") or screen_name,
        avatar_url=user.get("avatar_url"),
        cover_url=user.get("banner_url"),
        followers=followers if isinstance(followers, int) else None,
        followers_raw=None,
        followers_approx=False,
        is_verified=user.get("verified"),
        bio=bio,
        category=None,
        external_links=external_links,
        stats=stats,
        fetched_at="",
        raw={"user": user},
    )
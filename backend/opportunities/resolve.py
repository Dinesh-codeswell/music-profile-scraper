"""Resolve an opportunity provider's name → public social/website profiles.

Used only when a source does not expose the provider's email directly. Builds a
few provider-oriented free web searches (name + niche hint + platform), then
parses Instagram/X/Facebook/YouTube/link-in-bio/website profile URLs out of the
results. Reuses the artist module's handle regexes and the crawler's host
classification (low-level utilities), never the artist orchestration.

Every profile is a *candidate* to confirm — name searches are ambiguous, so the
waterfall treats results as best-effort and keeps full provenance.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from .. import social_resolver
from ..web_crawler import _host, _is_safe_url, _is_social, is_linkinbio
from .search import web_search

_CATEGORY_HINT = {
    "radio_play": "online radio submissions contact email",
    "playlist": "spotify playlist curator submissions contact",
    "publication": "music magazine blog submissions contact email",
    "podcast": "music podcast submissions contact email",
    "video_broadcast": "youtube channel music submissions contact",
    "contests": "music contest organizer contact email",
    "live_gig": "live gig venue booking contact email",
    "other": "music instagram page submissions contact email",
}

_YT_RE = re.compile(
    r"youtube\.com/(?:channel/([A-Za-z0-9_-]{6,})|@([A-Za-z0-9_.-]{2,})|c/([A-Za-z0-9_.-]{2,})|user/([A-Za-z0-9_.-]{2,}))"
)
_LINKINBIO_RE = re.compile(r"https?://([^/]+)/([A-Za-z0-9_.-]{1,40})")

# Reference/search/infrastructure hosts that are never a provider's own profile.
_SKIP_HOSTS = {
    "wikipedia.org", "wikidata.org", "wikiwand.com", "imdb.com", "genius.com",
    "google.com", "duckduckgo.com", "bing.com", "yahoo.com", "facebook.com",
    "instagram.com", "youtube.com", "twitter.com", "x.com", "spotify.com",
    "apple.com", "linktr.ee", "beacons.ai", "bio.link", "reddit.com",
    "songdew.com", "submitfinder.com", "delaynote.com", "droptrack.com",
    "submithub.com", "groover.co", "musosoup.com", "playlistpal.io",
    # asset / CDN / framework infrastructure — never a contact profile
    "googleapis.com", "gstatic.com", "googleusercontent.com", "cloudflare.com",
    "wp.com", "wordpress.com", "schema.org", "w3.org", "jquery.com",
    "bootstrapcdn.com", "fontawesome.com", "gravatar.com", "jsdelivr.net",
    "unpkg.com", "cloudfront.net", "akamaized.net", "wixpress.com", "sentry.io",
}


def _queries(name: str, category: str) -> list[str]:
    hint = _CATEGORY_HINT.get(category, "music submissions contact email")
    return [
        f'"{name}" {hint}',
        f'"{name}" (instagram OR twitter OR "contact email")',
        f'site:instagram.com "{name}"',
    ]


def _skipped_host(url: str) -> bool:
    h = _host(url)
    return any(h == s or h.endswith("." + s) for s in _SKIP_HOSTS)


def _profiles_from_url(url: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for platform in ("instagram", "twitter", "facebook"):
        h = social_resolver._extract_handle(url, platform)
        if h:
            canonical = {
                "instagram": f"https://www.instagram.com/{h}/",
                "twitter": f"https://x.com/{h}",
                "facebook": f"https://www.facebook.com/{h}",
            }[platform]
            out.append({"platform": platform, "handle": h, "url": canonical})
    ym = _YT_RE.search(url)
    if ym:
        channel_id, at_handle, c_name, user_name = ym.groups()
        if channel_id:
            out.append({"platform": "youtube", "handle": channel_id,
                        "url": f"https://www.youtube.com/channel/{channel_id}"})
        else:
            handle = at_handle or c_name or user_name
            out.append({"platform": "youtube", "handle": handle,
                        "url": f"https://www.youtube.com/@{handle}"})
    if is_linkinbio(url):
        out.append({"platform": "linkinbio", "handle": _host(url), "url": url})
    elif not _is_social(url) and _is_safe_url(url) and not _skipped_host(url):
        out.append({"platform": "website", "handle": _host(url), "url": url})
    return out


def resolve_provider(provider: dict[str, Any], *, max_results: int = 8,
                     max_profiles: int = 8, search_fn: Callable[..., list] | None = None,
                     delay: float = 0.5) -> list[dict[str, Any]]:
    """Search a provider name and return deduped candidate profile URLs."""
    import time

    fn = search_fn or web_search
    name = provider.get("name") or ""
    if not name:
        return []
    profiles: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for i, query in enumerate(_queries(name, provider.get("category", "other"))):
        if i and delay:
            time.sleep(delay)
        try:
            results = fn(query, max_results)
        except Exception:  # noqa: BLE001 — one query failing is isolated
            continue
        for r in results or []:
            url = r.get("href") or r.get("url") or ""
            if not url:
                continue
            for prof in _profiles_from_url(url):
                key = (prof["platform"], (prof.get("handle") or prof["url"]).lower())
                if key in seen:
                    continue
                seen.add(key)
                profiles.append(prof)
                if len(profiles) >= max_profiles:
                    return profiles
    return profiles
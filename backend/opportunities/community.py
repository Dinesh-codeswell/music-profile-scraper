"""Community adapter — find opportunity posters via free hashtag/site search.

Opportunity providers (curators, radios, blogs, feature pages) advertise on
Instagram, X, YouTube, Facebook and Reddit using phrases like "call for
submissions", "playlist curator", "send your music". This adapter runs free
DuckDuckGo ``site:``/keyword searches for those phrases, parses provider profile
URLs out of the results, and emits Opportunities the pipeline can resolve + run
the waterfall on.

Reddit threads are mined deeper: the public thread page is fetched and its
outbound provider links + inline contact emails extracted. Best-effort — Reddit
and some social pages block scrapers; a failure degrades that query only. No
logins, no API keys, no CAPTCHA.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable

from curl_cffi import requests

from ..email_extractor import extract_from_html, extract_links
from ..web_crawler import _host, _is_safe_url
from .records import make_opportunity
from .resolve import _profiles_from_url
from .search import web_search

DEFAULT_NICHES = [
    "playlist curator", "music submissions", "online radio submissions",
    "indie music blog", "call for submissions",
]
DEFAULT_PLATFORMS = ("instagram", "twitter", "youtube", "facebook", "reddit")

_SOCIAL_PLATFORMS = ("instagram", "twitter", "facebook", "youtube", "linkinbio")
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/150.0 Safari/537.36"
    ),
}
_REDDIT_SUB_RE = re.compile(r"reddit\.com/r/([A-Za-z0-9_]+)")


def _niche_category(niche: str) -> str:
    n = niche.lower()
    if "playlist" in n:
        return "playlist"
    if "radio" in n:
        return "radio_play"
    if "blog" in n or "magazine" in n or "publication" in n:
        return "publication"
    if "podcast" in n:
        return "podcast"
    if "youtube" in n or "video" in n:
        return "video_broadcast"
    return "other"


def _queries(niche: str, platform: str) -> list[str]:
    if platform == "instagram":
        return [f'site:instagram.com "{niche}"', f'site:instagram.com "{niche}" ("submissions" OR "playlist" OR "radio")']
    if platform == "twitter":
        return [f'site:x.com "{niche}"', f'site:twitter.com "{niche}" ("submissions" OR "curator")']
    if platform == "youtube":
        return [f'site:youtube.com "{niche}" ("submissions" OR "playlist")']
    if platform == "facebook":
        return [f'site:facebook.com "{niche}" ("music submissions" OR "playlist")']
    if platform == "reddit":
        return [f'site:reddit.com "{niche}" ("submissions" OR "playlist" OR "curator")']
    return [f'"{niche}"']


def _fetch_html(url: str) -> str:
    r = requests.get(url, impersonate="chrome", headers=_HEADERS, timeout=20, allow_redirects=True)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.text


def collect(*, niches: list[str] | None = None, platforms: tuple[str, ...] | None = None,
            max_per_query: int = 10, max_leads: int = 60, delay: float = 0.5,
            search_fn: Callable[..., list] | None = None,
            fetcher: Callable[[str], str] | None = None) -> dict[str, Any]:
    fn = search_fn or web_search
    fetch = fetcher or _fetch_html
    niches = niches or DEFAULT_NICHES
    platforms = tuple(platforms or DEFAULT_PLATFORMS)
    opportunities: list[dict[str, Any]] = []
    notes: list[str] = []
    seen: set[str] = set()

    def emit(name, url, category, *, email=None, title=""):
        if not url or url in seen or len(opportunities) >= max_leads:
            return
        seen.add(url)
        opportunities.append(make_opportunity(
            source="community", title=title or f"{name} (community lead)",
            provider_name=name, category=category, provider_email=email, url=url,
        ))

    for niche in niches:
        category = _niche_category(niche)
        for platform in platforms:
            for query in _queries(niche, platform):
                if len(opportunities) >= max_leads:
                    break
                try:
                    results = fn(query, max_per_query)
                except Exception as exc:  # noqa: BLE001 — one query failing is isolated
                    notes.append(f"community query failed ({platform}): {exc}")
                    continue
                for r in results or []:
                    url = r.get("href") or r.get("url") or ""
                    title = r.get("title") or ""
                    if not url:
                        continue
                    if platform == "reddit":
                        _mine_reddit(url, title, category, fetch, emit, notes)
                    else:
                        for prof in _profiles_from_url(url):
                            if prof.get("platform") not in _SOCIAL_PLATFORMS:
                                continue
                            emit(prof.get("handle") or url, prof["url"], category, title=title)
                if delay:
                    time.sleep(delay)
    return {"opportunities": opportunities, "notes": notes}


def _mine_reddit(url, title, category, fetch, emit, notes):
    """Fetch a public Reddit thread; mine outbound provider links + inline emails."""
    sub = _REDDIT_SUB_RE.search(url)
    name = f"r/{sub.group(1)}" if sub else "reddit"
    try:
        html = fetch(url)
    except Exception as exc:  # noqa: BLE001 — Reddit often blocks; degrade quietly
        notes.append(f"reddit fetch failed for {url}: {exc}")
        return
    for hit in extract_from_html(html, "website", url=url):
        emit(name, url, category, email=hit["email"], title=title)
    base_host = _host(url)
    for link in extract_links(html, url):
        if not _is_safe_url(link) or _host(link) == base_host:
            continue
        for prof in _profiles_from_url(link):
            if prof.get("platform") in _SOCIAL_PLATFORMS:
                emit(prof.get("handle") or link, prof["url"], category, title=title)
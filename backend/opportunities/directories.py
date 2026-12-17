"""Public curator-directory adapter — mine provider profile links.

Curator directories (SubmitFinder, DropTrack, MusicMinutes, Delaynote, …) list
playlist curators / blogs / radios that accept submissions. Their own contact
addresses are infrastructure (junk), so this adapter mines the *outbound provider
profile links* and emits one Opportunity per provider with no direct email — the
pipeline then resolves and runs the free waterfall to find each provider's
contact.

For precision it keeps only unambiguous provider identities — Instagram / X /
Facebook / YouTube / link-in-bio profiles. Generic website links are excluded
because directory pages are full of analytics/widget/CDN links (Google Tag
Manager, Product Hunt badges, fonts) that would otherwise pollute the leads.
Curator standalone websites are better surfaced via the community adapter.

Best-effort: directories vary in structure and some are JS-heavy; a page that
yields no parseable links simply contributes nothing. Public pages only.
"""
from __future__ import annotations

from typing import Any, Callable

from curl_cffi import requests

from ..email_extractor import extract_links
from ..web_crawler import _host, _is_safe_url
from .records import make_opportunity
from .resolve import _profiles_from_url

DEFAULT_URLS = [
    "https://www.musicminutes.co/blog/10-indie-spotify-playlists-accepting-submissions-2026",
    "https://submitfinder.com/genre/indie",
    "https://www.droptrack.com/spotify-playlist-curators/",
]

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/150.0 Safari/537.36"
    ),
}


def _fetch_html(url: str) -> str:
    r = requests.get(url, impersonate="chrome", headers=_HEADERS, timeout=20, allow_redirects=True)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.text


def collect(*, urls: list[str] | None = None, max_pages: int = 25,
            fetcher: Callable[[str], str] | None = None,
            delay: float = 0.5) -> dict[str, Any]:
    """Mine provider profile links from public directory pages.

    ``max_pages`` caps provider leads collected per directory. ``fetcher`` is
    injectable for testing (returns raw HTML). Each page failure is isolated.
    """
    import time

    fetch = fetcher or _fetch_html
    targets = urls if urls is not None else DEFAULT_URLS
    opportunities: list[dict[str, Any]] = []
    notes: list[str] = []
    seen: set[str] = set()

    for i, url in enumerate(targets):
        if i and delay:
            time.sleep(delay)
        try:
            html = fetch(url)
        except Exception as exc:  # noqa: BLE001 — one directory failing is isolated
            notes.append(f"directory fetch failed for {url}: {exc}")
            continue
        count = 0
        base_host = _host(url)
        brand = base_host.split(".")[0]  # the directory's own brand name
        for link in extract_links(html, url):
            if count >= max_pages:
                break
            if not _is_safe_url(link):
                continue
            if _host(link) == base_host:  # the directory's own pages aren't leads
                continue
            if any(x in link for x in ("/sharer", "/intent", "/share", "/dialog", "/watch?")):
                continue
            for prof in _profiles_from_url(link):
                if prof.get("platform") not in ("instagram", "twitter", "facebook", "youtube", "linkinbio"):
                    continue  # generic websites carry widget/infra noise — skip
                if (prof.get("handle") or "").lower() == brand:
                    continue  # the directory's own social profile, not a curator
                purl = prof.get("url")
                if not purl or purl in seen:
                    continue
                seen.add(purl)
                name = prof.get("handle") or purl
                opportunities.append(make_opportunity(
                    source="directories",
                    title=f"{name} (directory lead)",
                    provider_name=name,
                    category="other",
                    url=purl,
                ))
                count += 1
                if count >= max_pages:
                    break
        if count == 0:
            notes.append(f"no provider links parsed from {url} (may be JS-rendered)")

    return {"opportunities": opportunities, "notes": notes}
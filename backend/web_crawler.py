"""Bounded website / link-in-bio crawler for contact-email discovery.

Seeds come from Spotify external_links, IG bio_links, FB page_website and YT
about links. For each seed we fetch the page (curl_cffi, Chrome impersonation),
extract mailto/regex emails, and follow a small number of leads:

- artist website homepage → up to 2 same-host contact-ish pages (/contact,
  /booking, /press, /about)
- link-in-bio page (Linktree, Beacons, …) → up to 2 external personal-site links

Hard cap of ``max_pages`` fetches per artist; every failure degrades that page
only. Only public http(s) URLs are fetched — localhost/private-IP literals are
refused so a malicious bio link cannot point the crawler at internal services.
"""
from __future__ import annotations

import ipaddress
import re
import time
from html import unescape
from typing import Any
from urllib.parse import urlparse

from curl_cffi import requests

from .email_extractor import extract_from_html, extract_links

_IMPERSONATE = "chrome"
_TIMEOUT = 15
_PAGE_DELAY = 0.3   # polite spacing between page fetches within one crawl

LINKINBIO_HOSTS = {
    "linktr.ee", "beacons.ai", "bio.link", "campsite.bio", "solo.to", "tap.bio",
    "milkshake.app", "direct.me", "lnk.to", "smarturl.it", "ffm.to",
    "hyperfollow.com", "linkfire.com", "toneden.io", "snipfeed.com", "koji.to",
    "allmylinks.com", "withkoji.com", "shor.by", "bio.site", "hoo.be",
}

# Social platforms are handled by their own providers — never crawled here.
_SOCIAL_HOSTS = {
    "instagram.com", "facebook.com", "fb.com", "twitter.com", "x.com",
    "youtube.com", "youtu.be", "tiktok.com", "spotify.com", "apple.com",
    "soundcloud.com", "bandcamp.com", "threads.net", "pinterest.com",
    "linkedin.com", "snapchat.com", "twitch.tv", "discord.com", "discord.gg",
}

# Reference/encyclopedia hosts never carry contact emails — skip outright.
_SKIP_HOSTS = {"wikipedia.org", "wikidata.org", "wikiwand.com", "imdb.com", "genius.com"}

_CONTACT_HINTS = ("contact", "booking", "press", "about", "epk", "info")


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _is_social(url: str) -> bool:
    h = _host(url)
    return h in _SOCIAL_HOSTS or any(h.endswith("." + s) for s in _SOCIAL_HOSTS)


def _is_skipped(url: str) -> bool:
    h = _host(url)
    return h in _SKIP_HOSTS or any(h.endswith("." + s) for s in _SKIP_HOSTS)


def is_linkinbio(url: str) -> bool:
    h = _host(url)
    return h in LINKINBIO_HOSTS


def _meta_content(html: str, key: str) -> str:
    """Best-effort ``<meta name|property=key content=...>`` extraction (either order)."""
    k = re.escape(key)
    for pattern in (
        rf'<meta[^>]+(?:name|property)=["\']{k}["\'][^>]*content=["\']([^"\']*)["\']',
        rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:name|property)=["\']{k}["\']',
    ):
        m = re.search(pattern, html, re.I | re.S)
        if m:
            return unescape(m.group(1)).strip()
    return ""


def _page_meta(html: str, url: str) -> dict[str, Any]:
    """Title / description / social preview image for the live browser viewport."""
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    if m:
        title = unescape(re.sub(r"\s+", " ", m.group(1))).strip()[:200]
    host = _host(url)
    return {
        "title": title,
        "description": (_meta_content(html, "description") or _meta_content(html, "og:description"))[:300],
        "image": _meta_content(html, "og:image") or _meta_content(html, "twitter:image"),
        "site": _meta_content(html, "og:site_name") or host,
        "favicon": f"https://www.google.com/s2/favicons?sz=64&domain={host}" if host else "",
    }


def _is_safe_url(url: str) -> bool:
    """http(s) only; refuse localhost and private/loopback IP literals."""
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").lower()
    if not host or host in ("localhost", "0.0.0.0") or host.endswith((".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True  # domain name — fine
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)


def _contact_links(html: str, page_url: str, limit: int = 2) -> list[str]:
    """Same-host links whose path looks like a contact/booking/press page."""
    base_host = _host(page_url)
    out: list[str] = []
    for link in extract_links(html, page_url):
        if _host(link) != base_host:
            continue
        path = urlparse(link).path.lower()
        if any(h in path for h in _CONTACT_HINTS):
            if link not in out:
                out.append(link)
        if len(out) >= limit:
            break
    return out


def _external_site_links(html: str, page_url: str, limit: int = 2) -> list[str]:
    """Off-platform personal-site links from a link-in-bio page."""
    out: list[str] = []
    for link in extract_links(html, page_url):
        if _is_social(link) or is_linkinbio(link) or _is_skipped(link) or _host(link) == _host(page_url):
            continue
        if not _is_safe_url(link):
            continue
        if link not in out:
            out.append(link)
        if len(out) >= limit:
            break
    return out


def crawl_for_emails(seed_urls: list[str], max_pages: int = 8, page_delay: float = _PAGE_DELAY,
                     event: Any = None) -> dict[str, Any]:
    """Crawl seeds + a bounded set of leads; return email hits and a page log.

    Returns ``{"hits": [EmailHit…], "pages": [{"url", "status", "emails"}…],
    "social_links": [outbound social profile URLs…]}``. ``event`` (optional) is a
    live-dashboard hook called with a ``fetch`` event per page fetched.
    """
    hits: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    socials: set[str] = set()
    visited: set[str] = set()

    def _log_page(url: str, status: str, n: int, **meta: Any) -> None:
        rec = {"url": url, "status": status, "emails": n, **meta}
        pages.append(rec)
        if event:
            event({"type": "fetch", "url": url, "status": status, "emails": n, **meta})

    def _key(url: str) -> str:
        p = urlparse(url)
        return (_host(url) + p.path.rstrip("/")).lower()

    # (url, source) queue — seeds first, leads appended as pages are crawled.
    queue: list[tuple[str, str]] = []
    for url in seed_urls:
        url = url.strip()
        if not url or not _is_safe_url(url) or _is_social(url) or _is_skipped(url):
            continue
        if _key(url) in visited:
            continue
        visited.add(_key(url))
        source = "linkinbio" if is_linkinbio(url) else "website"
        queue.append((url, source))

    fetched = 0
    while queue and fetched < max_pages:
        url, source = queue.pop(0)
        if fetched and page_delay:
            time.sleep(page_delay)
        if event:
            event({"type": "navigate", "url": url, "platform": source, "status": "loading"})
        started = time.time()
        try:
            r = requests.get(url, impersonate=_IMPERSONATE, timeout=_TIMEOUT, allow_redirects=True)
        except Exception as exc:  # noqa: BLE001 — one page failing never kills the crawl
            _log_page(url, f"error: {exc}", 0, elapsed_ms=int((time.time() - started) * 1000))
            continue
        fetched += 1
        elapsed_ms = int((time.time() - started) * 1000)
        if r.status_code != 200:
            _log_page(url, f"http {r.status_code}", 0, code=r.status_code, elapsed_ms=elapsed_ms)
            continue

        final_url = str(r.url) if getattr(r, "url", None) else url
        page_hits = extract_from_html(r.text, source, url=final_url)
        hits.extend(page_hits)
        headers = getattr(r, "headers", None) or {}
        try:
            content_type = headers.get("content-type", "")
        except Exception:  # noqa: BLE001 — mocked/odd response objects
            content_type = ""
        meta = _page_meta(r.text, final_url)
        _log_page(url, "ok", len(page_hits), code=r.status_code, final_url=final_url,
                  elapsed_ms=elapsed_ms, bytes=len(r.text or ""), content_type=content_type or "",
                  **meta)

        # Collect the artist's outbound social profiles (for the export sheet).
        for link in extract_links(r.text, final_url):
            if _is_social(link) and urlparse(link).path.strip("/"):
                if not any(x in link for x in ("/sharer", "/intent", "/share", "/dialog", "/watch?")):
                    socials.add(link)

        path = urlparse(final_url).path.strip("/")
        if source == "linkinbio":
            for lead in _external_site_links(r.text, final_url):
                if _key(lead) not in visited:
                    visited.add(_key(lead))
                    queue.append((lead, "website"))
        elif not path:  # homepage → look for contact pages
            for lead in _contact_links(r.text, final_url):
                if _key(lead) not in visited:
                    visited.add(_key(lead))
                    queue.append((lead, "website_contact"))

    return {"hits": hits, "pages": pages, "social_links": sorted(socials)[:20]}
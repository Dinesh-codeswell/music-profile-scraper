"""Free email waterfall for opportunity providers (reuses the shared utilities).

Anchored on the provider's resolved profiles instead of a Spotify artist: for
each Instagram/X/Facebook/YouTube profile it scans the bio + external links, and
it crawls the provider's website / link-in-bio seeds for mailto/regex contacts.
Same free-source scope as the artist waterfall — no logins, no API keys, no
CAPTCHA; the gated IG/YT "business email" buttons are out of scope.

Returns raw email hits (with provenance); the pipeline merges/ranks them.
"""
from __future__ import annotations

from typing import Any

from .. import (
    facebook_provider,
    instagram_provider,
    twitter_provider,
    web_crawler,
    youtube_provider,
)
from ..email_extractor import EMAIL_RE, extract_from_text, make_hit

_MAX_SEEDS = 10


def _emails_in_links(links: list[str], source: str) -> list[dict[str, Any]]:
    hits = []
    for link in links or []:
        m = EMAIL_RE.search(link)
        if m:
            h = make_hit(m.group(0), source, url=link, context="link")
            if h:
                hits.append(h)
    return hits


def extract_provider_emails(provider: dict[str, Any], profiles: list[dict[str, Any]],
                            max_web_pages: int = 4, event: Any = None) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    seeds: list[str] = []

    def add_seeds(links: list[str]) -> None:
        for link in links or []:
            if link and link not in seeds:
                seeds.append(link)

    for prof in profiles or []:
        platform = prof.get("platform")
        key = prof.get("handle") or prof.get("url")
        try:
            if platform == "instagram":
                p = instagram_provider.fetch(key)
                hits += extract_from_text(p.bio, "instagram_bio", url=p.url)
                hits += _emails_in_links(p.external_links, "instagram_bio")
                add_seeds(p.external_links)
            elif platform == "twitter":
                p = twitter_provider.fetch(key)
                hits += extract_from_text(p.bio, "twitter_bio", url=p.url)
                hits += _emails_in_links(p.external_links, "twitter_bio")
                add_seeds(p.external_links)
            elif platform == "facebook":
                p = facebook_provider.fetch(key)
                pe = (p.raw or {}).get("page_email")
                if pe:
                    h = make_hit(str(pe), "facebook_page_email", url=p.url, context="page_email")
                    if h:
                        hits.append(h)
                hits += extract_from_text(p.bio, "facebook_about", url=p.url)
                add_seeds([(p.raw or {}).get("page_website")])
            elif platform == "youtube":
                p = youtube_provider.fetch(key)
                hits += extract_from_text(p.bio, "youtube_description", url=p.url)
                hits += _emails_in_links(p.external_links, "youtube_description")
                add_seeds(p.external_links)
            elif platform in ("website", "linkinbio"):
                add_seeds([prof.get("url")])
        except Exception:  # noqa: BLE001 — each profile is independent
            continue

    if seeds:
        try:
            crawl = web_crawler.crawl_for_emails(seeds[:_MAX_SEEDS], max_pages=max_web_pages, event=event)
            hits += crawl.get("hits") or []
        except Exception:  # noqa: BLE001 — crawl failure degrades this branch only
            pass
    return hits
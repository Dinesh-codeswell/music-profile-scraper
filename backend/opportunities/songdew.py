"""Songdew opportunities adapter — public JSON API (no login, no key).

Songdew's website is an Angular SPA backed by a public API at
``sdapi.songdew.com``. Two endpoints drive this adapter:

- Listing: ``/apis/opportunity-v2/?offset=&limit=&keyword=&sort_by=&category=``
  → ``{"records": [...], "upcm": N}``. Each record carries ``oppor_slug`` used to
  build the detail URL, plus ``opportunity_types_choice`` (the niche category).
- Detail: ``/apis/opportunity_detail/<slug>/`` → the full opportunity, including
  ``partner`` (provider name) and ``partners_email`` (the provider's own contact
  email, exposed publicly). This is why Songdew needs no email waterfall.

The API rejects requests without a browser User-Agent ("Forbidden: Bad
request"), so every call sends Chrome impersonation + a songdew.com Referer.
"""
from __future__ import annotations

import time
from typing import Any, Callable

from curl_cffi import requests

from .records import make_opportunity
from .util import clean_genres, strip_html

BASE = "https://sdapi.songdew.com/apis"
SITE = "https://songdew.com/opportunities"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/150.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Referer": "https://songdew.com/",
}
_TIMEOUT = 20
# The listing ``category`` param selects the Open tab (2) vs Upcoming; the real
# niche category lives in each record's ``opportunity_types_choice``.
OPEN_TAB = "2"


def _get_json(url: str) -> Any:
    r = requests.get(url, impersonate="chrome", headers=_HEADERS, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f"Songdew API HTTP {r.status_code} for {url}")
    return r.json()


def fetch_listing(*, offset: int = 0, limit: int = 50, category: str = OPEN_TAB,
                  keyword: str = "", sort_by: str = "featured") -> dict[str, Any]:
    url = (f"{BASE}/opportunity-v2/?oppor_type=&offset={offset}&limit={limit}"
           f"&keyword={keyword}&sort_by={sort_by}&category={category}")
    data = _get_json(url)
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected Songdew listing payload")
    return data


def fetch_detail(slug: str) -> dict[str, Any]:
    data = _get_json(f"{BASE}/opportunity_detail/{slug}/")
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected Songdew detail payload for {slug}")
    return data


def parse_opportunity(detail: dict[str, Any]) -> dict[str, Any]:
    """Map a Songdew detail JSON object onto a normalized Opportunity record."""
    badge = detail.get("badge") or {}
    provider_name = (
        detail.get("partner")
        or badge.get("partner_name")
        or detail.get("partners_name")
        or ""
    )
    slug = detail.get("opportunity_slug") or ""
    apply_url = detail.get("mode_of_applying_google_form") or detail.get("link_url_box") or ""
    return make_opportunity(
        source="songdew",
        source_id=str(detail.get("id")) if detail.get("id") is not None else None,
        title=detail.get("title") or "",
        provider_name=provider_name,
        provider_email=detail.get("partners_email"),
        category=detail.get("opportunity_types_choice"),
        about=strip_html(detail.get("about_partner")),
        genres=clean_genres(detail.get("genre_of_bands")),
        city=detail.get("opportunity_city") or detail.get("opportunity_venue") or "",
        deadline=detail.get("last_date_application") or "",
        url=f"{SITE}/{slug}" if slug else "",
        apply_url=apply_url,
    )


def collect(
    *,
    max_opportunities: int = 50,
    category: str = OPEN_TAB,
    keyword: str = "",
    sort_by: str = "featured",
    delay: float = 0.4,
    page_limit: int = 50,
    listing_fetcher: Callable[..., dict[str, Any]] | None = None,
    detail_fetcher: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Paginate the listing and fetch each detail; return opportunities + notes.

    ``listing_fetcher``/``detail_fetcher`` are injectable for testing; default to
    the live API functions. Each detail failure degrades that opportunity only.
    """
    list_fn = listing_fetcher or fetch_listing
    detail_fn = detail_fetcher or fetch_detail
    opportunities: list[dict[str, Any]] = []
    notes: list[str] = []
    seen_ids: set[str] = set()
    offset = 0
    max_opportunities = max(1, max_opportunities)

    while len(opportunities) < max_opportunities:
        try:
            listing = list_fn(offset=offset, limit=page_limit, category=category,
                              keyword=keyword, sort_by=sort_by)
        except Exception as exc:  # noqa: BLE001 — listing failure ends collection
            notes.append(f"Songdew listing failed at offset {offset}: {exc}")
            break
        records = listing.get("records") or []
        if not records:
            break
        for rec in records:
            if len(opportunities) >= max_opportunities:
                break
            slug = rec.get("oppor_slug")
            if not slug:
                continue
            try:
                detail = detail_fn(slug)
            except Exception as exc:  # noqa: BLE001 — one detail failing is isolated
                notes.append(f"Songdew detail failed for {slug}: {exc}")
                continue
            opp = parse_opportunity(detail)
            sid = opp.get("source_id") or slug
            if sid in seen_ids:
                continue
            seen_ids.add(sid)
            opportunities.append(opp)
            if delay:
                time.sleep(delay)
        if len(records) < page_limit:
            break
        offset += page_limit

    return {"opportunities": opportunities, "notes": notes}
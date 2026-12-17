"""Verified indie directory discovery — MusicBrainz tag search + Wikidata emerging.

Structured directories skew famous, so this module targets the outreach cohort
(mid / starting independents) deliberately:

* **MusicBrainz** ``country:IN AND tag:"<indie genre>"`` — community-edited, so it
  covers the Indian underground far better than Wikidata (live-probed: Peter Cat
  Recording Co., The Yellow Diary, Hardik Tongia, Aditya Jagdhane…). Each artist's
  official URL relations give a verified Spotify / Instagram / website anchor that
  feeds the existing email waterfall. Genre tags also drive the relevance gate.
* **Wikidata** musicians with an Instagram but **no English Wikipedia article** —
  a proxy for emerging / less-mainstream acts (giants excluded). Secondary feeder.

Every candidate is enriched and passed through ``relevance`` so giants / playback
acts above the listener ceiling are dropped. Free / keyless; MusicBrainz is rate
limited to ~1 req/s with 503 backoff.
"""
from __future__ import annotations

import time
from collections.abc import Collection
from typing import Any, Callable
from urllib.parse import urlparse

from curl_cffi import requests

from . import artist_discovery as disc
from . import relevance as rel
from . import scrape_history
from . import spotify_provider

DEFAULT_TAGS = (
    "indie pop", "indie folk", "indie rock", "desi hip hop", "independent music",
    "singer-songwriter", "lo-fi", "bedroom pop", "indie electronic", "folk fusion",
)

_UA = "SongdewImportStudio/1.0 (indie artist directory; contact: admin@songdew.com)"
_MB_MIN_INTERVAL = 1.05
_last_mb = 0.0

# URL-relation types we can turn into a contactable artist profile, best first.
_PRIORITY = (
    "spotify", "instagram", "bandcamp", "soundcloud", "youtube", "twitter",
    "facebook", "official homepage", "website", "social network",
)
_SKIP_HOSTS = ("wikidata.org", "discogs.com", "allmusic.com", "last.fm",
               "musicbrainz.org", "genius.com", "rateyourmusic.com")


def _flush_print(msg: str) -> None:
    print(msg, flush=True)


def _mb_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    """One MusicBrainz ws/2 GET, rate-limited + 503/timeout backoff."""
    global _last_mb
    wait = _MB_MIN_INTERVAL - (time.monotonic() - _last_mb)
    if wait > 0:
        time.sleep(wait)
    last_exc: Exception | None = None
    for attempt in range(4):
        _last_mb = time.monotonic()
        try:
            r = requests.get(f"https://musicbrainz.org/ws/2/{path}", params=params,
                             headers={"User-Agent": _UA}, impersonate="chrome", timeout=25)
            if r.status_code == 503:
                last_exc = RuntimeError("MusicBrainz 503 (rate limited)")
                time.sleep(2.0 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            time.sleep(1.5 * (attempt + 1))
    raise last_exc or RuntimeError("MusicBrainz request failed")


def musicbrainz_search(tag: str, country: str = "IN", limit: int = 10) -> list[dict[str, Any]]:
    payload = _mb_get("artist", {"query": f'country:{country} AND tag:"{tag}"', "fmt": "json", "limit": limit})
    out = []
    for a in payload.get("artists") or []:
        out.append({
            "mbid": a.get("id"),
            "name": a.get("name"),
            "disambiguation": a.get("disambiguation") or "",
            "tags": [t.get("name") for t in (a.get("tags") or []) if t.get("name")],
        })
    return out


def musicbrainz_urls(mbid: str) -> list[tuple[str, str]]:
    payload = _mb_get(f"artist/{mbid}", {"inc": "url-rels", "fmt": "json"})
    rels = []
    for r in payload.get("relations") or []:
        url = (r.get("url") or {}).get("resource")
        if url:
            rels.append((str(r.get("type") or ""), url))
    return rels


def _usable(url: str) -> bool:
    if not url or not url.startswith("http"):
        return False
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    return not any(host == s or host.endswith("." + s) for s in _SKIP_HOSTS)


def _pick_best_url(rels: list[tuple[str, str]]) -> str | None:
    by_type: dict[str, str] = {}
    for t, u in rels:
        by_type.setdefault(t.casefold(), u)
    for t in _PRIORITY:
        u = by_type.get(t)
        if u and _usable(u):
            return u
    for _t, u in rels:
        if _usable(u):
            return u
    return None


def _spotify_url(name: str) -> str | None:
    """Best-effort Spotify anchor by name — unlocks the full email waterfall."""
    if not name:
        return None
    try:
        r = spotify_provider.resolve(name)
        aid = r.id or (r.candidates[0].id if r.candidates else None)
        return f"https://open.spotify.com/artist/{aid}" if aid else None
    except Exception:  # noqa: BLE001
        return None


def _wikidata_query(sparql: str) -> dict[str, Any]:
    r = requests.get("https://query.wikidata.org/sparql", params={"query": sparql, "format": "json"},
                     headers={"User-Agent": _UA}, impersonate="chrome", timeout=40)
    r.raise_for_status()
    return r.json()


def wikidata_emerging(limit: int = 25, country_q: str = "Q668") -> list[dict[str, Any]]:
    """Indian musicians with Instagram but no English Wikipedia article (emerging)."""
    sparql = f"""
    SELECT ?a ?aLabel ?ig ?web ?sp WHERE {{
      ?a wdt:P106 wd:Q639669; wdt:P27 wd:{country_q}; wdt:P2002 ?ig.
      OPTIONAL {{ ?a wdt:P856 ?web. }}
      OPTIONAL {{ ?a wdt:P1902 ?sp. }}
      FILTER NOT EXISTS {{ ?article schema:about ?a; schema:isPartOf <https://en.wikipedia.org/> }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
    }} LIMIT {int(limit)}
    """
    payload = _wikidata_query(sparql)
    out = []
    for x in payload.get("results", {}).get("bindings", []):
        out.append({
            "name": x.get("aLabel", {}).get("value"),
            "instagram": x.get("ig", {}).get("value"),
            "website": x.get("web", {}).get("value"),
            "spotify": x.get("sp", {}).get("value"),
        })
    return out


def _candidate_from_url(url: str, name: str, body: str, query: str) -> dict[str, Any] | None:
    cands = disc._extract_from_url(url, name, body, query, category="websites")
    if not cands:
        return None
    c = cands[0]
    c["name"] = name
    return c


def build_candidates(
    *,
    country: str = "IN",
    tags: tuple[str, ...] = DEFAULT_TAGS,
    limit_per_tag: int = 10,
    include_wikidata: bool = False,
    wikidata_limit: int = 25,
    country_q: str = "Q668",
    platforms: Collection[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    candidates: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[tuple[str, str]] = set()

    def _add(c: dict[str, Any] | None, genres: list[str], mbid: str | None) -> None:
        if not c:
            return
        # Honour the platform selection: a Spotify-only run must not pick up
        # Instagram/Bandcamp links the directory happens to know about.
        if platforms and c["platform"] not in platforms:
            return
        c["genres"] = genres
        c["mbid"] = mbid
        key = (c["platform"], c.get("id") or c.get("handle") or c["url"])
        if key in seen:
            return
        seen.add(key)
        candidates.append(c)

    for tag in tags:
        try:
            artists = musicbrainz_search(tag, country, limit_per_tag)
        except Exception as exc:  # noqa: BLE001 — one tag failing degrades only itself
            errors.append(f"musicbrainz tag={tag}: {exc}")
            continue
        if progress:
            progress(f"   [musicbrainz] tag='{tag}' -> {len(artists)} artist(s)")
        for a in artists:
            if not a.get("mbid"):
                continue
            try:
                rels = musicbrainz_urls(a["mbid"])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"musicbrainz urls {a['mbid']}: {exc}")
                continue
            url = _spotify_url(a["name"]) or _pick_best_url(rels)
            if not url:
                continue
            _add(_candidate_from_url(url, a["name"], a.get("disambiguation") or "", f"musicbrainz:{tag}"),
                 a.get("tags") or [], a["mbid"])

    if include_wikidata:
        try:
            rows = wikidata_emerging(wikidata_limit, country_q)
        except Exception as exc:  # noqa: BLE001
            rows = []
            errors.append(f"wikidata emerging: {exc}")
        if progress:
            progress(f"   [wikidata] emerging (no enwiki) -> {len(rows)} artist(s)")
        for x in rows:
            name = x.get("name")
            if not name or name.startswith("Q"):  # unlabelled entity — skip
                continue
            if x.get("spotify"):
                url = f"https://open.spotify.com/artist/{x['spotify']}"
            elif x.get("instagram"):
                url = f"https://www.instagram.com/{x['instagram']}/"
            elif x.get("website"):
                url = x["website"]
            else:
                continue
            _add(_candidate_from_url(url, name, "", "wikidata:emerging"), [], None)

    return candidates, errors


def discover(
    *,
    country: str = "IN",
    tags: tuple[str, ...] = DEFAULT_TAGS,
    limit_per_tag: int = 10,
    include_wikidata: bool = False,
    wikidata_limit: int = 25,
    enrich: bool = True,
    max_enrich: int = 20,
    max_listeners: int | None = rel.DEFAULT_LISTENER_CEILING,
    max_web_pages: int = 4,
    delay: float = 1.0,
    platforms: Collection[str] | None = None,
    skip_scraped: bool = False,
    history_path: str | None = None,
    progress: Callable[[str], None] = _flush_print,
    event: Any = None,
) -> dict[str, Any]:
    """Directory discovery → enrichment → indie relevance gate. discover_artists-shaped."""
    scope = f" platforms={sorted(platforms)}" if platforms else ""
    progress(f">> Directory: MusicBrainz tags={list(tags)} country={country}{scope}"
             + (" + Wikidata emerging" if include_wikidata else ""))
    candidates, errors = build_candidates(
        country=country, tags=tags, limit_per_tag=limit_per_tag,
        include_wikidata=include_wikidata, wikidata_limit=wikidata_limit,
        platforms=platforms, progress=progress,
    )
    notes: list[str] = [f"Directory surfaced {len(candidates)} verified indie candidate(s)."]

    # Persistent filter: drop directory artists already scraped in a previous run,
    # exactly like the search categories, so re-runs surface fresh leads.
    hist: dict[str, Any] | None = None
    hist_path = None
    skipped = 0
    recorded = 0
    if skip_scraped:
        hist = scrape_history.load(history_path)
        hist_path = str(scrape_history.resolve_path(history_path))
        fresh = []
        for c in candidates:
            if scrape_history.is_seen(hist, c):
                skipped += 1
            else:
                fresh.append(c)
        candidates = fresh
        if skipped:
            notes.append(f"Skipped {skipped} already-scraped directory artist(s) from history ({hist_path}).")

    if enrich:
        for i, c in enumerate(candidates[:max_enrich]):
            if i and delay:
                time.sleep(delay)
            try:
                c["enrichment"] = disc._enrich_compat(c, max_web_pages, event)
                if hist is not None:
                    scrape_history.record(hist, c, c["enrichment"])
                    recorded += 1
            except Exception as exc:  # noqa: BLE001
                c["enrichment_error"] = str(exc)

    filtered_out = 0
    if max_listeners is not None:
        kept: list[dict[str, Any]] = []
        for c in candidates:
            enr = c.get("enrichment")
            if not enr:
                kept.append(c)
                continue
            cls = rel.assess(
                enr.get("name") or c.get("name"),
                monthly_listeners=enr.get("monthly_listeners"),
                world_rank=enr.get("world_rank"),
                genres=enr.get("genres"),
                ceiling=max_listeners,
            )
            enr["tier"] = cls["tier"]
            enr["relevant"] = cls["relevant"]
            enr["relevance_reason"] = cls["reason"]
            if enr.get("monthly_listeners") is None and cls.get("monthly_listeners") is not None:
                enr["monthly_listeners"] = cls["monthly_listeners"]
            if enr.get("world_rank") is None and cls.get("world_rank") is not None:
                enr["world_rank"] = cls["world_rank"]
            if cls["relevant"]:
                kept.append(c)
            else:
                filtered_out += 1
                if event:
                    event({"type": "gate", "name": enr.get("name") or c.get("name"),
                           "tier": cls["tier"], "reason": cls["reason"],
                           "monthly_listeners": cls.get("monthly_listeners")})
        candidates = kept
        if filtered_out:
            notes.append(f"Relevance gate dropped {filtered_out} mainstream/established artist(s).")

    if hist is not None:
        scrape_history.save(history_path, hist)

    counts: dict[str, int] = {}
    for c in candidates:
        counts[c["platform"]] = counts.get(c["platform"], 0) + 1

    if event:
        for c in candidates:
            if c.get("enrichment"):
                disc._emit_artist_event(event, c)

    emails = sum(len((c.get("enrichment") or {}).get("emails") or []) for c in candidates)
    progress(f"   directory done: {len(candidates)} kept, {filtered_out} filtered, {emails} emails")
    result: dict[str, Any] = {
        "source": "musicbrainz",
        "candidates": candidates,
        "counts": counts,
        "errors": errors,
        "notes": notes,
        "filtered_out": filtered_out,
    }
    if hist is not None:
        result["history"] = {
            "path": hist_path,
            "skipped": skipped,
            "recorded": recorded,
            "total": scrape_history.count(hist),
        }
    return result
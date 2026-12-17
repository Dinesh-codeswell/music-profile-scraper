#!/usr/bin/env python3
"""Indie-relevance probes: do the new signals surface MID / STARTING independent
Indian artists (the target cohort), not giants like A.R. Rahman / Lata Mangeshkar?

Tests:
  * MusicBrainz tag-based indie search (community-edited -> strong indie coverage)
  * Wikidata Indian musicians WITH Instagram but NO English Wikipedia article
    (a proxy for less-mainstream / emerging)
  * Bluesky indie-keyword actor search (indie-native social)
  * Popularity ceiling demo: Spotify monthly listeners + Deezer fans for a giant
    vs mid-tier vs emerging artists -> justifies an anti-giant filter.

Free / keyless. Evidence -> indie_probes.json.
"""
from __future__ import annotations

import json
import time
from typing import Any

from curl_cffi import requests

results: list[dict[str, Any]] = []


def _record(name, ok, payload, t0, note=""):
    results.append({"name": name, "ok": ok, "payload": payload,
                    "duration_s": round(time.time() - t0, 3), "note": note})


def probe_musicbrainz_indie():
    for tag in ("indie", "indie folk", "desi hip hop", "indie pop"):
        t0 = time.time()
        try:
            r = requests.get("https://musicbrainz.org/ws/2/artist",
                             params={"query": f'country:IN AND tag:"{tag}"', "fmt": "json", "limit": 12},
                             headers={"User-Agent": "SongdewImportStudio/1.0 (indie probe)"},
                             impersonate="chrome", timeout=25)
            d = r.json()
            artists = d.get("artists", [])
            _record(f"musicbrainz tag={tag}", r.status_code == 200,
                    {"count": d.get("count"),
                     "sample": [{"name": a.get("name"), "disambiguation": a.get("disambiguation"),
                                 "tags": [t.get("name") for t in (a.get("tags") or [])][:5]} for a in artists[:8]]},
                    t0, f"HTTP {r.status_code}")
        except Exception as exc:
            _record(f"musicbrainz tag={tag}", False, None, t0, f"error: {exc}")
        time.sleep(1.1)  # MusicBrainz rate limit ~1 req/s


def probe_wikidata_emerging():
    t0 = time.time()
    sparql = """
    SELECT ?a ?aLabel ?ig ?web WHERE {
      ?a wdt:P106 wd:Q639669; wdt:P27 wd:Q668; wdt:P2002 ?ig.
      OPTIONAL { ?a wdt:P856 ?web. }
      FILTER NOT EXISTS { ?article schema:about ?a; schema:isPartOf <https://en.wikipedia.org/> }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
    } LIMIT 25
    """
    try:
        r = requests.get("https://query.wikidata.org/sparql",
                         params={"query": sparql, "format": "json"},
                         headers={"User-Agent": "SongdewImportStudio/1.0 (indie probe)"},
                         impersonate="chrome", timeout=40)
        d = r.json()
        rows = d.get("results", {}).get("bindings", [])
        _record("wikidata emerging (no enwiki article)", r.status_code == 200,
                {"count": len(rows),
                 "sample": [{"name": x.get("aLabel", {}).get("value"),
                             "instagram": x.get("ig", {}).get("value"),
                             "website": x.get("web", {}).get("value")} for x in rows[:12]]},
                t0, f"HTTP {r.status_code}")
    except Exception as exc:
        _record("wikidata emerging (no enwiki article)", False, None, t0, f"error: {exc}")


def probe_bluesky_indie():
    for q in ("indie musician india", "independent artist", "desi indie"):
        t0 = time.time()
        try:
            r = requests.get("https://api.bsky.app/xrpc/app.bsky.actor.searchActors",
                             params={"q": q, "limit": 8}, impersonate="chrome", timeout=20)
            d = r.json()
            actors = d.get("actors", [])
            _record(f"bluesky q={q}", r.status_code == 200,
                    {"count": len(actors),
                     "sample": [{"handle": a.get("handle"), "name": a.get("displayName"),
                                 "bio": (a.get("description") or "")[:140]} for a in actors[:6]]},
                    t0, f"HTTP {r.status_code}")
        except Exception as exc:
            _record(f"bluesky q={q}", False, None, t0, f"error: {exc}")
        time.sleep(0.6)


def probe_popularity_ceiling():
    """Spotify monthly listeners + Deezer fans: giant vs mid vs emerging."""
    from . import spotify_provider
    names = ["A.R. Rahman", "Prateek Kuhad", "When Chai Met Toast", "Ritviz", "Taba Chake"]
    rows = []
    for nm in names:
        t0 = time.time()
        entry = {"name": nm}
        try:
            res = spotify_provider.resolve(nm)
            aid = res.id or (res.candidates[0].id if res.candidates else None)
            if aid:
                prof = spotify_provider.fetch_artist(aid)
                entry["spotify_monthly_listeners"] = prof.stats.get("monthly_listeners")
                entry["spotify_followers"] = prof.stats.get("followers")
                entry["spotify_world_rank"] = prof.stats.get("world_rank")
        except Exception as exc:
            entry["spotify_error"] = str(exc)[:120]
        try:
            r = requests.get("https://api.deezer.com/search/artist", params={"q": nm, "limit": 1},
                             impersonate="chrome", timeout=20)
            d = r.json()
            if d.get("data"):
                entry["deezer_nb_fan"] = d["data"][0].get("nb_fan")
        except Exception as exc:
            entry["deezer_error"] = str(exc)[:120]
        rows.append(entry)
        time.sleep(0.5)
    _record("popularity ceiling (giant vs mid vs emerging)", True, rows, time.time(),
            "Use monthly_listeners / nb_fan ceiling to drop giants.")


def run():
    probe_musicbrainz_indie()
    probe_wikidata_emerging()
    probe_bluesky_indie()
    probe_popularity_ceiling()
    print(json.dumps(results, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass
    run()
#!/usr/bin/env python
"""Live capability probes for candidate artist platforms/signals not yet wired in.

Touches the real public surface of each candidate (free, no login, no API key)
with a real artist anchor and records: accessible? what data? email/link yield?
latency? This is research evidence for the expansion plan — not production code.

Re-run anytime:  python -m backend.platform_probes
Scope guard: every probe is a free public surface (no auth/keys/CAPTCHA/paid API).
"""
from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import quote

from curl_cffi import requests

results: list[dict[str, Any]] = []
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_HEADERS = {"Accept-Language": "en-US,en;q=0.9"}


def _get(url: str, *, accept: str = "text/html", timeout: int = 25):
    h = {**_HEADERS, "Accept": accept}
    return requests.get(url, impersonate="chrome", headers=h, timeout=timeout, allow_redirects=True)


def _record(name, ok, payload, t0, note=""):
    results.append({"name": name, "ok": ok, "payload": payload,
                    "duration_s": round(time.time() - t0, 2), "note": note})


def _emails(text: str) -> list[str]:
    return sorted(set(m.group(0).lower() for m in _EMAIL_RE.finditer(text or "")))[:8]


# --- Tier A: structured verified data, free keyless APIs --------------------

def probe_musicbrainz():
    t0 = time.time()
    try:
        r = _get("https://musicbrainz.org/ws/2/artist?query=Prateek%20Kuhad&fmt=json&limit=3",
                 accept="application/json")
        if r.status_code != 200:
            _record("musicbrainz", False, None, t0, f"HTTP {r.status_code}")
            return
        artists = r.json().get("artists", [])
        top = artists[0] if artists else {}
        aid = top.get("id")
        links = []
        if aid:
            rr = _get(f"https://musicbrainz.org/ws/2/artist/{aid}?inc=urls&fmt=json",
                      accept="application/json")
            if rr.status_code == 200:
                for rel in rr.json().get("relations", []):
                    u = (rel.get("url") or {}).get("resource")
                    if u:
                        links.append({"type": rel.get("type"), "url": u})
        _record("musicbrainz", True,
                {"name": top.get("name"), "id": aid, "country": top.get("country"),
                 "disambiguation": top.get("disambiguation"), "url_relations": links},
                t0, "free keyless API; verified URL relationships (homepage/socials/streaming)")
    except Exception as exc:
        _record("musicbrainz", False, None, t0, f"error: {exc}")


def probe_wikidata():
    t0 = time.time()
    sparql = (
        "SELECT ?artist ?artistLabel ?instagram ?website WHERE {"
        "?artist wdt:P106 wd:Q639669; wdt:P2002 ?instagram."
        "OPTIONAL {?artist wdt:P856 ?website.}"
        "SERVICE wikibase:label { bd:serviceParam wikibase:language \"en\". } } LIMIT 5"
    )
    try:
        r = _get("https://query.wikidata.org/sparql?query=" + quote(sparql) + "&format=json",
                 accept="application/sparql-results+json")
        if r.status_code != 200:
            _record("wikidata", False, None, t0, f"HTTP {r.status_code}")
            return
        rows = r.json().get("results", {}).get("bindings", [])
        sample = [{"name": b.get("artistLabel", {}).get("value"),
                   "instagram": b.get("instagram", {}).get("value"),
                   "website": b.get("website", {}).get("value")} for b in rows]
        _record("wikidata", True, {"count": len(rows), "sample": sample}, t0,
                "free SPARQL; verified musicians w/ Instagram (P2002) + official site (P856)")
    except Exception as exc:
        _record("wikidata", False, None, t0, f"error: {exc}")


def probe_deezer():
    t0 = time.time()
    try:
        r = _get("https://api.deezer.com/search/artist?q=Prateek%20Kuhad&limit=3",
                 accept="application/json")
        if r.status_code != 200:
            _record("deezer", False, None, t0, f"HTTP {r.status_code}")
            return
        data = r.json().get("data", [])
        _record("deezer", True,
                {"count": len(data),
                 "sample": [{"name": a.get("name"), "nb_fan": a.get("nb_fan"), "id": a.get("id")} for a in data]},
                t0, "free keyless API; verification/disambiguation + fan counts (no email/links)")
    except Exception as exc:
        _record("deezer", False, None, t0, f"error: {exc}")


# --- Tier B: Indian streaming / scene --------------------------------------

def probe_jiosaavn():
    t0 = time.time()
    try:
        r = _get("https://www.jiosaavn.com/search/prateek%20kuhad")
        html = r.text or ""
        artist_links = sorted(set(re.findall(r'/artist/[A-Za-z0-9\-]+/[A-Za-z0-9]+', html)))[:5]
        _record("jiosaavn", r.status_code == 200,
                {"status": r.status_code, "html_chars": len(html),
                 "artist_links": artist_links, "emails": _emails(html)},
                t0, "Indian streaming; huge indie coverage; check JS-render vs static")
    except Exception as exc:
        _record("jiosaavn", False, None, t0, f"error: {exc}")


def probe_boxout():
    t0 = time.time()
    try:
        r = _get("https://boxout.fm/")
        html = r.text or ""
        shows = sorted(set(re.findall(r'/shows/[A-Za-z0-9\-]+', html)))[:6]
        _record("boxout.fm", r.status_code == 200,
                {"status": r.status_code, "html_chars": len(html), "show_links": shows,
                 "emails": _emails(html)},
                t0, "Indian indie online radio; shows/artist pages")
    except Exception as exc:
        _record("boxout.fm", False, None, t0, f"error: {exc}")


# --- Tier C: creator / producer marketplaces (email-rich) ------------------

def probe_beatstars():
    t0 = time.time()
    try:
        r = _get("https://www.beatstars.com/")
        html = r.text or ""
        _record("beatstars", r.status_code == 200,
                {"status": r.status_code, "html_chars": len(html), "emails": _emails(html)},
                t0, "producer marketplace; public profiles carry contact/socials (probe root)")
    except Exception as exc:
        _record("beatstars", False, None, t0, f"error: {exc}")


def probe_kofi():
    t0 = time.time()
    try:
        r = _get("https://ko-fi.com/")
        html = r.text or ""
        _record("ko-fi", r.status_code == 200,
                {"status": r.status_code, "html_chars": len(html), "emails": _emails(html)},
                t0, "creator pages; public about + links + sometimes email (probe root)")
    except Exception as exc:
        _record("ko-fi", False, None, t0, f"error: {exc}")


# --- Tier D: free public social alternatives -------------------------------

def probe_bluesky():
    t0 = time.time()
    try:
        r = _get("https://api.bsky.app/xrpc/app.bsky.actor.searchActors?q=prateek%20kuhad&limit=3",
                 accept="application/json")
        if r.status_code != 200:
            _record("bluesky", False, {"status": r.status_code}, t0,
                    f"searchActors HTTP {r.status_code} (may need auth); getProfile is public")
            return
        actors = r.json().get("actors", [])
        _record("bluesky", True,
                {"count": len(actors),
                 "sample": [{"handle": a.get("handle"), "displayName": a.get("displayName"),
                             "description": (a.get("description") or "")[:120]} for a in actors]},
                t0, "free public AppView API; bios carry links/email; growing indie presence")
    except Exception as exc:
        _record("bluesky", False, None, t0, f"error: {exc}")


def probe_telegram():
    t0 = time.time()
    try:
        r = _get("https://t.me/s/durov")
        html = r.text or ""
        msgs = len(re.findall(r'tgme_widget_message_text', html))
        _record("telegram_preview", r.status_code == 200,
                {"status": r.status_code, "html_chars": len(html), "message_blocks": msgs,
                 "emails": _emails(html)},
                t0, "t.me/s/<channel> public preview (no login); music promo channels post contacts")
    except Exception as exc:
        _record("telegram_preview", False, None, t0, f"error: {exc}")


# --- Tier E: verification / reference signals ------------------------------

def probe_genius():
    t0 = time.time()
    try:
        r = _get("https://genius.com/search?q=prateek%20kuhad")
        html = r.text or ""
        links = sorted(set(re.findall(r'genius\.com/artists/[A-Za-z0-9\-]+', html)))[:5]
        _record("genius", r.status_code == 200,
                {"status": r.status_code, "html_chars": len(html), "artist_links": links},
                t0, "verified artist pages + bios + links (reference signal)")
    except Exception as exc:
        _record("genius", False, None, t0, f"error: {exc}")


def probe_discogs():
    t0 = time.time()
    try:
        r = _get("https://www.discogs.com/search/?q=prateek+kuhad&type=artist")
        html = r.text or ""
        links = sorted(set(re.findall(r'/artist/[0-9]+[A-Za-z0-9\-]*', html)))[:5]
        _record("discogs", r.status_code == 200,
                {"status": r.status_code, "html_chars": len(html), "artist_links": links},
                t0, "artist pages + links + sometimes contact (may block bots)")
    except Exception as exc:
        _record("discogs", False, None, t0, f"error: {exc}")


def probe_shazam():
    t0 = time.time()
    try:
        r = _get("https://www.shazam.com/search/prateek%20kuhad")
        html = r.text or ""
        links = sorted(set(re.findall(r'/artist/[A-Za-z0-9\-]+/[0-9]+', html)))[:5]
        _record("shazam", r.status_code == 200,
                {"status": r.status_code, "html_chars": len(html), "artist_links": links},
                t0, "verified artist pages; links to streaming/socials")
    except Exception as exc:
        _record("shazam", False, None, t0, f"error: {exc}")


PROBES = [
    probe_musicbrainz, probe_wikidata, probe_deezer,
    probe_jiosaavn, probe_boxout,
    probe_beatstars, probe_kofi,
    probe_bluesky, probe_telegram,
    probe_genius, probe_discogs, probe_shazam,
]


def run():
    for p in PROBES:
        try:
            p()
        except Exception as exc:  # noqa: BLE001
            _record(p.__name__, False, None, time.time(), f"probe crashed: {exc}")
    print(json.dumps(results, indent=2, ensure_ascii=False))
    ok = sum(1 for r in results if r["ok"])
    print(f"\n== {ok}/{len(results)} probes accessible (free public surfaces).")


if __name__ == "__main__":
    import sys
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except Exception:
                pass
    run()
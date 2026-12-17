#!/usr/bin/env python3
"""Live email-yield probe for Phase B/C niche surfaces (BeatStars, Ko-fi,
Telegram indie-promo, Discogs). Finds real profile URLs via ddgs, crawls each
for contact emails, and reports yield so we only wire in productive sources.
"""
from __future__ import annotations

import json
import sys
import time

from . import artist_discovery as disc
from . import web_crawler
from .email_extractor import extract_from_text

QUERIES = {
    "beatstars": 'site:beatstars.com producer "indie" India',
    "kofi": 'site:ko-fi.com musician independent India',
    "telegram": 'site:t.me "indie music" India submission',
    "discogs": 'site:discogs.com artist "India" indie',
}


def run():
    from ddgs import DDGS
    ddgs = DDGS()
    out = []
    for name, q in QUERIES.items():
        entry = {"platform": name, "query": q, "profiles": []}
        try:
            results = disc._search(ddgs, q, 6)
        except Exception as exc:
            entry["search_error"] = str(exc)[:160]
            results = []
        urls = []
        for r in results:
            h = r.get("href") or ""
            if h and h not in urls:
                urls.append(h)
        for u in urls[:3]:
            t0 = time.time()
            try:
                crawl = web_crawler.crawl_for_emails([u], max_pages=2)
                hits = crawl.get("hits") or []
                entry["profiles"].append({
                    "url": u, "emails": [h["email"] for h in hits],
                    "socials": (crawl.get("social_links") or [])[:6],
                    "pages": len(crawl.get("pages") or []),
                    "duration_s": round(time.time() - t0, 2),
                })
            except Exception as exc:
                entry["profiles"].append({"url": u, "error": str(exc)[:160]})
            time.sleep(0.5)
        out.append(entry)
        time.sleep(1.5)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass
    run()
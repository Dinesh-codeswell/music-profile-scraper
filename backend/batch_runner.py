"""Sequential keyword batch runner — search → scrape → filter → Excel, repeat.

Walks the curated query categories one by one (high-value platforms first),
runs discovery + enrichment for each, filters out artists already scraped in
previous runs (shared persistent history), and accumulates every lead into a
single Excel workbook that is rewritten after each category so partial progress
is always saved.

Weighting: Spotify, Instagram and Twitter carry the highest weight — they get
processed first and a larger share of the query/enrichment budget (higher chance
of yielding contacts). A global ``max_total`` cap bounds how many artists are
scraped per batch; once exhausted, remaining categories are still searched and
added to the sheet (unenriched) so all keywords complete.

No network in this module itself — it orchestrates ``artist_discovery`` and
``export_excel``. Run via ``python run_batch.py`` (or ``backend.batch_runner.main``).
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any, Callable

from . import scrape_history
from . import relevance
from . import artist_directory
from .artist_discovery import _CURATED_CATEGORIES, allowed_platforms, discover_artists
from .export_excel import export_xlsx


def _flush_print(msg: str) -> None:
    """Default progress sink — flush each line so redirected logs update live."""
    print(msg, flush=True)

# Higher weight = processed earlier + larger query/enrich budget.
PLATFORM_WEIGHTS: dict[str, int] = {
    "spotify": 4, "instagram": 3, "twitter": 3,
    "youtube": 2, "linkinbio": 2, "bandcamp": 2, "facebook": 2,
    "soundcloud": 1, "audiomack": 1, "reverbnation": 1,
    "epk": 1, "websites": 1, "genre_regional": 1,
}

_MAX_CAP = 50  # per-query / per-category enrichment ceiling (matches API clamp)


def _ordered_categories(categories: tuple[str, ...] | list[str] | None,
                        weights: dict[str, int]) -> list[str]:
    cats = list(categories) if categories else list(_CURATED_CATEGORIES)
    # Stable: weight desc, then canonical library order as tiebreak.
    rank = {c: i for i, c in enumerate(_CURATED_CATEGORIES)}
    return sorted(cats, key=lambda c: (-weights.get(c, 1), rank.get(c, 99)))


def _candidate_key(c: dict[str, Any]) -> tuple[str, str]:
    return (c.get("platform", "?"), c.get("id") or c.get("handle") or c.get("url") or "")


def run_batch(
    *,
    location: str = "India",
    cities: list[str] | None = None,
    genres: list[str] | None = None,
    negatives: list[str] | None = None,
    year: int | None = None,
    categories: tuple[str, ...] | list[str] | None = None,
    weights: dict[str, int] | None = None,
    base_per_query: int = 15,
    base_enrich: int = 10,
    max_total: int = 50,
    max_artists: int | None = None,
    target_new: int = 0,
    max_rounds: int = 20,
    stall_limit: int = 3,
    max_web_pages: int = 8,
    max_listeners: int | None = relevance.DEFAULT_LISTENER_CEILING,
    region: str = "in-en",
    history_path: str | None = None,
    excel_path: str = "batch_export.xlsx",
    reset_history: bool = False,
    include_directory: bool = False,
    directory_country: str = "IN",
    directory_tags: tuple[str, ...] | list[str] | None = None,
    directory_limit: int = 10,
    directory_max_enrich: int = 15,
    include_wikidata: bool = False,
    progress: Callable[[str], None] = _flush_print,
    event: Callable[[dict[str, Any]], None] | None = None,
    stop_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run every keyword category sequentially, accumulating into one Excel.

    ``event`` (optional) receives structured live-dashboard events (category /
    artist / gate / fetch / query); ``stop_check`` (optional) is polled before
    each category and each scrape step so the live UI can stop a run cleanly.
    Neither changes the default headless behaviour.

    Returns a summary: per-category stats, cumulative artist/email totals, the
    Excel path, history stats and any isolated errors.
    """
    weights = weights or PLATFORM_WEIGHTS
    ordered = _ordered_categories(categories, weights)

    def _stop() -> bool:
        try:
            return bool(stop_check and stop_check())
        except Exception:  # noqa: BLE001 — a UI hook must never break the batch
            return False

    def _emit(payload: dict[str, Any]) -> None:
        if event:
            try:
                event(payload)
            except Exception:  # noqa: BLE001 — a UI hook must never break the batch
                pass

    if reset_history:
        scrape_history.reset(history_path)
        progress(f"[reset] Scrape history cleared ({scrape_history.resolve_path(history_path)})")

    all_candidates: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    remaining = max(0, max_total)
    summary: list[dict[str, Any]] = []
    errors: list[str] = []
    hist_total = 0
    # target_new > 0 turns the single pass into a repeat-round loop: each round
    # re-searches the selected categories with a diversified query variant and
    # accumulates NEW sheet rows until the target is hit, the query surface is
    # exhausted (stall_limit zero-new rounds), max_rounds, or a stop request.
    rounds_budget = max(1, max_rounds) if target_new > 0 else 1
    steps = len(ordered) * rounds_budget + (1 if include_directory else 0)
    step = 0

    def _tick(category: str, status: str, **extra: Any) -> int:
        if steps <= 0:
            return 0
        frac = step / steps
        if status == "done":
            frac = (step + 1) / steps
        return min(95, max(1, int(frac * 95)))

    progress(f">> Batch: {len(ordered)} categories, order={ordered}, scrape budget={max_total}"
             + (f", target_new={target_new}, max_rounds={rounds_budget}" if target_new > 0 else ""))
    _emit({"type": "category", "category": "batch", "status": "start", "percent": 2,
           "total": len(ordered), "message": "batch started",
           "target_new": target_new, "max_rounds": rounds_budget})

    # Verified indie directory (MusicBrainz tag search + optional Wikidata emerging)
    # runs first — high-confidence independent artists, gated to mid/starting tier.
    if include_directory and not _stop():
        _emit({"type": "category", "category": "musicbrainz", "status": "start",
               "percent": _tick("musicbrainz", "start"), "index": step, "total": steps})
        dir_enrich = min(_MAX_CAP, remaining, directory_max_enrich)
        # Tags: explicit advanced input wins, else the user's genres, else the
        # built-in indie list — so the directory never silently searches
        # keywords the user did not type.
        dir_tags = tuple(directory_tags) if directory_tags else (
            tuple(genres) if genres else artist_directory.DEFAULT_TAGS
        )
        allowed = allowed_platforms(categories)
        progress(f"\n-- [musicbrainz directory] enrich_budget={dir_enrich} "
                 f"(remaining={remaining})"
                 + (f" platforms={sorted(allowed)}" if allowed else ""))
        try:
            dres = artist_directory.discover(
                country=directory_country,
                tags=dir_tags,
                limit_per_tag=directory_limit, include_wikidata=include_wikidata,
                enrich=dir_enrich > 0, max_enrich=dir_enrich, max_listeners=max_listeners,
                max_web_pages=max_web_pages, platforms=allowed,
                skip_scraped=True, history_path=history_path,
                progress=progress, event=event,
            )
        except Exception as exc:  # noqa: BLE001 — directory failure never kills the batch
            errors.append(f"musicbrainz: {exc}")
            progress(f"   [x] musicbrainz failed: {exc}")
            dres = {"candidates": [], "errors": [str(exc)], "filtered_out": 0}
        added = 0
        for c in dres.get("candidates") or []:
            if max_artists is not None and len(all_candidates) >= max_artists:
                break
            k = _candidate_key(c)
            if k in seen_keys:
                continue
            seen_keys.add(k)
            all_candidates.append(c)
            added += 1
        enriched = sum(1 for c in dres.get("candidates") or [] if c.get("enrichment"))
        dir_emails = sum(len((c.get("enrichment") or {}).get("emails") or [])
                         for c in dres.get("candidates") or [])
        remaining = max(0, remaining - enriched)
        dh = dres.get("history") or {}
        hist_total = dh.get("total", hist_total)
        dir_skipped = dh.get("skipped", 0)
        export_xlsx({"candidates": all_candidates}, excel_path)
        progress(f"   found={len(dres.get('candidates') or [])} new={added} enriched={enriched} "
                 f"emails={dir_emails} filtered={dres.get('filtered_out', 0)} skipped={dir_skipped} "
                 f"| sheet total={len(all_candidates)}")
        summary.append({
            "category": "musicbrainz", "found": len(dres.get("candidates") or []),
            "new": added, "enriched": enriched, "emails": dir_emails,
            "filtered": dres.get("filtered_out", 0), "skipped": dir_skipped,
            "errors": dres.get("errors") or [],
        })
        _emit({"type": "category", "category": "musicbrainz", "status": "done",
               "percent": _tick("musicbrainz", "done"), "index": step, "total": steps,
               "found": len(dres.get("candidates") or []), "new": added,
               "enriched": enriched, "emails": dir_emails,
               "filtered": dres.get("filtered_out", 0), "skipped": dir_skipped,
               "sheet_total": len(all_candidates)})
        step += 1

    stall = 0
    target_met = False
    rounds_run = 0
    for round_idx in range(rounds_budget):
        if _stop():
            progress(f"\n[stop] Stop requested — finishing with {len(all_candidates)} artist(s).")
            break
        if max_artists is not None and len(all_candidates) >= max_artists:
            progress(f"\n[cap] Reached max_artists={max_artists} — stopping batch.")
            break
        if target_new > 0 and len(all_candidates) >= target_new:
            target_met = True
            break
        before = len(all_candidates)
        rounds_run = round_idx + 1
        if target_new > 0:
            progress(f"\n>> Round {round_idx + 1}/{rounds_budget}: new={len(all_candidates)}/{target_new}")
            _emit({"type": "round", "round": round_idx + 1, "total_rounds": rounds_budget,
                   "new": len(all_candidates), "target": target_new,
                   "percent": _tick("round", "start")})

        for cat in ordered:
            if _stop():
                progress(f"\n[stop] Stop requested before [{cat}] — finishing with {len(all_candidates)} artist(s).")
                break
            if max_artists is not None and len(all_candidates) >= max_artists:
                progress(f"\n[cap] Reached max_artists={max_artists} — stopping batch.")
                break
            w = weights.get(cat, 1)
            per_query = min(_MAX_CAP, max(1, base_per_query * w))
            enrich_budget = min(base_enrich * w, remaining) if remaining > 0 else 0
            progress(f"\n-- [{cat}] weight={w} per_query={per_query} enrich_budget={enrich_budget} (remaining={remaining})")
            _emit({"type": "category", "category": cat, "status": "start", "weight": w,
                   "percent": _tick(cat, "start"), "index": step, "total": steps})
            try:
                res = discover_artists(
                    "", location=location, cities=cities, genres=genres, negatives=negatives,
                    categories=(cat,), year=year, region=region,
                    max_per_query=per_query, max_web_pages=max_web_pages,
                    enrich=enrich_budget > 0, max_enrich=enrich_budget,
                    skip_scraped=True, history_path=history_path,
                    max_listeners=max_listeners, event=event, variant=round_idx,
                )
            except Exception as exc:  # noqa: BLE001 — one category failing never kills the batch
                errors.append(f"{cat}: {exc}")
                progress(f"   [x] {cat} failed: {exc}")
                summary.append({"category": cat, "error": str(exc)})
                _emit({"type": "category", "category": cat, "status": "error", "error": str(exc),
                       "percent": _tick(cat, "done"), "index": step, "total": steps})
                step += 1
                continue

            added = 0
            for c in res.get("candidates") or []:
                if max_artists is not None and len(all_candidates) >= max_artists:
                    break
                k = _candidate_key(c)
                if k in seen_keys:
                    continue
                seen_keys.add(k)
                all_candidates.append(c)
                added += 1

            enriched = sum(1 for c in res.get("candidates") or [] if c.get("enrichment"))
            cat_emails = sum(len((c.get("enrichment") or {}).get("emails") or [])
                             for c in res.get("candidates") or [])
            filtered = res.get("filtered_out", 0)
            remaining = max(0, remaining - enriched)
            h = res.get("history") or {}
            hist_total = h.get("total", hist_total)

            # Rewrite the cumulative workbook so partial progress is always on disk.
            export_xlsx({"candidates": all_candidates}, excel_path)

            progress(f"   found={len(res.get('candidates') or [])} new={added} enriched={enriched} "
                     f"emails={cat_emails} filtered={filtered} skipped={h.get('skipped', 0)} | sheet total={len(all_candidates)}")
            summary.append({
                "category": cat, "weight": w, "found": len(res.get("candidates") or []),
                "new": added, "enriched": enriched, "emails": cat_emails,
                "filtered": filtered, "skipped": h.get("skipped", 0), "errors": res.get("errors") or [],
            })
            _emit({"type": "category", "category": cat, "status": "done", "weight": w,
                   "percent": _tick(cat, "done"), "index": step, "total": steps,
                   "found": len(res.get("candidates") or []), "new": added,
                   "enriched": enriched, "emails": cat_emails, "filtered": filtered,
                   "skipped": h.get("skipped", 0), "sheet_total": len(all_candidates)})
            step += 1

        added_this_round = len(all_candidates) - before
        if target_new > 0 and len(all_candidates) >= target_new:
            target_met = True
            progress(f"\n[target] Reached {len(all_candidates)} new artists (target {target_new}).")
            break
        if added_this_round == 0:
            stall += 1
            if target_new > 0 and stall >= stall_limit:
                progress(f"\n[exhausted] {stall} round(s) with no new artists — query surface "
                         f"exhausted at {len(all_candidates)}/{target_new}. Broaden categories/cities or reset history.")
                break
        else:
            stall = 0

    total_emails = sum(len((c.get("enrichment") or {}).get("emails") or []) for c in all_candidates)
    progress(f"\n== Done: {len(all_candidates)} artists, {total_emails} emails -> {excel_path} "
             f"(history total={hist_total}, errors={len(errors)})")
    return {
        "excel": excel_path,
        "total_artists": len(all_candidates),
        "total_emails": total_emails,
        "candidates": all_candidates,
        "categories": summary,
        "history": {"path": str(scrape_history.resolve_path(history_path)), "total": hist_total},
        "errors": errors,
        "stopped": _stop(),
        "rounds": rounds_run,
        "target_new": target_new,
        "target_met": target_met,
    }


def _preflight() -> str | None:
    """Fail fast when the search dependency is absent from THIS interpreter.

    Running ``py run_batch.py`` can pick a global Python that lacks ``ddgs``;
    every keyword category would then fail individually and the batch would
    write a misleading partial sheet. Detect it up front and tell the user the
    exact interpreter/command to use instead.
    """
    if importlib.util.find_spec("ddgs") is not None:
        return None
    root = Path(__file__).resolve().parent.parent
    venv_py = root / ".venv" / "Scripts" / "python.exe"
    cur = Path(sys.executable).resolve()
    lines = [
        "ERROR: the 'ddgs' search package is missing from this Python interpreter:",
        f"  {cur}",
        "Every keyword category needs ddgs, so the batch cannot search.",
    ]
    if venv_py.exists() and cur != venv_py.resolve():
        lines += [
            "",
            "Use the project virtualenv (it has ddgs installed):",
            f'  "{venv_py}" run_batch.py  ...your args...',
            r"Or activate it first (PowerShell):  .venv\Scripts\Activate.ps1",
        ]
    else:
        lines += [
            "",
            "Install the project requirements into this interpreter:",
            f'  "{cur}" -m pip install -r requirements.txt',
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Sequential artist-discovery batch: search → scrape → filter → Excel.")
    p.add_argument("--location", default="India", help="Country/region for curated queries")
    p.add_argument("--cities", nargs="*", default=None, help="Cities for precise matching (e.g. Mumbai Bangalore)")
    p.add_argument("--genre", nargs="*", default=None, help="Genre niches (e.g. 'indie folk' 'bedroom pop')")
    p.add_argument("--negative", nargs="*", default=None, help="Excluded terms")
    p.add_argument("--category", nargs="*", default=None, help="Restrict to these categories (default: all, weight-ordered)")
    p.add_argument("--year", type=int, default=None, help="Year for curated-list freshness")
    p.add_argument("--base-per-query", type=int, default=15, help="Base results per query (× platform weight, cap 50)")
    p.add_argument("--base-enrich", type=int, default=10, help="Base artists to scrape per category (× weight, cap 50)")
    p.add_argument("--max-total", type=int, default=50, help="Global cap on artists scraped this batch")
    p.add_argument("--max-artists", type=int, default=None, help="Hard cap on total artist rows in the sheet (enriched + unenriched)")
    p.add_argument("--target-new", type=int, default=0, help="Keep running rounds until this many NEW artists are in the sheet (0 = single pass)")
    p.add_argument("--max-rounds", type=int, default=20, help="Max repeat rounds when --target-new is set")
    p.add_argument("--stall-limit", type=int, default=3, help="Stop after this many consecutive rounds with no new artists")
    p.add_argument("--max-web-pages", type=int, default=8, help="Max crawl pages per artist")
    p.add_argument("--max-listeners", type=int, default=relevance.DEFAULT_LISTENER_CEILING,
                   help="Indie relevance ceiling: drop artists above this many Spotify monthly listeners")
    p.add_argument("--no-relevance-gate", action="store_true", help="Disable the indie relevance gate (keep giants too)")
    p.add_argument("--no-directory", action="store_true", help="Skip the MusicBrainz verified indie directory step")
    p.add_argument("--directory-tags", nargs="*", default=None, help="MusicBrainz indie genre tags (default: built-in indie set)")
    p.add_argument("--directory-limit", type=int, default=10, help="MusicBrainz artists fetched per tag")
    p.add_argument("--directory-max-enrich", type=int, default=15, help="Max directory artists to enrich/gate")
    p.add_argument("--wikidata", action="store_true", help="Also feed Wikidata emerging (no-enwiki) musicians")
    p.add_argument("--region", default="in-en", help="Search region code (in-en = India)")
    p.add_argument("--history", default=None, metavar="PATH", help="Scrape-history JSON path")
    p.add_argument("--excel", default="batch_export.xlsx", metavar="PATH", help="Cumulative output workbook")
    p.add_argument("--reset-history", action="store_true", help="Clear scrape history before running")
    args = p.parse_args(argv)

    # Live, unicode-safe console output even when redirected to a file/pipe.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except (ValueError, OSError):
                pass

    preflight_error = _preflight()
    if preflight_error:
        print(preflight_error, file=sys.stderr, flush=True)
        return 2

    run_batch(
        location=args.location, cities=args.cities, genres=args.genre, negatives=args.negative,
        year=args.year, categories=tuple(args.category) if args.category else None,
        base_per_query=args.base_per_query, base_enrich=args.base_enrich, max_total=args.max_total,
        max_artists=args.max_artists,
        target_new=args.target_new, max_rounds=args.max_rounds, stall_limit=args.stall_limit,
        max_web_pages=args.max_web_pages, region=args.region, history_path=args.history,
        excel_path=args.excel, reset_history=args.reset_history,
        max_listeners=None if args.no_relevance_gate else args.max_listeners,
        include_directory=not args.no_directory, directory_tags=args.directory_tags,
        directory_limit=args.directory_limit, directory_max_enrich=args.directory_max_enrich,
        include_wikidata=args.wikidata,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
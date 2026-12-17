"""Sequential opportunity batch runner — every niche category, one by one.

Runs the opportunity pipeline per Songdew niche category (playlist, radio_play,
publication, …) and optionally the directory/community adapters, accumulating
providers + emails into a single Excel workbook and a persistent provider
history. Re-running skips providers already scraped, so each run surfaces fresh
contacts. Mirrors the artist batch runner's error isolation + live progress.

Scheduling: Songdew publishes new opportunities every Wednesday, so this runner
is designed to be scheduled weekly (e.g. a cron job invoking
``run_opportunity_batch.py --excel opportunities.xlsx``). Nothing here schedules
itself — wiring a cron is an explicit, separate step.
"""
from __future__ import annotations

import argparse
import sys
from typing import Any, Callable

from . import history as opp_history
from .export import export_opportunities_xlsx
from .pipeline import find_opportunity_contacts
from .records import provider_key

DEFAULT_CATEGORIES = (
    "playlist", "radio_play", "publication", "podcast", "video_broadcast",
    "other", "bts", "contests", "live_gig", "content_creation",
    "professional_services", "production",
)


def _flush_print(msg: str) -> None:
    print(msg, flush=True)


def _merge_provider(master: dict[str, Any], prov: dict[str, Any]) -> None:
    key = prov.get("key") or provider_key(prov.get("name", ""))
    existing = master.get(key)
    if existing is None:
        master[key] = {**prov, "opportunities": list(prov.get("opportunities") or []),
                       "emails": list(prov.get("emails") or []),
                       "sources": list(prov.get("sources") or []),
                       "profiles": list(prov.get("profiles") or [])}
        return
    for ref in prov.get("opportunities") or []:
        if ref not in existing["opportunities"]:
            existing["opportunities"].append(ref)
    for s in prov.get("sources") or []:
        if s not in existing["sources"]:
            existing["sources"].append(s)
    for pr in prov.get("profiles") or []:
        if pr not in existing["profiles"]:
            existing["profiles"].append(pr)
    by_email = {e["email"]: e for e in existing["emails"]}
    for e in prov.get("emails") or []:
        cur = by_email.get(e["email"])
        if cur is None:
            by_email[e["email"]] = e
        else:
            cur["score"] = max(cur["score"], e["score"])
            for s in e.get("sources") or []:
                if s not in cur["sources"]:
                    cur["sources"].append(s)
    existing["emails"] = sorted(by_email.values(), key=lambda x: (-x["score"], x["email"]))


def _unique_emails(providers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for prov in providers:
        for e in prov.get("emails") or []:
            entry = index.setdefault(e["email"], {**e, "providers": []})
            if prov["name"] not in entry["providers"]:
                entry["providers"].append(prov["name"])
            entry["score"] = max(entry["score"], e["score"])
    ranked = sorted(index.values(), key=lambda x: (-x["score"], x["email"]))
    for i, e in enumerate(ranked):
        e["rank"] = i + 1
    return ranked


def run_batch(
    *,
    sources: tuple[str, ...] = ("songdew",),
    categories: tuple[str, ...] | None = None,
    max_opportunities: int = 50,
    max_resolve: int = 10,
    max_web_pages: int = 4,
    verify_mx: bool = False,
    keyword: str = "",
    songdew_category: str = "2",
    directory_urls: list[str] | None = None,
    community_niches: list[str] | None = None,
    community_platforms: tuple[str, ...] | None = None,
    max_per_query: int = 10,
    excel_path: str = "opportunity_batch.xlsx",
    history_path: str | None = None,
    skip_scraped: bool = True,
    reset_history: bool = False,
    delay: float = 0.4,
    progress: Callable[[str], None] = _flush_print,
    event: Callable[[dict[str, Any]], None] | None = None,
    stop_check: Callable[[], bool] | None = None,
    pipeline_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    pipe = pipeline_fn or find_opportunity_contacts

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
        p = opp_history.reset(history_path)
        progress(f"[reset] Opportunity history cleared: {p}")

    cats = categories or DEFAULT_CATEGORIES
    master_providers: dict[str, Any] = {}
    all_opportunities: list[dict[str, Any]] = []
    seen_opp: set[str] = set()
    errors: list[str] = []
    last_history = None

    # Build the step plan: Songdew iterates niche categories; other sources run once.
    steps: list[dict[str, Any]] = []
    if "songdew" in sources:
        for cat in cats:
            steps.append({"sources": ("songdew",), "category": cat, "label": f"songdew:{cat}"})
    for src in sources:
        if src != "songdew":
            steps.append({"sources": (src,), "category": None, "label": src})

    progress(f">> Opportunity batch: {len(steps)} steps, sources={', '.join(sources)}")
    total_steps = len(steps)
    _emit({"type": "category", "category": "batch", "status": "start", "percent": 2,
           "total": total_steps, "message": "opportunity batch started"})
    master: dict[str, Any] = {"opportunities": [], "providers": [], "emails": []}
    for index, step in enumerate(steps):
        label = step["label"]
        if _stop():
            progress(f"[stop] Stop requested before [{label}] — finishing with {len(master_providers)} provider(s).")
            break

        def _percent(done: bool) -> int:
            frac = (index + (1 if done else 0)) / total_steps if total_steps else 1
            return min(95, max(1, int(frac * 95)))

        _emit({"type": "category", "category": label, "status": "start",
               "percent": _percent(False), "index": index, "total": total_steps})
        try:
            res = pipe(
                sources=step["sources"], category=step["category"],
                max_opportunities=max_opportunities, resolve=True, max_resolve=max_resolve,
                max_web_pages=max_web_pages, verify_mx=verify_mx, skip_scraped=skip_scraped,
                history_path=history_path, delay=delay, event=event, stop_check=stop_check,
                keyword=keyword, songdew_category=songdew_category,
                directory_urls=directory_urls, community_niches=community_niches,
                community_platforms=community_platforms, max_per_query=max_per_query,
            )
        except Exception as exc:  # noqa: BLE001 — one step failing never kills the batch
            errors.append(f"{label}: {exc}")
            progress(f"[x] {label} failed: {exc}")
            _emit({"type": "category", "category": label, "status": "error", "error": str(exc),
                   "percent": _percent(True), "index": index, "total": total_steps})
            continue
        for opp in res.get("opportunities") or []:
            oid = f"{opp.get('source')}:{opp.get('source_id') or opp.get('url')}"
            if oid not in seen_opp:
                seen_opp.add(oid)
                all_opportunities.append(opp)
        for prov in res.get("providers") or []:
            _merge_provider(master_providers, prov)
        if res.get("history"):
            last_history = res["history"]
        provider_list = sorted(master_providers.values(), key=lambda p: (-len(p["emails"]), p["name"].casefold()))
        master = {"opportunities": all_opportunities, "providers": provider_list,
                  "emails": _unique_emails(provider_list)}
        summary = export_opportunities_xlsx(master, excel_path)
        new_emails = len(res.get("emails") or [])
        progress(f"-- [{label}] providers+={len(res.get('providers') or [])} emails+={new_emails} "
                 f"| total providers={len(provider_list)} emails={len(master['emails'])}")
        _emit({"type": "category", "category": label, "status": "done",
               "percent": _percent(True), "index": index, "total": total_steps,
               "providers": len(provider_list), "emails": len(master["emails"]),
               "opportunities": len(all_opportunities)})

    provider_list = sorted(master_providers.values(), key=lambda p: (-len(p["emails"]), p["name"].casefold()))
    emails = _unique_emails(provider_list)
    master = {"opportunities": all_opportunities, "providers": provider_list, "emails": emails}
    progress(f"== Done: {len(provider_list)} providers, {len(emails)} emails -> {excel_path} "
             f"(history total={last_history['total'] if last_history else 0}, errors={len(errors)})")
    return {
        "excel": excel_path,
        "total_providers": len(provider_list),
        "total_emails": len(emails),
        "total_opportunities": len(all_opportunities),
        "steps": len(steps),
        "export_payload": master,
        "history": last_history,
        "errors": errors,
        "stopped": _stop(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="opportunity-batch", description="Sequential opportunity-provider batch runner")
    parser.add_argument("--source", nargs="*", default=["songdew"], choices=["songdew", "directories", "community"])
    parser.add_argument("--category", nargs="*", default=None, help="Songdew niche categories to iterate")
    parser.add_argument("--max-opportunities", type=int, default=50)
    parser.add_argument("--max-resolve", type=int, default=10)
    parser.add_argument("--max-web-pages", type=int, default=4)
    parser.add_argument("--verify-mx", action="store_true")
    parser.add_argument("--excel", default="opportunity_batch.xlsx", metavar="PATH")
    parser.add_argument("--history", default=None, metavar="PATH")
    parser.add_argument("--no-skip-scraped", action="store_true", help="Do not filter already-scraped providers")
    parser.add_argument("--reset-history", action="store_true")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass

    run_batch(
        sources=tuple(args.source),
        categories=tuple(args.category) if args.category else None,
        max_opportunities=args.max_opportunities,
        max_resolve=args.max_resolve,
        max_web_pages=args.max_web_pages,
        verify_mx=args.verify_mx,
        excel_path=args.excel,
        history_path=args.history,
        skip_scraped=not args.no_skip_scraped,
        reset_history=args.reset_history,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
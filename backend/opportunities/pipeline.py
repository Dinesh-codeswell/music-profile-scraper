"""Opportunity-provider contact pipeline — ingest → group → extract → dedupe.

Source-agnostic orchestration. Each adapter returns normalized Opportunity
records; the pipeline groups them by provider, extracts contact emails (directly
when the source exposes them, otherwise via the shared free waterfall after
profile resolution), dedupes/ranks, applies the persistent provider history, and
returns a result the exporter and CLI consume.

Phase 1 sources (Songdew) expose ``provider_email`` directly, so no resolution or
waterfall is needed. Phase 2 adds ``resolver``/``waterfall`` hooks for sources
that only give a provider name. The artist orchestration is never imported.
"""
from __future__ import annotations

from typing import Any, Callable

from ..email_extractor import classify_role, make_hit, merge_hits
from . import history
from .records import make_provider, opportunity_ref, provider_key
from .util import normalize_category

# Provenance tag + score bonus for emails a source hands over directly (an
# explicit contact field, not a regex guess) so they outrank waterfall hits.
_DIRECT_TAG = {"songdew": "songdew_api", "directories": "directory", "community": "community"}
_DIRECT_BONUS = 20
_ROLE_SCORES = {"booking": 30, "general": 20, "personal": 10}


def _direct_hit(email: str, source: str, url: str | None) -> dict[str, Any] | None:
    tag = _DIRECT_TAG.get(source, source)
    hit = make_hit(email, tag, url=url, context="provider_contact")
    if hit:
        hit["score"] = _ROLE_SCORES.get(hit["role"], 10) + 25 + _DIRECT_BONUS
    return hit


def _ingest(sources, *, max_opportunities, songdew_category, keyword, delay,
            directory_urls, community_niches, community_platforms, max_per_query,
            max_web_pages, adapters) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    opportunities: list[dict[str, Any]] = []
    checked: dict[str, Any] = {}
    notes: list[str] = []
    for src in sources:
        fn = adapters.get(src)
        if not fn:
            checked[src] = {"status": "skipped", "note": "unknown source"}
            continue
        try:
            if src == "songdew":
                res = fn(max_opportunities=max_opportunities, category=songdew_category,
                         keyword=keyword, delay=delay)
            elif src == "directories":
                res = fn(urls=directory_urls, max_pages=max_web_pages)
            elif src == "community":
                res = fn(niches=community_niches, platforms=community_platforms,
                         max_per_query=max_per_query)
            else:
                res = fn()
        except Exception as exc:  # noqa: BLE001 — one source failing is isolated
            checked[src] = {"status": "error", "error": str(exc)}
            continue
        opps = res.get("opportunities") or []
        opportunities.extend(opps)
        notes.extend(res.get("notes") or [])
        checked[src] = {"status": "ok", "opportunities": len(opps)}
    return opportunities, checked, notes


def _group(opportunities: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    providers: dict[str, dict[str, Any]] = {}
    for opp in opportunities:
        name = opp.get("provider_name") or opp.get("title") or opp.get("source_id") or "unknown"
        key = provider_key(name)
        prov = providers.get(key)
        if prov is None:
            prov = make_provider(name, category=opp.get("category"), source=opp.get("source"))
            providers[key] = prov
        prov["opportunities"].append(opportunity_ref(opp))
        if opp.get("source") and opp["source"] not in prov["sources"]:
            prov["sources"].append(opp["source"])
        if not prov["about"] and opp.get("about"):
            prov["about"] = opp["about"]
        if not prov["city"] and opp.get("city"):
            prov["city"] = opp["city"]
        for g in opp.get("genres") or []:
            if g not in prov["genres"]:
                prov["genres"].append(g)
        # Direct email exposed by the source → authoritative hit.
        if opp.get("provider_email"):
            hit = _direct_hit(opp["provider_email"], opp.get("source", ""), opp.get("url"))
            if hit:
                prov.setdefault("_hits", []).append(hit)
    return providers


def find_opportunity_contacts(
    *,
    sources: tuple[str, ...] = ("songdew",),
    max_opportunities: int = 50,
    category: str | None = None,
    songdew_category: str = "2",
    keyword: str = "",
    directory_urls: list[str] | None = None,
    community_niches: list[str] | None = None,
    community_platforms: tuple[str, ...] | None = None,
    max_per_query: int = 10,
    resolve: bool = False,
    max_resolve: int = 10,
    max_web_pages: int = 4,
    verify_mx: bool = False,
    skip_scraped: bool = False,
    history_path: str | None = None,
    delay: float = 0.4,
    progress: Callable[[str], None] | None = None,
    event: Any = None,
    stop_check: Callable[[], bool] | None = None,
    adapters: dict[str, Callable[..., dict[str, Any]]] | None = None,
    resolver: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None,
    waterfall: Callable[..., list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Discover opportunity providers and their public contact emails.

    ``sources`` selects adapters ("songdew", "directories", "community").
    ``category`` optionally filters opportunities to one canonical niche.
    ``resolve`` enables profile resolution + the free email waterfall for
    providers whose email is not exposed directly (Phase 2+). ``skip_scraped``
    filters providers already in the persistent history and records new ones.
    ``event`` (optional) streams live-dashboard events (opportunity / provider /
    fetch / query); ``stop_check`` (optional) is polled before each provider
    resolution so the live UI can stop a run cleanly. Adapters/resolver/waterfall
    are injectable for network-free testing.
    """
    say = progress or (lambda _m: None)

    def _stop() -> bool:
        try:
            return bool(stop_check and stop_check())
        except Exception:  # noqa: BLE001 — a UI hook must never break the pipeline
            return False

    def _emit(payload: dict[str, Any]) -> None:
        if event:
            try:
                event(payload)
            except Exception:  # noqa: BLE001 — a UI hook must never break the pipeline
                pass

    default_adapters = _default_adapters()
    adapters = {**default_adapters, **(adapters or {})}

    opportunities, checked, notes = _ingest(
        sources, max_opportunities=max_opportunities, songdew_category=songdew_category,
        keyword=keyword, delay=delay, directory_urls=directory_urls,
        community_niches=community_niches, community_platforms=community_platforms,
        max_per_query=max_per_query, max_web_pages=max_web_pages, adapters=adapters,
    )

    if category:
        want = normalize_category(category)
        before = len(opportunities)
        opportunities = [o for o in opportunities if o.get("category") == want]
        notes.append(f"Category filter '{want}': kept {len(opportunities)}/{before} opportunities.")

    providers = _group(opportunities)
    say(f"Ingested {len(opportunities)} opportunities -> {len(providers)} providers")

    # Stream the ingested opportunities into the live grid (Opportunities tab).
    if event:
        from .export import build_opportunity_rows
        _emit({"type": "query", "query": keyword or ", ".join(sources),
               "category": category or ", ".join(sources)})
        for row in build_opportunity_rows({"opportunities": opportunities}):
            _emit({"type": "opportunity", "row": row})

    # Persistent history filter (before any scraping/resolution).
    hist = None
    skipped = 0
    hist_path = None
    if skip_scraped:
        hist = history.load(history_path)
        hist_path = str(history.resolve_path(history_path))
        fresh: dict[str, dict[str, Any]] = {}
        for key, prov in providers.items():
            if history.is_seen(hist, prov):
                skipped += 1
            else:
                fresh[key] = prov
        providers = fresh
        if skipped:
            say(f"History: skipped {skipped} already-scraped providers")

    # Resolution + waterfall for providers lacking a direct email (Phase 2+).
    if resolve:
        if resolver is None:
            from .resolve import resolve_provider as resolver
        if waterfall is None:
            from .waterfall import extract_provider_emails as waterfall
    resolved_count = 0
    for prov in providers.values():
        if _stop():
            say("Stop requested — finishing provider resolution.")
            break
        if prov.get("_hits"):
            continue
        if resolve and resolver and waterfall and resolved_count < max_resolve:
            try:
                profiles = resolver(prov)
                prov["profiles"] = profiles
                hits = waterfall(prov, profiles, max_web_pages, event=event)
                prov.setdefault("_hits", []).extend(hits)
                resolved_count += 1
            except Exception as exc:  # noqa: BLE001 — per-provider isolation
                prov["notes"].append(f"resolution failed: {exc}")
        else:
            prov["notes"].append("no direct email exposed; enable resolve to search profiles")

    # Merge + rank each provider's hits; record history.
    recorded = 0
    for prov in providers.values():
        prov["emails"] = merge_hits(prov.pop("_hits", []))
        if hist is not None:
            history.record(hist, prov)
            recorded += 1

    provider_list = sorted(providers.values(), key=lambda p: (-len(p["emails"]), p["name"].casefold()))

    # Stream each finalized provider into the live grid (Providers + Emails tabs).
    if event:
        from .export import build_provider_rows
        for prov in provider_list:
            row = build_provider_rows({"providers": [prov]})[0]
            _emit({"type": "provider", "row": row,
                   "emails": [e["email"] for e in prov.get("emails") or []],
                   "email_details": prov.get("emails") or [],
                   "provider": prov})

    # Global unique-email index (an email may serve several providers).
    email_index: dict[str, dict[str, Any]] = {}
    for prov in provider_list:
        for e in prov["emails"]:
            entry = email_index.setdefault(e["email"], {**e, "providers": []})
            if prov["name"] not in entry["providers"]:
                entry["providers"].append(prov["name"])
            entry["score"] = max(entry["score"], e["score"])
    unique_emails = sorted(email_index.values(), key=lambda x: (-x["score"], x["email"]))
    for i, e in enumerate(unique_emails):
        e["rank"] = i + 1
    shared = [e["email"] for e in unique_emails if len(e["providers"]) > 1]
    if shared:
        notes.append(f"{len(shared)} email(s) shared across multiple providers (deduped).")

    if verify_mx and unique_emails:
        from ..email_verifier import verify_emails
        mx = verify_emails([e["email"] for e in unique_emails])
        for e in unique_emails:
            e["mx"] = mx.get(e["email"])
        for prov in provider_list:
            for e in prov["emails"]:
                e["mx"] = mx.get(e["email"])

    if hist is not None:
        history.save(history_path, hist)

    by_category: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for opp in opportunities:
        by_category[opp["category"]] = by_category.get(opp["category"], 0) + 1
        by_source[opp["source"]] = by_source.get(opp["source"], 0) + 1

    result: dict[str, Any] = {
        "opportunities": opportunities,
        "providers": provider_list,
        "emails": unique_emails,
        "counts": {
            "opportunities": len(opportunities),
            "providers": len(provider_list),
            "emails": len(unique_emails),
            "by_category": by_category,
            "by_source": by_source,
        },
        "sources_checked": checked,
        "notes": notes,
    }
    if hist is not None:
        result["history"] = {"path": hist_path, "skipped": skipped,
                             "recorded": recorded, "total": history.count(hist)}
    say(f"Done: {len(provider_list)} providers, {len(unique_emails)} unique emails")
    return result


def _default_adapters() -> dict[str, Callable[..., dict[str, Any]]]:
    from . import songdew
    adapters: dict[str, Callable[..., dict[str, Any]]] = {"songdew": songdew.collect}
    try:
        from . import directories
        adapters["directories"] = directories.collect
    except Exception:  # noqa: BLE001 — optional Phase 2 adapter
        pass
    try:
        from . import community
        adapters["community"] = community.collect
    except Exception:  # noqa: BLE001 — optional Phase 3 adapter
        pass
    return adapters
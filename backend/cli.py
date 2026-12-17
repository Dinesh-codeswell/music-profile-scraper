"""Headless CLI tool for Artist Import Studio.

Usage:
  python -m backend.cli search "Prateek Kuhad"
  python -m backend.cli info 0tC995Rfn9k2l7nqgCZsV7
  python -m backend.cli tour 0tC995Rfn9k2l7nqgCZsV7
  python -m backend.cli epk 0tC995Rfn9k2l7nqgCZsV7
  python -m backend.cli mcp
"""
from __future__ import annotations

import argparse
import json
import sys

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from . import apple_provider, fusion, geo, spotify_provider


def fmt(n) -> str:
    """Compact number formatting shared by the social commands."""
    if n is None:
        return "—"
    if n >= 1e9:
        return f"{n / 1e9:.1f}B"
    if n >= 1e6:
        return f"{n / 1e6:.1f}M"
    if n >= 1e3:
        return f"{n / 1e3:.1f}K"
    return str(n)


def cmd_search(args: argparse.Namespace):
    query = args.query
    prov = args.provider.lower()
    mod = apple_provider if prov == "apple" else spotify_provider
    res = mod.resolve(query)
    print(f"\n🔍 Search Results for '{query}' [{prov}]:")
    if res.resolved:
        print(f"  ✓ Exact Match: {res.name} (ID: {res.id}) -> {res.url}")
    elif res.candidates:
        print(f"  Found {len(res.candidates)} candidate(s):")
        for i, c in enumerate(res.candidates, 1):
            meta = " · ".join(filter(None, [getattr(c, "genre", None), getattr(c, "country", None)]))
            meta_str = f" | {meta}" if meta else ""
            print(f"  {i}. {c.name} (ID: {c.id}){meta_str}")
    else:
        print("  ✗ No artists found.")


def cmd_info(args: argparse.Namespace):
    artist_id = args.id
    prov = args.provider.lower()
    mod = apple_provider if prov == "apple" else spotify_provider
    profile = mod.fetch_artist(artist_id)

    if not args.no_fuse:
        profile = fusion.fuse_profiles(profile)

    print(f"\n🎵 Artist Profile: {profile.name}")
    print(f"   Provider:        {profile.provider.upper()} (ID: {profile.id})")
    print(f"   Cross-Fused:     {'Yes ⚡' if profile.fused else 'No'}")
    if profile.genres:
        print(f"   Genres:          {', '.join(profile.genres)}")
    if profile.stats:
        listeners = profile.stats.get("monthly_listeners")
        followers = profile.stats.get("followers")
        rank = profile.stats.get("world_rank")
        if listeners:
            print(f"   Monthly Streams: {listeners:,}")
        if rank:
            print(f"   World Rank:      #{rank:,}")
        if followers:
            print(f"   Followers:       {followers:,}")
    if profile.top_cities:
        print(f"   Top Audience:    {profile.top_cities[0].city} ({profile.top_cities[0].listeners:,} listeners)")
    print(f"   Tracks Available:{len(profile.top_tracks)}")
    print(f"   Albums/Singles:  {len(profile.albums)}")
    print(f"   Tour Events:     {len(profile.events)}")
    if profile.url:
        print(f"   Streaming URL:   {profile.url}")


def cmd_tour(args: argparse.Namespace):
    artist_id = args.id
    profile = spotify_provider.fetch_artist(artist_id)
    analysis = geo.analyze_tour_opportunities(profile)

    print(f"\n🗺️ Tour & Geographic Intelligence for {analysis['artist_name']}:")
    print(f"   💡 {analysis['insight_headline']}")
    print(f"   {analysis['insight_detail']}\n")

    print("   📍 Audience Hubs ('Where They Listen'):")
    for c in analysis["cities"]:
        print(f"      • {c['city']} ({c['listeners']:,} listeners)")

    print("\n   🎯 High-Potential Tour Opportunities (Unserved):")
    if analysis["opportunities"]:
        for opp in analysis["opportunities"]:
            print(f"      ★ {opp['city']}: {opp['listeners']:,} listeners | Rec: {opp['recommended_capacity']}")
    else:
        print("      No major unserved tour gaps detected.")


def cmd_epk(args: argparse.Namespace):
    artist_id = args.id
    prov = args.provider.lower()
    mod = apple_provider if prov == "apple" else spotify_provider
    profile = mod.fetch_artist(artist_id)
    profile = fusion.fuse_profiles(profile)

    print(f"\n📄 Electronic Press Kit Summary: {profile.name}")
    print(f"   Link: http://127.0.0.1:8000/epk/{prov}/{artist_id}")
    if profile.biography:
        snippet = profile.biography[:180] + "..." if len(profile.biography) > 180 else profile.biography
        print(f"\n   Bio: \"{snippet}\"")
    print("\n   Top Tracks:")
    for t in profile.top_tracks[:5]:
        preview = " [30s audio ready]" if t.preview_url else ""
        print(f"      • {t.name} ({t.album or 'Single'}){preview}")


def main():
    parser = argparse.ArgumentParser(
        prog="artist-studio",
        description="Artist Import Studio — Headless CLI & Music Intelligence",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Search
    p_search = sub.add_parser("search", help="Search artist across streaming services")
    p_search.add_argument("query", help="Artist name or URL")
    p_search.add_argument("--provider", default="spotify", choices=["spotify", "apple"])

    # Info
    p_info = sub.add_parser("info", help="Get artist profile with cross-platform fusion")
    p_info.add_argument("id", help="Artist ID")
    p_info.add_argument("--provider", default="spotify", choices=["spotify", "apple"])
    p_info.add_argument("--no-fuse", action="store_true", help="Disable dual-provider fusion")

    # Tour
    p_tour = sub.add_parser("tour", help="Run geographic tour routing & opportunity analysis")
    p_tour.add_argument("id", help="Spotify Artist ID")

    # EPK
    p_epk = sub.add_parser("epk", help="Generate EPK summary")
    p_epk.add_argument("id", help="Artist ID")
    p_epk.add_argument("--provider", default="spotify", choices=["spotify", "apple"])

    # MCP
    sub.add_parser("mcp", help="Launch Model Context Protocol (MCP) stdio server for AI agents")

    # Social
    p_social = sub.add_parser(
        "social",
        help="Fetch a social media profile (Instagram, Facebook, YouTube)",
    )
    p_social.add_argument(
        "provider",
        choices=["instagram", "facebook", "youtube"],
        help="Social platform",
    )
    p_social.add_argument("handle", help="Username / @handle / page URL")

    # Emails
    p_emails = sub.add_parser(
        "emails",
        help="Find artist contact emails (Spotify-anchored free-source waterfall)",
    )
    p_emails.add_argument("query", help="Artist name or Spotify artist URL")
    p_emails.add_argument("--max-pages", type=int, default=8, help="Max website pages to crawl (0-20)")
    p_emails.add_argument("--verify-mx", action="store_true", help="Also check each email's domain has MX records (opt-in, adds DNS latency)")
    p_emails.add_argument("--json", action="store_true", help="Print full JSON result")

    # Discover
    p_discover = sub.add_parser(
        "discover",
        help="Discover artist profile URLs from free web search (niche/site/boolean queries)",
    )
    p_discover.add_argument("niche", nargs="?", default="", help="Niche keyword phrase, e.g. 'indie folk singer songwriter'")
    p_discover.add_argument("--extra", nargs="*", default=None, help="Extra narrowing keywords (e.g. india hindi)")
    p_discover.add_argument("--platforms", nargs="*", default=None,
                            choices=["spotify", "instagram", "youtube", "twitter", "facebook"],
                            help="Restrict to these profile types (generic mode; default: all)")
    p_discover.add_argument("--curated", action="store_true", help="Use the vetted location/genre query library")
    p_discover.add_argument("--location", default=None, help="Country/region for curated mode (e.g. India); implies --curated")
    p_discover.add_argument("--cities", nargs="*", default=None, help="Cities for precise location matching (e.g. Mumbai Bangalore Delhi)")
    p_discover.add_argument("--genre", nargs="*", default=None, help="Genre niches (e.g. 'indie folk' 'bedroom pop')")
    p_discover.add_argument("--negative", nargs="*", default=None, help="Excluded terms (default: playback Bollywood T-Series 'Zee Music')")
    p_discover.add_argument("--category", nargs="*", default=None,
                            choices=["bandcamp", "soundcloud", "audiomack", "reverbnation", "linkinbio",
                                     "instagram", "twitter", "youtube", "spotify", "epk", "websites", "genre_regional", "curated_lists"],
                            help="Restrict curated query categories")
    p_discover.add_argument("--year", type=int, default=None, help="Year for curated-list freshness (default: current)")
    p_discover.add_argument("--max-per-query", type=int, default=10, help="Results per search query")
    p_discover.add_argument("--region", default="us-en", help="DuckDuckGo region code")
    p_discover.add_argument("--with-emails", action="store_true", help="Run the email waterfall on top Spotify candidates")
    p_discover.add_argument("--max-email-artists", type=int, default=3, help="How many Spotify candidates to enrich with emails")
    p_discover.add_argument("--enrich", action="store_true", help="Gather emails + social links for top leads (all platforms)")
    p_discover.add_argument("--max-enrich", type=int, default=5, help="How many leads to enrich")
    p_discover.add_argument("--excel", default=None, metavar="PATH", help="Write an .xlsx workbook (Artists + Emails sheets)")
    p_discover.add_argument("--skip-scraped", action="store_true", help="Filter out artists already scraped in previous runs (persistent history)")
    p_discover.add_argument("--history", default=None, metavar="PATH", help="Scrape-history JSON path (default: data/scrape_history.json)")
    p_discover.add_argument("--reset-history", action="store_true", help="Clear the scrape history before running")
    p_discover.add_argument("--json", action="store_true", help="Print full JSON result")

    # Opportunities (separate module: find opportunity-posters' contact emails)
    p_opp = sub.add_parser(
        "opportunities",
        help="Discover opportunity providers (curators/radios/blogs) and their contact emails",
    )
    p_opp.add_argument("--source", nargs="*", default=["songdew"],
                       choices=["songdew", "directories", "community"], help="Source adapters to run")
    p_opp.add_argument("--category", default=None, help="Filter to one niche (playlist, radio_play, publication, ...)")
    p_opp.add_argument("--max-opportunities", type=int, default=50, help="Max opportunities to ingest")
    p_opp.add_argument("--keyword", default="", help="Songdew listing keyword filter")
    p_opp.add_argument("--songdew-tab", default="2", help="Songdew listing tab (2=Open)")
    p_opp.add_argument("--directory-urls", nargs="*", default=None, help="Public curator directory URLs to mine")
    p_opp.add_argument("--community-niches", nargs="*", default=None, help="Niche phrases for community search")
    p_opp.add_argument("--community-platforms", nargs="*", default=None,
                       choices=["instagram", "twitter", "youtube", "facebook", "reddit"], help="Community platforms")
    p_opp.add_argument("--max-per-query", type=int, default=10, help="Results per community search query")
    p_opp.add_argument("--resolve", action="store_true", help="Resolve profiles + run email waterfall for providers without a direct email")
    p_opp.add_argument("--max-resolve", type=int, default=10, help="Max providers to resolve via waterfall")
    p_opp.add_argument("--max-web-pages", type=int, default=4, help="Max website pages to crawl per provider")
    p_opp.add_argument("--verify-mx", action="store_true", help="Check each email's domain has MX records (opt-in)")
    p_opp.add_argument("--skip-scraped", action="store_true", help="Filter providers already scraped (persistent history)")
    p_opp.add_argument("--history", default=None, metavar="PATH", help="Opportunity-history JSON path (default: data/opportunity_history.json)")
    p_opp.add_argument("--reset-history", action="store_true", help="Clear the opportunity history before running")
    p_opp.add_argument("--excel", default=None, metavar="PATH", help="Write an .xlsx workbook (Opportunities + Providers + Emails)")
    p_opp.add_argument("--json", action="store_true", help="Print full JSON result")

    args = parser.parse_args()

    if args.command == "search":
        cmd_search(args)
    elif args.command == "info":
        cmd_info(args)
    elif args.command == "tour":
        cmd_tour(args)
    elif args.command == "epk":
        cmd_epk(args)
    elif args.command == "mcp":
        from .mcp_server import run_stdio_server
        run_stdio_server()
    elif args.command == "social":
        cmd_social(args)
    elif args.command == "emails":
        cmd_emails(args)
    elif args.command == "discover":
        cmd_discover(args)
    elif args.command == "opportunities":
        cmd_opportunities(args)


def cmd_emails(args: argparse.Namespace):
    """Run the email waterfall and print ranked contacts with provenance."""
    from .email_finder import find_artist_emails

    result = find_artist_emails(args.query, max_web_pages=max(0, min(args.max_pages, 20)))
    if getattr(args, "verify_mx", False) and not result.get("error"):
        from .email_verifier import verify_emails
        mx = verify_emails([e["email"] for e in result.get("emails") or []])
        for e in result.get("emails") or []:
            e["mx"] = mx.get(e["email"])
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    if result.get("error"):
        print(f"✗ {result['error']}")
        return
    anchor = result.get("anchor") or {}
    print(f"\n📧 Email discovery: {anchor.get('name', args.query)}")
    print(f"   Anchor: spotify:{anchor.get('id')}")
    emails = result.get("emails") or []
    if not emails:
        print("   No public contact emails found on any free source.")
    for e in emails:
        sources = ", ".join(dict.fromkeys(s["platform"] for s in e["sources"]))
        mx = e.get("mx")
        mx_tag = ""
        if mx:
            mx_tag = "  MX:ok" if mx.get("mx_valid") else ("  MX:unknown" if mx.get("mx_valid") is None else "  MX:none")
        print(f"   {e['rank']}. {e['email']}  [{e['role']} · score {e['score']}{mx_tag}]")
        print(f"      via: {sources}")
        for s in e["sources"]:
            if s.get("url"):
                print(f"        - {s['url']}")
    print("\n   Sources checked:")
    for platform, st in (result.get("sources_checked") or {}).items():
        extra = f" ({st['note']})" if st.get("note") else ""
        extra += f" (error: {st['error']})" if st.get("error") else ""
        print(f"      {platform}: {st['status']}{extra}")
    for note in result.get("notes") or []:
        print(f"   ⚠ {note}")


def cmd_discover(args: argparse.Namespace):
    """Discover artist profile URLs from free web search and print/export them."""
    from .artist_discovery import discover_artists

    if args.reset_history:
        from . import scrape_history
        p = scrape_history.reset(args.history)
        print(f"↺ Scrape history cleared: {p}")

    kwargs = dict(
        extra_terms=args.extra,
        max_per_query=args.max_per_query,
        region=args.region,
        with_emails=args.with_emails,
        max_email_artists=args.max_email_artists,
        curated=args.curated,
        location=args.location,
        cities=args.cities,
        genres=args.genre,
        negatives=args.negative,
        categories=tuple(args.category) if args.category else None,
        year=args.year,
        enrich=args.enrich or bool(args.excel),
        max_enrich=args.max_enrich,
        skip_scraped=args.skip_scraped,
        history_path=args.history,
    )
    if args.platforms:
        kwargs["platforms"] = tuple(args.platforms)
    result = discover_artists(args.niche, **kwargs)

    if args.excel:
        from .export_excel import export_xlsx
        summary = export_xlsx(result, args.excel)
        result["excel"] = summary

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    print(f"\n🔎 Artist discovery: {result['niche'] or result.get('location') or ''}  [{result.get('mode')}]")
    counts = result.get("counts") or {}
    print("   Found: " + (", ".join(f"{p}={n}" for p, n in counts.items()) or "nothing"))
    for c in result.get("candidates") or []:
        ident = c.get("id") or c.get("handle") or ""
        print(f"   [{c['platform']}] {c['name']}  {('(' + ident + ')') if ident else ''}")
        print(f"      {c['url']}")
        enr = c.get("enrichment") or {}
        emails = enr.get("emails") or []
        if emails:
            print("      emails: " + ", ".join(f"{e['email']} [{e['role']}]" for e in emails[:3]))
        if enr.get("socials"):
            print(f"      socials: {len(enr['socials'])} links")
        er = c.get("emails_result")
        if er and not enr:
            top = (er.get("emails") or [])[:3]
            print("      emails: " + (", ".join(f"{e['email']} [{e['role']}]" for e in top) or "none found"))
        if c.get("emails_error"):
            print(f"      emails error: {c['emails_error']}")
        if c.get("enrichment_error"):
            print(f"      enrich error: {c['enrichment_error']}")
    for err in result.get("errors") or []:
        print(f"   ✗ query failed: {err}")
    for note in result.get("notes") or []:
        print(f"   ⚠ {note}")
    if args.excel:
        s = result["excel"]
        print(f"\n📊 Excel: {s['filepath']}  ({s['artist_rows']} artists, {s['email_rows']} email rows)")
    h = result.get("history")
    if h:
        print(f"🗂  History: {h['path']}  (skipped {h['skipped']}, recorded {h['recorded']}, total {h['total']})")


def cmd_opportunities(args: argparse.Namespace):
    """Discover opportunity providers and print/export their contact emails."""
    from .opportunities import find_opportunity_contacts
    from .opportunities import history as opp_history

    if args.reset_history:
        p = opp_history.reset(args.history)
        print(f"[reset] Opportunity history cleared: {p}")

    result = find_opportunity_contacts(
        sources=tuple(args.source),
        max_opportunities=args.max_opportunities,
        category=args.category,
        songdew_category=args.songdew_tab,
        keyword=args.keyword,
        directory_urls=args.directory_urls,
        community_niches=args.community_niches,
        community_platforms=tuple(args.community_platforms) if args.community_platforms else None,
        max_per_query=args.max_per_query,
        resolve=args.resolve,
        max_resolve=args.max_resolve,
        max_web_pages=args.max_web_pages,
        verify_mx=args.verify_mx,
        skip_scraped=args.skip_scraped,
        history_path=args.history,
        progress=lambda m: print(f"   {m}", flush=True),
    )

    if args.excel:
        from .opportunities.export import export_opportunities_xlsx
        result["excel"] = export_opportunities_xlsx(result, args.excel)

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    counts = result.get("counts") or {}
    print(f"\nOpportunity providers: sources={', '.join(args.source)}")
    print(f"   Opportunities: {counts.get('opportunities', 0)}  Providers: {counts.get('providers', 0)}  Unique emails: {counts.get('emails', 0)}")
    by_cat = counts.get("by_category") or {}
    if by_cat:
        print("   By category: " + ", ".join(f"{c}={n}" for c, n in sorted(by_cat.items())))
    for p in result.get("providers") or []:
        emails = p.get("emails") or []
        email_str = ", ".join(f"{e['email']} [{e['role']}]" for e in emails[:3]) or "no email found"
        print(f"   - {p['name']}  ({p.get('category')}, {len(p.get('opportunities') or [])} opps)")
        print(f"       {email_str}")
        for note in p.get("notes") or []:
            print(f"       note: {note}")
    for src, st in (result.get("sources_checked") or {}).items():
        extra = f" (error: {st['error']})" if st.get("error") else ""
        print(f"   source {src}: {st['status']}{extra}")
    for note in result.get("notes") or []:
        print(f"   note: {note}")
    if args.excel:
        s = result["excel"]
        print(f"\nExcel: {s['filepath']}  ({s['opportunity_rows']} opportunities, {s['provider_rows']} providers, {s['email_rows']} email rows)")
    h = result.get("history")
    if h:
        print(f"History: {h['path']}  (skipped {h['skipped']}, recorded {h['recorded']}, total {h['total']})")


def cmd_social(args: argparse.Namespace):
    """Print a social media profile summary to the console."""
    provider = args.provider
    handle = args.handle

    if provider == "instagram":
        # instagram_provider.fetch normalizes scraper failures to ValueError
        # (not-found + bad input) and RuntimeError (gated/blocked/upstream).
        from .instagram_provider import fetch as ig_fetch

        try:
            profile = ig_fetch(handle)
        except (ValueError, RuntimeError) as exc:
            print(f"✗ {exc}")
            return
        print(f"\n📸 Instagram: {profile.name}")
        print(f"   Handle:  @{profile.handle}")
        print(f"   ID:      {profile.id}")
        print(f"   URL:     {profile.url}")
        print(f"   Followers: {profile.followers:,}" if profile.followers else "   Followers: —")
        print(f"   Verified: {profile.is_verified}")
        if profile.bio:
            print(f"   Bio:     {profile.bio}")
        if profile.category:
            print(f"   Category: {profile.category}")
        if profile.engagement and profile.engagement.median_plays is not None:
            eg = profile.engagement
            er = f"{eg.er_pct}%" if eg.er_pct is not None else "—"
            print(f"   Engagement: {fmt(eg.median_plays)} avg plays/reel · ER {er}")
            print(f"   Reels analyzed: {eg.reels_analyzed} ({eg.window})")

    elif provider == "facebook":
        from .facebook_provider import fetch as fb_fetch

        try:
            profile = fb_fetch(handle)
        except ValueError as exc:
            print(f"✗ {exc}")
            return
        print(f"\n📘 Facebook: {profile.name}")
        print(f"   Page:    {profile.handle}")
        print(f"   ID:      {profile.id}")
        print(f"   URL:     {profile.url}")
        if profile.followers_raw:
            print(f"   Followers: {profile.followers_raw}")
        if profile.bio:
            print(f"   Bio:     {profile.bio}")
        if profile.category:
            print(f"   Category: {profile.category}")

    elif provider == "youtube":
        from .youtube_provider import fetch as yt_fetch

        try:
            profile = yt_fetch(handle)
        except ValueError as exc:
            print(f"✗ {exc}")
            return
        print(f"\n📺 YouTube: {profile.name}")
        print(f"   Channel: {profile.handle or 'N/A'}")
        print(f"   ID:      {profile.id}")
        print(f"   URL:     {profile.url}")
        if profile.followers_raw:
            print(f"   Followers: {profile.followers_raw} ({'approx' if profile.followers_approx else 'exact'})")
        if profile.stats.get("videos") is not None:
            print(f"   Videos:  {profile.stats['videos']:,}")
        if profile.stats.get("joined_date"):
            print(f"   Joined:  {profile.stats['joined_date']}")


if __name__ == "__main__":
    main()

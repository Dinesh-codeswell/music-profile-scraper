"""Spotify-anchored artist email discovery — free-source waterfall.

Order of attack (each step independent; a failure degrades that branch only):

1. Spotify anchor (URL paste or name resolve) → bio regex + external_links.
2. Instagram (handle from Spotify links) → bio regex + bio_links as web seeds.
3. Facebook (handle from Spotify links) → ``page_email`` contact field +
   about-text regex + page_website as web seed.
3b. Twitter/X (handle from Spotify links) → free FxEmbed API bio regex +
   expanded profile website / in-bio links as web seeds.
4. YouTube (name search, top candidate, flagged unconfirmed) → about-page
   description regex + external links (which sometimes ARE email addresses).
5. Website / link-in-bio crawl of all collected seeds (bounded page count).

Every address keeps full provenance (platform, page URL, context) and is
deduped/ranked by ``email_extractor.merge_hits``. No logins, no API keys, no
CAPTCHA solving — the gated IG/YT "business email" buttons are out of scope.
"""
from __future__ import annotations

from typing import Any

from . import (
    facebook_provider,
    instagram_provider,
    social_resolver,
    spotify_provider,
    twitter_provider,
    web_crawler,
    youtube_provider,
)
from .email_extractor import EMAIL_RE, extract_from_text, make_hit, merge_hits

_MAX_SEEDS = 10


def _status(handle: str | None, state: str, **extra: Any) -> dict[str, Any]:
    return {"handle": handle, "status": state, **extra}


def _emails_in_links(links: list[str], source: str) -> list[dict[str, Any]]:
    """Some platforms (YouTube) list a bare email as an 'external link'."""
    hits = []
    for link in links:
        m = EMAIL_RE.search(link)
        if m:
            h = make_hit(m.group(0), source, url=link, context="link")
            if h:
                hits.append(h)
    return hits


def _emit(event: Any, **payload: Any) -> None:
    """Best-effort live-dashboard event (never breaks the waterfall)."""
    if event:
        try:
            event(payload)
        except Exception:  # noqa: BLE001 — a UI hook must never kill discovery
            pass


def find_artist_emails(query: str, *, max_web_pages: int = 8, event: Any = None) -> dict[str, Any]:
    """Run the email waterfall for an artist name or Spotify artist URL/URI."""
    query = query.strip()
    all_hits: list[dict[str, Any]] = []
    web_seeds: list[str] = []
    notes: list[str] = []
    checked: dict[str, Any] = {}

    def add_seeds(links: list[str]) -> None:
        for link in links:
            if link and link not in web_seeds:
                web_seeds.append(link)

    # 1. Anchor — same rules as social_resolver (URL trusted, else best match).
    anchor_id: str | None = None
    anchor_name: str | None = None
    from_url = False
    m = social_resolver._SPOTIFY_URL_RE.search(query) or social_resolver._SPOTIFY_URI_RE.search(query)
    if m:
        anchor_id, anchor_name, from_url = m.group(1), query, True
    else:
        sp_resolve = spotify_provider.resolve(query)
        if sp_resolve.resolved and sp_resolve.id:
            anchor_id, anchor_name = sp_resolve.id, sp_resolve.name or query
        elif sp_resolve.candidates:
            exact = [c for c in sp_resolve.candidates if (c.name or "").casefold() == query.casefold()]
            best = exact[0] if exact else sp_resolve.candidates[0]
            anchor_id, anchor_name = best.id, best.name or query

    if not anchor_id:
        return {"anchor": None, "emails": [], "error": f"Could not resolve '{query}' on Spotify"}

    anchor = {"provider": "spotify", "id": anchor_id, "name": anchor_name}

    # Spotify profile: bio + external links (best-effort around the anchor).
    sp_links: list[str] = []
    sp_url = f"https://open.spotify.com/artist/{anchor_id}"
    _emit(event, type="navigate", url=sp_url, platform="spotify", status="loading")
    try:
        sp_profile = spotify_provider.fetch_artist(anchor_id)
        anchor_name = sp_profile.name or anchor_name
        anchor["name"] = anchor_name
        anchor["biography"] = sp_profile.biography or ""
        sp_stats = getattr(sp_profile, "stats", {}) or {}
        anchor["monthly_listeners"] = sp_stats.get("monthly_listeners")
        anchor["followers"] = sp_stats.get("followers")
        anchor["world_rank"] = sp_stats.get("world_rank")
        all_hits.extend(extract_from_text(sp_profile.biography, "spotify_bio", url=sp_profile.url))
        sp_links = social_resolver._collect_links(sp_profile.external_links)
        all_hits.extend(_emails_in_links(sp_links, "spotify_bio"))
        add_seeds(sp_links)
        checked["spotify"] = _status(anchor_id, "ok", emails_found=len(all_hits))
        _emit(event, type="fetch", url=sp_profile.url or sp_url, platform="spotify", status="ok",
              title=anchor_name or "", description=(sp_profile.biography or "")[:300],
              image=getattr(sp_profile, "image_url", "") or "",
              emails=len(all_hits))
    except Exception as exc:  # noqa: BLE001 — anchor stands on its own
        checked["spotify"] = _status(anchor_id, "error", error=str(exc))
        notes.append(f"Spotify profile enrichment failed: {exc}")
        _emit(event, type="fetch", url=sp_url, platform="spotify", status=f"error: {exc}")

    derived: dict[str, str] = {}
    for url in sp_links:
        for platform in ("instagram", "facebook", "twitter", "soundcloud"):
            if platform not in derived:
                h = social_resolver._extract_handle(url, platform)
                if h:
                    derived[platform] = h

    # 2. Instagram — bio regex + bio links as web seeds.
    if derived.get("instagram"):
        handle = derived["instagram"]
        _emit(event, type="navigate", url=f"https://www.instagram.com/{handle}/",
              platform="instagram", status="loading")
        try:
            ig = instagram_provider.fetch(handle)
            before = len(all_hits)
            all_hits.extend(extract_from_text(ig.bio, "instagram_bio", url=ig.url))
            all_hits.extend(_emails_in_links(ig.external_links, "instagram_bio"))
            add_seeds(ig.external_links)
            checked["instagram"] = _status(handle, "ok", emails_found=len(all_hits) - before)
            notes.append("Instagram 'Email' contact button requires login — only bio/bio-links scanned.")
            _emit(event, type="fetch", url=ig.url, platform="instagram", status="ok",
                  title=getattr(ig, "name", "") or f"@{handle}", description=(ig.bio or "")[:300],
                  image=getattr(ig, "avatar_url", "") or "", emails=len(all_hits) - before)
        except Exception as exc:  # noqa: BLE001
            checked["instagram"] = _status(handle, "error", error=str(exc))
            _emit(event, type="fetch", url=f"https://www.instagram.com/{handle}/",
                  platform="instagram", status=f"error: {exc}")
    else:
        checked["instagram"] = _status(None, "skipped", note="no Instagram link on Spotify profile")

    # 3. Facebook — explicit page_email field + about text + website seed.
    if derived.get("facebook"):
        handle = derived["facebook"]
        _emit(event, type="navigate", url=f"https://www.facebook.com/{handle}",
              platform="facebook", status="loading")
        try:
            fb = facebook_provider.fetch(handle)
            before = len(all_hits)
            page_email = (fb.raw or {}).get("page_email")
            if page_email:
                h = make_hit(str(page_email), "facebook_page_email", url=fb.url, context="page_email")
                if h:
                    all_hits.append(h)
            all_hits.extend(extract_from_text(fb.bio, "facebook_about", url=fb.url))
            all_hits.extend(extract_from_text((fb.raw or {}).get("page_about"), "facebook_about", url=fb.url))
            website = (fb.raw or {}).get("page_website")
            if website:
                add_seeds([str(website)])
            checked["facebook"] = _status(handle, "ok", emails_found=len(all_hits) - before)
            _emit(event, type="fetch", url=fb.url, platform="facebook", status="ok",
                  title=getattr(fb, "name", "") or handle, description=(fb.bio or "")[:300],
                  image=getattr(fb, "avatar_url", "") or "", emails=len(all_hits) - before)
        except Exception as exc:  # noqa: BLE001
            checked["facebook"] = _status(handle, "error", error=str(exc))
            _emit(event, type="fetch", url=f"https://www.facebook.com/{handle}",
                  platform="facebook", status=f"error: {exc}")
    else:
        checked["facebook"] = _status(None, "skipped", note="no Facebook link on Spotify profile")

    # 3b. Twitter/X — free FxEmbed API: bio regex + expanded website/bio-link seeds.
    if derived.get("twitter"):
        handle = derived["twitter"]
        _emit(event, type="navigate", url=f"https://x.com/{handle}", platform="twitter", status="loading")
        try:
            tw = twitter_provider.fetch(handle)
            before = len(all_hits)
            all_hits.extend(extract_from_text(tw.bio, "twitter_bio", url=tw.url))
            all_hits.extend(_emails_in_links(tw.external_links, "twitter_bio"))
            add_seeds(tw.external_links)
            checked["twitter"] = _status(handle, "ok", emails_found=len(all_hits) - before)
            _emit(event, type="fetch", url=tw.url, platform="twitter", status="ok",
                  title=getattr(tw, "name", "") or f"@{handle}", description=(tw.bio or "")[:300],
                  image=getattr(tw, "avatar_url", "") or "", emails=len(all_hits) - before)
        except Exception as exc:  # noqa: BLE001
            checked["twitter"] = _status(handle, "error", error=str(exc))
            _emit(event, type="fetch", url=f"https://x.com/{handle}", platform="twitter",
                  status=f"error: {exc}")
    else:
        checked["twitter"] = _status(None, "skipped", note="no Twitter/X link on Spotify profile")

    # 4. YouTube — name search → top candidate (unconfirmed) → description+links.
    #    With a pasted Spotify URL, only search once the real name is known.
    if from_url:
        yt_query = anchor_name if anchor_name and anchor_name != query else None
    else:
        yt_query = anchor_name
    if yt_query:
        try:
            yt_resolve = youtube_provider.resolve(yt_query)
            cand = None
            if yt_resolve.resolved and yt_resolve.id:
                cand = yt_resolve.id
            elif yt_resolve.candidates:
                cand = yt_resolve.candidates[0].id
            if cand:
                _emit(event, type="navigate", url=f"https://www.youtube.com/channel/{cand}",
                      platform="youtube", status="loading")
                yt = youtube_provider.fetch(cand)
                before = len(all_hits)
                all_hits.extend(extract_from_text(yt.bio, "youtube_description", url=yt.url))
                all_hits.extend(_emails_in_links(yt.external_links, "youtube_description"))
                add_seeds(yt.external_links)
                checked["youtube"] = _status(
                    yt.handle or cand, "ok",
                    emails_found=len(all_hits) - before,
                    needs_confirmation=True,
                    has_business_email_button=yt.stats.get("has_business_email_button", False),
                )
                notes.append("YouTube channel matched by name search — confirm it is the artist's channel.")
                if yt.stats.get("has_business_email_button"):
                    notes.append("YouTube gated business-email button present (login+CAPTCHA) — not bypassed.")
                _emit(event, type="fetch", url=yt.url, platform="youtube", status="ok",
                      title=getattr(yt, "name", "") or cand, description=(yt.bio or "")[:300],
                      image=getattr(yt, "avatar_url", "") or "", emails=len(all_hits) - before)
            else:
                checked["youtube"] = _status(None, "not_found")
        except Exception as exc:  # noqa: BLE001
            checked["youtube"] = _status(None, "error", error=str(exc))
    else:
        checked["youtube"] = _status(None, "skipped", note="no artist name available for YouTube search")

    # 5. Website / link-in-bio crawl (bounded).
    crawl: dict[str, Any] = {"hits": [], "pages": []}
    seeds = web_seeds[:_MAX_SEEDS]
    if seeds:
        try:
            crawl = web_crawler.crawl_for_emails(seeds, max_pages=max_web_pages, event=event)
            all_hits.extend(crawl["hits"])
            checked["website"] = _status(None, "ok", pages_crawled=len(crawl["pages"]), emails_found=len(crawl["hits"]))
        except Exception as exc:  # noqa: BLE001
            checked["website"] = _status(None, "error", error=str(exc))
    else:
        checked["website"] = _status(None, "skipped", note="no website or link-in-bio seeds found")

    return {
        "anchor": anchor,
        "derived_from": "spotify_external_links",
        "emails": merge_hits(all_hits),
        "sources_checked": checked,
        "web_crawl": crawl["pages"],
        "notes": notes,
    }
"""YouTube provider — public channel-page parse via ``curl_cffi`` (no library, no key).

Never guess handles — verified: ``@arijitsingh`` and ``@ArijitSinghOfficial`` both
404; the real handle is ``@Official_ArijitSingh``. Resolve by URL/handle page-fetch,
or by name→search.

The free path only ever exposes subscriber counts to 3 significant figures (e.g.
``"6.54M subscribers"``), so ``followers_approx=True`` always on the free path.

The channel ``/about`` page embeds ``ytInitialData`` with an
``aboutChannelViewModel`` carrying the full description, external links
(redirect-wrapped), country, joined date, and ``viewCountText`` (total views).
When present it is preferred over the legacy regexes; the regexes remain as a
fallback for older page layouts. The gated "view email address" button is NOT
bypassed — only its presence is reported (``has_business_email_button``).

Optional stretch: if ``YOUTUBE_API_KEY`` is set, call Data API v3
``channels.list?part=statistics`` for exact ``subscriberCount``/``viewCount``/
``videoCount`` and set ``followers_approx=False``.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from typing import Any, Optional

from curl_cffi import requests

from .models import Candidate, ResolveResponse, SocialProfile

_IMPERSONATE = "chrome"
_TIMEOUT = 30


def _re(html: str, pattern: str) -> Optional[str]:
    m = re.search(pattern, html)
    return m.group(1) if m else None


def _parse_count(raw: str | None) -> tuple[int | None, bool]:
    """Parse a YouTube-style subscriber string into an integer and an approx flag.

    Examples::
        "6.54M subscribers" -> (6_540_000, True)
        "1,234 subscribers" -> (1234, False)
        None                 -> (None, False)
    """
    if not raw:
        return None, False
    m = re.search(r"([\d,.]+)\s*([KMB])?", raw, re.IGNORECASE)
    if not m:
        return None, False
    num = float(m.group(1).replace(",", ""))
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(
        (m.group(2) or "").upper(), 1
    )
    approx = bool(m.group(2)) or "," in m.group(1)
    return int(num * mult), approx


def _build_url(channel_ref: str) -> str:
    """Build an ``/about`` page URL from a channel ref.

    channel_ref: ``https://www.youtube.com/channel/UC...`` | ``/@handle`` | ``UC...`` id
    """
    if channel_ref.startswith("http"):
        url = channel_ref
    elif channel_ref.startswith("UC") and len(channel_ref) >= 24:
        url = f"https://www.youtube.com/channel/{channel_ref}"
    else:
        url = f"https://www.youtube.com/{channel_ref}"
    if not url.endswith("/about"):
        url = url.rstrip("/") + "/about"
    return url


_yt_prev_cache: dict[str, int] = {}


def _extract_yt_initial_data(html: str) -> dict | None:
    """Locate ``ytInitialData = {...}`` and decode the JSON object robustly."""
    decoder = json.JSONDecoder()
    idx = html.find("ytInitialData")
    while idx != -1:
        brace = html.find("{", idx)
        if brace == -1:
            break
        if brace - idx <= 40:
            try:
                data, _ = decoder.raw_decode(html[brace:])
                if isinstance(data, dict):
                    return data
            except ValueError:
                pass
        idx = html.find("ytInitialData", idx + 1)
    return None


def _find_key(obj: Any, key: str, depth: int = 0) -> Any:
    """Depth-bounded recursive search for the first occurrence of ``key``."""
    if depth > 25:
        return None
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find_key(v, key, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, key, depth + 1)
            if r is not None:
                return r
    return None


def _unwrap_redirect(url: str | None) -> str | None:
    """YouTube wraps about-page links in ``youtube.com/redirect?q=<real>``."""
    if not url:
        return url
    p = urllib.parse.urlparse(url)
    if p.netloc.endswith("youtube.com") and p.path == "/redirect":
        q = urllib.parse.parse_qs(p.query).get("q")
        if q:
            return q[0]
    return url


def _parse_about_view_model(html: str) -> dict[str, Any] | None:
    """Parse ``aboutChannelViewModel`` from the /about page's ytInitialData.

    Returns description, external links (unwrapped), country, counters and
    the business-email-button presence flag — or None on older layouts.
    """
    data = _extract_yt_initial_data(html)
    if not data:
        return None
    m = _find_key(data, "aboutChannelViewModel")
    if not isinstance(m, dict):
        return None

    links: list[dict[str, Any]] = []
    for item in m.get("links") or []:
        v = (item or {}).get("channelExternalLinkViewModel") if isinstance(item, dict) else None
        if not isinstance(v, dict):
            continue
        title = (v.get("title") or {}).get("content") if isinstance(v.get("title"), dict) else None
        display = (v.get("link") or {}).get("content") if isinstance(v.get("link"), dict) else None
        href = None
        try:
            cmd = v["link"]["commandRuns"][0]["onTap"]["innertubeCommand"]
            href = (cmd.get("urlEndpoint") or {}).get("url")
        except (KeyError, IndexError, TypeError):
            pass
        url = _unwrap_redirect(href) if href else None
        if not url and display:
            url = display if display.startswith("http") else "https://" + display
        if url:
            links.append({"title": title, "url": url})

    joined = m.get("joinedDateText")
    joined_text = joined.get("content") if isinstance(joined, dict) else joined

    def _text(val: Any) -> str | None:
        return val if isinstance(val, str) else None

    return {
        "channel_id": _text(m.get("channelId")),
        "description": _text(m.get("description")) or "",
        "country": _text(m.get("country")),
        "canonical_url": _text(m.get("canonicalChannelUrl")),
        "subscriber_count_text": _text(m.get("subscriberCountText")),
        "view_count_text": _text(m.get("viewCountText")),
        "video_count_text": _text(m.get("videoCountText")),
        "joined_date_text": _text(joined_text),
        "links": links,
        "has_business_email_button": bool(m.get("businessEmailRevealButton")),
    }


def fetch(channel_ref: str) -> SocialProfile:
    """Fetch a YouTube channel profile from its public ``/about`` page.

    Raises ``ValueError`` (mapped to HTTP 404) when the channel page returns
    non-200 or the essential fields cannot be extracted.
    """
    url = _build_url(channel_ref)
    r = requests.get(url, impersonate=_IMPERSONATE, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise ValueError(f"youtube: channel page returned HTTP {r.status_code}")

    html = r.text

    about = _parse_about_view_model(html)

    channel_id = _re(html, r'"externalId":"(UC[\w-]{22})"') or _re(
        html, r'"browseId":"(UC[\w-]{22})"'
    )
    name = _re(html, r'"title":"([^"]{1,80})","description"')
    subs_raw = _re(html, r"([\d\.]+[KM]?)\s*subscribers")
    videos_raw = _re(html, r"([\d,]+)\s*videos")
    handle = _re(html, r'"canonicalBaseUrl":"/(@[^"]+)"')
    joined = _re(html, r'"content":"Joined ([^"]+)"')
    avatar = _re(html, r'"avatar":\{"thumbnails":\[\{"url":"([^"]+)"')

    if about:
        channel_id = about.get("channel_id") or channel_id
        subs_raw = about.get("subscriber_count_text") or subs_raw
        videos_raw = about.get("video_count_text") or videos_raw
        if about.get("joined_date_text"):
            joined = re.sub(r"^Joined\s+", "", about["joined_date_text"])

    if not channel_id:
        raise ValueError("youtube: could not extract channel id from /about page")

    subscribers, subs_approx = _parse_count(subs_raw)
    videos = None
    if videos_raw:
        videos, _ = _parse_count(videos_raw)

    bio = (about.get("description") or None) if about else None
    external_links = [l["url"] for l in about["links"]] if about else []
    total_views = None
    if about and about.get("view_count_text"):
        total_views, _ = _parse_count(about["view_count_text"])

    profile_url = url.replace("/about", "") if url.endswith("/about") else url

    # 30-day growth: snapshot-only on the free path (no YouTube public
    # follower-history endpoint). Delta computed from the in-memory baseline.
    growth_30d: dict[str, Any] | None = None
    if subscribers is not None:
        prev = _yt_prev_cache.get(channel_id)
        growth_30d = {
            "source": "snapshot_only",
            "followers_current": subscribers,
            "followers_prev": prev,
            "followers_raw": subs_raw,
            "is_approximate": subs_approx,
            "videos": videos,
        }
        if prev is not None:
            delta = subscribers - prev
            growth_30d["delta_followers"] = delta
            growth_30d["delta_pct"] = round(delta / prev * 100, 2) if prev else None
            growth_30d["per_day_est"] = round(delta / 30, 1) if delta else 0
            growth_30d["source"] = "delta_from_cache"
        _yt_prev_cache[channel_id] = subscribers

    profile = SocialProfile(
        provider="youtube",
        id=channel_id,
        handle=handle or "",
        url=profile_url,
        name=name or channel_id,
        avatar_url=avatar,
        followers=subscribers,
        followers_raw=subs_raw,
        followers_approx=subs_approx,
        is_verified=None,  # not exposed on the free /about path
        bio=bio,
        category=None,
        external_links=external_links,
        stats={
            "videos": videos,
            "joined_date": joined,
            "handle_canonical": handle,
            "profile_url": profile_url,
            "country": about.get("country") if about else None,
            "total_views": total_views,
            "view_count_text": about.get("view_count_text") if about else None,
            "links": about.get("links") if about else [],
            "has_business_email_button": about.get("has_business_email_button") if about else False,
        },
        fetched_at="",
        growth_30d=growth_30d,
    )
    return profile


def resolve(query: str) -> ResolveResponse:
    """Resolve a YouTube URL/handle/id (single hit) or a name (candidates).

    - URL / ``UC...`` id / ``@handle`` → fetch the ``/about`` page → resolved.
    - Bare name → search results page → up to 6 candidates (ambiguity expected).
    """
    query = query.strip()
    if not query:
        return ResolveResponse(provider="youtube", resolved=False, candidates=[])

    # Direct reference (URL, UC id, @handle)
    if query.startswith("http") or query.startswith("UC") or query.startswith("@"):
        try:
            profile = fetch(query)
        except ValueError:
            return ResolveResponse(provider="youtube", resolved=False, candidates=[])
        return ResolveResponse(
            provider="youtube",
            resolved=True,
            id=profile.id,
            name=profile.name,
            url=profile.url or _build_url(query).replace("/about", ""),
        )

    # Name search → candidates
    search_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
    try:
        r = requests.get(search_url, impersonate=_IMPERSONATE, timeout=_TIMEOUT)
    except Exception:
        return ResolveResponse(provider="youtube", resolved=False, candidates=[])

    if r.status_code != 200:
        return ResolveResponse(provider="youtube", resolved=False, candidates=[])

    html = r.text
    seen: set[str] = set()
    candidates: list[Candidate] = []
    for m in re.finditer(r'"channelId":"(UC[\w-]{22})"', html):
        cid = m.group(1)
        if cid in seen:
            continue
        seen.add(cid)
        candidates.append(Candidate(id=cid, name="", image_url=None))
        if len(candidates) >= 6:
            break

    if not candidates:
        return ResolveResponse(provider="youtube", resolved=False, candidates=[])

    return ResolveResponse(provider="youtube", resolved=False, candidates=candidates)

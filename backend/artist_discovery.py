"""Artist discovery — find artist profile URLs from free web search (ddgs).

The email waterfall (``email_finder``) needs a starting anchor; this module
automates that front step. Two query modes:

- **generic** (``build_queries``): a niche phrase → ``site:`` scoped queries per
  platform + one boolean contact-intent query. Backward-compatible default.
- **curated** (``build_curated_queries``): a vetted, location/genre-aware library
  focused on direct social/profile anchors (Spotify, Instagram, X, SoundCloud,
  Bandcamp, Audiomack, ReverbNation, link-in-bio, YouTube, EPK/press-kit, artist
  websites, regional genre niches). For India it defaults to a broad city list
  plus state-scoped queries. Generic "artists to watch" article roundups were
  removed (they yield listicles, not scrapable profiles); publication mining
  remains available via explicit ``categories=("curated_lists",)``. These were
  live-tested against ddgs; syntax pitfalls are corrected (no ``@*`` wildcard,
  OR-between-sites split into separate queries, ``intitle:(…)`` grouped,
  EPK-builder noise excluded). ``-inurl:`` is kept for engines that honour it but
  the extractor's reserved-path filter is the real defence against posts/reels.

Reliability (verified live): individual ddgs engines (duckduckgo/google/bing/
brave) intermittently return "No results found" from a rate-limited IP — this is
a transient block, not bad syntax. ``backend="auto"`` rotates engines and
``_search`` retries on rate-limit/timeout *and* "No results found" with backoff.

Extraction recognises Spotify, IG, YT, X, FB, Bandcamp, SoundCloud, Audiomack,
ReverbNation, link-in-bio pages, artist websites and curated-list articles.
Every candidate is a *lead*, not a confirmed artist. ``enrich=True`` gathers
each lead's emails + social links (Spotify→waterfall, socials→providers,
sites/link-in-bio→crawler) for the Excel export. No API key, no login.
"""
from __future__ import annotations

import datetime as _dt
import re
import time
from typing import Any
from urllib.parse import urlparse

try:  # ddgs powers the metasearch layer; keep a clear error if it is absent.
    from ddgs import DDGS
    from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
except ModuleNotFoundError:  # pragma: no cover - dependency guard

    class DDGSException(Exception):
        """Stand-in so ``except`` clauses stay valid without ``ddgs``."""

    class RatelimitException(DDGSException):
        """Stand-in so ``except`` clauses stay valid without ``ddgs``."""

    class TimeoutException(DDGSException):
        """Stand-in so ``except`` clauses stay valid without ``ddgs``."""

    class DDGS:  # type: ignore[no-redef]
        """Fail loudly at use time with an actionable install hint."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError(
                "The 'ddgs' search package is missing from this Python environment. "
                "Install the project requirements (pip install -r requirements.txt) "
                "or run the app with the project virtualenv: "
                r".venv\Scripts\python -m uvicorn backend.app:app"
            )

from . import scrape_history, social_resolver
from .email_extractor import extract_from_text, make_hit, merge_hits

# YouTube channel URL forms (watch pages deliberately do not match).
_YT_CHANNEL_RE = re.compile(
    r"youtube\.com/(?:channel/([A-Za-z0-9_-]{6,})|@([A-Za-z0-9_.\-]{3,30})"
    r"|c/([A-Za-z0-9_.\-]{3,30})|user/([A-Za-z0-9_.\-]{3,30}))"
)

# New-platform profile URL forms.
_BANDCAMP_SUB_RE = re.compile(r"https?://([a-z0-9-]+)\.bandcamp\.com", re.IGNORECASE)
_BANDCAMP_PATH_RE = re.compile(r"bandcamp\.com/([a-z0-9-]+)", re.IGNORECASE)
_SOUNDCLOUD_RE = re.compile(r"soundcloud\.com/([A-Za-z0-9_-]+)", re.IGNORECASE)
_AUDIOMACK_RE = re.compile(r"audiomack\.com/([A-Za-z0-9_-]+)", re.IGNORECASE)
_REVERBNATION_RE = re.compile(r"reverbnation\.com/([A-Za-z0-9_-]+)", re.IGNORECASE)
_LINKINBIO_RE = re.compile(
    r"(linktr\.ee|beacons\.ai|bio\.link|lnk\.to|ffm\.to|hyperfollow\.com|campsite\.bio"
    r"|tap\.bio|solo\.to|about\.me|flowcode\.com|snipfeed\.com|bio\.site|hoo\.be"
    r"|allmylinks\.com|direct\.me|heylink\.me|msha\.ke|linkin\.bio"
    r"|ko-fi\.com|beatstars\.com)/([A-Za-z0-9_.\-]+)",
    re.IGNORECASE,
)

# Reserved path segments / subdomains that are NOT artist profiles.
_RESERVED = {
    "instagram": {"p", "reel", "reels", "stories", "explore", "accounts", "about",
                  "developer", "legal", "privacy", "press", "api", "directory"},
    "twitter": {"home", "search", "explore", "notifications", "messages", "i",
                "intent", "share", "hashtag", "settings", "login", "signup", "about"},
    "facebook": {"pages", "groups", "events", "watch", "marketplace", "gaming",
                 "photo", "video", "story.php", "profile.php", "people", "sharer",
                 "dialog", "login", "help", "policies", "privacy", "legal", "terms",
                 "business", "ads", "careers", "developers"},
    "bandcamp": {"www", "daily", "bandcamp", "support", "help", "blog", "m", "api",
                 "music", "tag", "search", "discover", "about", "jobs", "press",
                 "artists", "home", "account", "login", "signup", "feed", "campfire"},
    "soundcloud": {"sets", "tracks", "popular", "search", "discover", "pages", "tags",
                   "you", "stream", "upload", "charts", "stations", "albums", "playlists",
                   "reposts", "likes", "following", "followers", "messages", "settings",
                   "login", "signup", "pro", "go", "mobile", "apps", "jobs", "press",
                   "terms", "privacy", "blog", "help", "faq", "explore"},
    "audiomack": {"search", "browse", "charts", "playlists", "album", "song", "download",
                  "music", "videos", "discover", "trending", "genres", "moods", "feed",
                  "login", "signup", "settings", "help", "about", "press", "terms",
                  "privacy", "blog", "api", "embed", "user", "users", "playlist"},
    "reverbnation": {"search", "browse", "music", "videos", "gigs", "blog", "login",
                     "signup", "help", "about", "press", "terms", "privacy", "discover",
                     "charts", "genres", "locations", "user", "users", "page", "pages"},
    "linkinbio": {"i", "app-pages", "account", "login", "signup", "pricing", "blog",
                  "help", "discover", "explore", "about", "terms", "privacy", "press",
                  "api", "app", "apps", "download", "features", "templates", "careers",
                  "contact", "support", "legal", "security", "status", "demo", "home",
                  "s", "shop", "gallery", "posts", "marketplace", "tracks", "sounds",
                  "services", "beats", "search", "categories"},
}

# Hosts that are never an artist's own site (for website/curated leads).
_WEBSITE_SKIP_HOSTS = {
    "wikipedia.org", "wikidata.org", "imdb.com", "genius.com", "pinterest.com",
    "amazon.com", "apple.com", "google.com", "youtube.com", "facebook.com",
    "instagram.com", "twitter.com", "x.com", "spotify.com", "bandcamp.com",
    "soundcloud.com", "linkedin.com", "tiktok.com", "epkbuilder.com", "bookedkit.com",
    "indiemusicindia.com", "artistbooking.live", "homegrown.co.in", "rollingstone.in",
}

_DEFAULT_PLATFORMS = ("spotify", "instagram", "youtube", "twitter", "facebook")
# Social/profile anchors only — article roundups ("artists to watch" listicles)
# were dropped: they yield no scrapable profile. ``curated_lists`` remains
# available for explicit use (publication pages that mine artist social links)
# but is no longer part of the default batch rotation.
_CURATED_CATEGORIES = (
    "bandcamp", "soundcloud", "audiomack", "reverbnation", "linkinbio",
    "instagram", "twitter", "youtube", "spotify", "epk", "websites", "genre_regional",
)
# Platforms a category is allowed to produce. Keeps a selection honest: tick
# Spotify only and no Instagram / Bandcamp lead sneaks into the sheet.
CATEGORY_PLATFORMS: dict[str, frozenset[str]] = {
    "spotify": frozenset({"spotify"}),
    "instagram": frozenset({"instagram"}),
    "twitter": frozenset({"twitter"}),
    "youtube": frozenset({"youtube"}),
    "bandcamp": frozenset({"bandcamp"}),
    "soundcloud": frozenset({"soundcloud"}),
    "facebook": frozenset({"facebook"}),
    "audiomack": frozenset({"audiomack"}),
    "reverbnation": frozenset({"reverbnation"}),
    "linkinbio": frozenset({"linkinbio"}),
    "epk": frozenset({"website"}),
    "websites": frozenset({"website"}),
    "genre_regional": frozenset({"instagram", "bandcamp", "soundcloud"}),
    "curated_lists": frozenset({"curated_list"}),
}


def allowed_platforms(categories: Any) -> set[str] | None:
    """Platforms implied by a category selection (``None`` = no restriction)."""
    if not categories:
        return None
    allowed: set[str] = set()
    for cat in categories:
        allowed |= CATEGORY_PLATFORMS.get(cat, frozenset())
    return allowed or None

# Default geographic coverage for India when no explicit cities are passed —
# major indie scenes + Northeast hubs, used to broaden city-scoped queries.
_INDIA_CITIES = (
    "Mumbai", "Delhi", "Bangalore", "Pune", "Chennai", "Kolkata", "Hyderabad",
    "Goa", "Kochi", "Jaipur", "Chandigarh", "Ahmedabad", "Guwahati", "Shillong",
)
_INDIA_STATES = (
    "Maharashtra", "Karnataka", "Tamil Nadu", "Kerala", "West Bengal", "Telangana",
    "Gujarat", "Rajasthan", "Punjab", "Haryana", "Uttar Pradesh", "Madhya Pradesh",
    "Assam", "Meghalaya", "Nagaland", "Manipur", "Goa", "Odisha", "Bihar", "Jharkhand",
)
# Email-rich anchors first; curated lists last (mine for names, not a single artist).
_PLATFORM_ORDER = (
    "spotify", "linkinbio", "bandcamp", "website", "soundcloud", "instagram",
    "youtube", "twitter", "facebook", "audiomack", "reverbnation", "curated_list",
)
_QUERY_DELAY = 1.5      # polite spacing between searches (engines rate-limit hard)
_MAX_RETRIES = 2        # retries on rate-limit/timeout/no-results, growing backoff
# Batch scraping: large enrichment runs scrape fewer pages per artist and pause
# between artists so 50-at-once stays under target-site / engine rate limits.
_BATCH_THRESHOLD = 10   # above this many enrichments, switch to the polite budget
_BATCH_PAGE_CAP = 6     # max crawl pages per artist in a large batch
_BATCH_DELAY = 1.0      # seconds between artists in a large batch

# Round-variant pools: adjacent genres / intent phrases / niche groups rotated
# per round so repeat rounds search genuinely different queries (fresh artists).
_VARIANT_GENRES = ("bedroom pop", "indie folk", "lo-fi", "desi hip hop", "indie rock",
                   "dream pop", "synth pop", "alt pop", "indie electronic", "folk fusion",
                   "sufi indie", "indie pop")
_VARIANT_INTENTS = ("new single", "debut EP", "out now", "unsigned",
                    "independent artist", "live session", "original music", "bookings")
_VARIANT_NICHES = (
    ("indie folk", "bedroom pop", "lo-fi", "desi hip hop"),
    ("dream pop", "synth pop", "alt pop", "indie rock"),
    ("indie electronic", "folk fusion", "sufi indie", "ghazal"),
    ("bedroom pop", "indie pop", "lo-fi", "indie folk"),
    ("desi hip hop", "punjabi rap", "indie rock", "dream pop"),
)


# ---------------------------------------------------------------------------
# Query builders
# ---------------------------------------------------------------------------

def build_queries(niche: str, platforms: tuple[str, ...] = _DEFAULT_PLATFORMS,
                  extra_terms: list[str] | None = None) -> list[dict[str, str]]:
    """Generic mode: site-scoped + boolean contact-intent queries for a niche.

    Returns ``[{"platform", "query"}]`` (platform ``"web"`` for the general
    boolean query whose results are scanned for every platform).
    """
    terms = " ".join([niche.strip(), *(extra_terms or [])]).strip()
    queries: list[dict[str, str]] = []
    if "spotify" in platforms:
        queries.append({"platform": "spotify", "query": f"site:open.spotify.com/artist {terms}"})
    if "instagram" in platforms:
        queries.append({"platform": "instagram", "query": f"site:instagram.com {terms} (booking OR contact OR mgmt)"})
    if "youtube" in platforms:
        queries.append({"platform": "youtube", "query": f"site:youtube.com {terms} (booking OR contact OR official)"})
    if "twitter" in platforms:
        queries.append({"platform": "twitter", "query": f"site:x.com {terms} (booking OR contact OR musician)"})
    if "facebook" in platforms:
        queries.append({"platform": "facebook", "query": f"site:facebook.com {terms} (musician OR band OR artist)"})
    queries.append({"platform": "web", "query": f'{terms} artist ("booking email" OR "contact" OR "management")'})
    return queries


def _or_group(terms: list[str]) -> str:
    return "(" + " OR ".join(f'"{t}"' for t in terms) + ")"


def build_curated_queries(
    *,
    location: str = "India",
    cities: list[str] | None = None,
    genres: list[str] | None = None,
    negatives: list[str] | None = None,
    categories: tuple[str, ...] | None = None,
    year: int | None = None,
    variant: int = 0,
) -> list[dict[str, str]]:
    """Vetted location/genre-aware query library (live-tested against ddgs).

    Returns ``[{"category", "platform", "query"}]``. ``platform`` is a hint; the
    extractor scans every result for all recognised profile types regardless.

    ``variant`` rotates the query surface for repeat rounds: the genre rotation
    advances and a rolling window of cities is searched, so successive rounds
    surface fresh artists instead of re-fetching the same anchors. ``variant=0``
    is the original library (unchanged).
    """
    location = location.strip() or "India"
    is_india = location.casefold() == "india"
    cities = [c.strip() for c in (cities or []) if c.strip()]
    if is_india and not cities:
        cities = list(_INDIA_CITIES)
    genres = [g.strip() for g in (genres or []) if g.strip()] or ["indie folk", "bedroom pop", "lo-fi"]
    # Per-round diversification: rotate an adjacent genre, an intent phrase and a
    # niche OR-group so EVERY query changes between rounds (a single genre / few
    # cities would otherwise re-fetch the same anchors and history would skip them).
    variant_intent = None
    variant_niche = ("indie folk", "bedroom pop", "lo-fi", "desi hip hop")
    if variant > 0:
        genres = genres + [_VARIANT_GENRES[variant % len(_VARIANT_GENRES)]]
        variant_intent = _VARIANT_INTENTS[variant % len(_VARIANT_INTENTS)]
        variant_niche = _VARIANT_NICHES[variant % len(_VARIANT_NICHES)]
        if cities and len(cities) > 1:
            n = len(cities)
            size = max(1, (n + 1) // 2)
            start = (variant * size) % n
            cities = [cities[(start + i) % n] for i in range(size)]
    negatives = ["playback", "Bollywood", "T-Series", "Zee Music"] if negatives is None else negatives
    cats = categories or _CURATED_CATEGORIES
    year = year or _dt.date.today().year

    neg = " ".join(f'-"{n}"' for n in negatives)
    genre_or = _or_group(genres)
    niche_or = _or_group(variant_niche)
    intent_suffix = f' "{variant_intent}"' if variant_intent else ""
    ig_genre = f" {genre_or}" if variant > 0 else ""
    loc = f'"{location}"'
    city_or = _or_group([f"{c}, {location}" for c in cities]) if cities else loc
    city_short = _or_group(cities) if cities else loc
    state_or = _or_group(_INDIA_STATES) if is_india else loc

    Q: list[dict[str, str]] = []

    def add(category: str, platform: str, query: str) -> None:
        if category in cats:
            Q.append({"category": category, "platform": platform, "query": query})

    # Bandcamp — strongest location matching; pages show location + contact email.
    add("bandcamp", "bandcamp", f"site:bandcamp.com {loc} {genre_or}")
    add("bandcamp", "bandcamp", f'site:bandcamp.com {loc} ("independent artist" OR "unsigned")')
    add("bandcamp", "bandcamp", f"site:bandcamp.com {city_or} band")
    add("bandcamp", "bandcamp", f'site:bandcamp.com {city_short} ("singer-songwriter" OR "rapper" OR "producer")')
    add("bandcamp", "bandcamp", f'site:bandcamp.com {city_short} "debut EP"')
    add("bandcamp", "bandcamp", f'site:bandcamp.com {loc} ("indie" OR "alternative" OR "electronic") original')
    # SoundCloud — independent/unsigned + rapper/producer intent, city-scoped.
    add("soundcloud", "soundcloud", f'site:soundcloud.com {loc} ("independent artist" OR "unsigned") original')
    add("soundcloud", "soundcloud", f'site:soundcloud.com {city_short} ("bookings" OR "booking") original')
    add("soundcloud", "soundcloud", f'site:soundcloud.com {city_short} ("rapper" OR "producer" OR "singer-songwriter")')
    add("soundcloud", "soundcloud", f'site:soundcloud.com {loc} ("indie" OR "lo-fi" OR "electronic") original')
    # Audiomack / ReverbNation — independent intent, city-scoped.
    add("audiomack", "audiomack", f'site:audiomack.com {loc} ("independent" OR "indie") -"mixtape download"')
    add("audiomack", "audiomack", f'site:audiomack.com {city_short} ("rapper" OR "singer" OR "producer")')
    add("reverbnation", "reverbnation", f'site:reverbnation.com {loc} ("singer-songwriter" OR "band")')
    add("reverbnation", "reverbnation", f'site:reverbnation.com {city_short} ("indie" OR "original")')
    # Link-in-bio — aggregates every platform + often an email. Many hosts/keywords.
    add("linkinbio", "linkinbio", f'site:linktr.ee ("singer-songwriter" OR "independent artist") {loc} "new single"')
    add("linkinbio", "linkinbio", f'site:linktr.ee ("music producer" OR "beatmaker" OR "rapper") {city_short}')
    add("linkinbio", "linkinbio", f'site:linktr.ee ("band" OR "musician") {city_short} ("bookings" OR "contact")')
    add("linkinbio", "linkinbio", f'site:beacons.ai ("singer" OR "musician" OR "rapper") {loc} "out now"')
    add("linkinbio", "linkinbio", f'site:bio.link ("singer" OR "musician" OR "producer") {loc}')
    add("linkinbio", "linkinbio", f'site:campsite.bio ("musician" OR "band") {loc}')
    add("linkinbio", "linkinbio", f'site:solo.to ("musician" OR "singer" OR "producer") {loc}')
    add("linkinbio", "linkinbio", f'site:heylink.me ("musician" OR "singer" OR "band") {city_short}')
    add("linkinbio", "linkinbio", f'site:ko-fi.com ("musician" OR "independent artist" OR "singer-songwriter") {loc}')
    add("linkinbio", "linkinbio", f'site:beatstars.com ("producer" OR "beatmaker") {city_short} ("indie" OR "independent")')
    # Instagram — profile intent; -inurl kept for google, extractor post-filters posts/reels.
    add("instagram", "instagram", f'site:instagram.com "singer-songwriter" {city_short} "out now" -inurl:/p/ -inurl:/reel/')
    add("instagram", "instagram", f'site:instagram.com "original music" {city_short}{ig_genre} -inurl:/p/ -inurl:/reel/ -inurl:/explore/')
    add("instagram", "instagram", f'site:instagram.com "indie band" {loc} "bookings" -inurl:/p/ -inurl:/reel/')
    add("instagram", "instagram", f'site:instagram.com ("rapper" OR "music producer") {city_short} "original"{intent_suffix} -inurl:/p/ -inurl:/reel/')
    add("instagram", "instagram", f'site:instagram.com ("singer" OR "musician") {city_short} ("booking" OR "mgmt" OR "contact") -inurl:/p/ -inurl:/reel/')
    add("instagram", "instagram", f'site:instagram.com "independent artist" {loc} "new single"{intent_suffix} -inurl:/p/ -inurl:/reel/')
    # Twitter/X — profile intent (bio often carries a booking email or link-in-bio).
    add("twitter", "twitter", f'site:x.com ("singer-songwriter" OR "indie artist") {loc} ("bookings" OR "mgmt")')
    add("twitter", "twitter", f'site:x.com ("music producer" OR "band") {city_short} "original music"')
    add("twitter", "twitter", f'site:twitter.com ("independent artist" OR "singer") {loc} "new single"')
    add("twitter", "twitter", f'site:x.com ("rapper" OR "singer") {city_short} ("bookings" OR "contact")')
    add("twitter", "twitter", f'site:x.com "indie" {city_short} ("out now" OR "new single")')
    # YouTube — no @* wildcard (unsupported); channel/@ URLs kept by extractor.
    add("youtube", "youtube", f'site:youtube.com "official music video" "independent" {loc} original {neg}')
    add("youtube", "youtube", f'site:youtube.com "original songs" {city_short} independent')
    add("youtube", "youtube", f'site:youtube.com ("indie" OR "singer-songwriter") {city_short} "official video"')
    add("youtube", "youtube", f'site:youtube.com "original" ("rapper" OR "producer") {city_short} {neg}')
    # Spotify — clean artist anchors. The free Bing backend returns only ~7
    # results per query, so a spotify-only run needs a broad surface (location +
    # per-city) to surface enough fresh profiles to reach the target instead of
    # re-fetching the same handful of anchors history already holds. Per-city
    # queries carry the country anchor so foreign acts don't leak in; marketing
    # intent phrases ("new single", "bookings") are avoided — they don't appear
    # on Spotify artist pages and only yield empty, rate-limited queries.
    add("spotify", "spotify", f"site:open.spotify.com/artist {loc} {genre_or}")
    add("spotify", "spotify", f'site:open.spotify.com/artist {loc} ("indie" OR "singer-songwriter"){intent_suffix}')
    add("spotify", "spotify", f'site:open.spotify.com/artist {city_short} ("rapper" OR "producer" OR "band")')
    add("spotify", "spotify", f"site:open.spotify.com/artist {loc} {niche_or}")
    for c in cities:
        add("spotify", "spotify", f'site:open.spotify.com/artist "{c}" {genre_or}')
        add("spotify", "spotify", f'site:open.spotify.com/artist "{c}" {niche_or}')
    # EPK / press kit — grouped intitle + exclude EPK-builder tools.
    add("epk", "website", f'intitle:("EPK" OR "press kit") musician {loc} ("bookings" OR "management") -builder -template -generator')
    add("epk", "website", f'("EPK" OR "press kit") ("singer-songwriter" OR "band") {loc} "bookings" -builder -template')
    # Artist websites / .in domains.
    add("websites", "website", f'intitle:"official website" ("singer-songwriter" OR "band") {loc} {neg}')
    add("websites", "website", f'site:.in ("band" OR "musician") "upcoming gigs" "originals"')
    add("websites", "website", f'("official website" OR "official site") ("indie" OR "independent") musician {loc} "contact"')
    # Genre & regional niches — social-scoped (no article roundups), wider geography.
    add("genre_regional", "instagram", f'("Sufi" OR "ghazal" OR "folk fusion") "independent artist" {loc} site:instagram.com')
    add("genre_regional", "bandcamp", f'("desi hip hop" OR "{location} hip-hop") rapper site:bandcamp.com')
    add("genre_regional", "soundcloud", f'("desi hip hop" OR "{location} hip-hop") rapper site:soundcloud.com')
    add("genre_regional", "soundcloud", f'("desi hip hop" OR "punjabi rap" OR "malayalam rap") {city_short} site:soundcloud.com')
    if is_india:
        add("genre_regional", "bandcamp", '("Shillong" OR "Guwahati" OR "Kohima" OR "Imphal" OR "Aizawl" OR "Dimapur") "indie" band site:bandcamp.com')
        add("genre_regional", "instagram", '("Shillong" OR "Guwahati" OR "Kohima" OR "Imphal" OR "Aizawl") "indie" band site:instagram.com')
        add("genre_regional", "instagram", '("Tamil" OR "Malayalam" OR "Bengali" OR "Marathi" OR "Punjabi") "indie" ("singer-songwriter" OR "band") site:instagram.com')
        add("genre_regional", "soundcloud", f'{state_or} ("indie" OR "rapper" OR "singer-songwriter") site:soundcloud.com')
        add("genre_regional", "bandcamp", f'{state_or} ("indie" OR "folk" OR "electronic") site:bandcamp.com')
    # Optional publication mining (explicit --category curated_lists only): these
    # pages list artists with profile links. Generic "artists to watch" article
    # roundups were removed — they return listicles with no scrapable profile.
    add("curated_lists", "curated_list", f'site:homegrown.co.in ("independent artist" OR "indie band") "debut" {year}')
    if is_india:
        add("curated_lists", "curated_list", f'site:rollingstone.in ("indie" OR "independent") "debut" {year}')
    return Q


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _clean_name(title: str) -> str:
    """Strip search-result suffixes like ' | Spotify' / ' - YouTube' and
    music-page wrappers like 'Listen to <Artist> Songs'."""
    name = re.split(r"\s*[|–—-]\s*", title)[0].strip()
    name = re.sub(r"^listen to\s+", "", name, flags=re.IGNORECASE).strip()
    name = re.sub(r"\s+songs?$", "", name, flags=re.IGNORECASE).strip()
    return name or title.strip()


_ID_PLATFORMS = {"spotify", "youtube"}
_HANDLE_PLATFORMS = {"instagram", "twitter", "facebook", "bandcamp", "soundcloud",
                     "audiomack", "reverbnation", "linkinbio"}


def _candidate(platform: str, key: str | None, url: str, title: str, body: str, query: str) -> dict[str, Any]:
    return {
        "platform": platform,
        "id": key if platform in _ID_PLATFORMS else None,
        "handle": key if platform in _HANDLE_PLATFORMS else None,
        "url": url,
        "name": _clean_name(title),
        "snippet": (body or "").strip(),
        "matched_query": query,
    }


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _extract_from_url(url: str, title: str, body: str, query: str,
                      category: str | None = None) -> list[dict[str, Any]]:
    """Pull every recognisable artist profile reference out of one result URL."""
    out: list[dict[str, Any]] = []
    m = social_resolver._SPOTIFY_URL_RE.search(url)
    if m:
        aid = m.group(1)
        out.append(_candidate("spotify", aid, f"https://open.spotify.com/artist/{aid}", title, body, query))
    for platform in ("instagram", "twitter", "facebook"):
        h = social_resolver._extract_handle(url, platform)
        if h and h.lower() not in _RESERVED[platform]:
            canonical = {
                "instagram": f"https://www.instagram.com/{h}/",
                "twitter": f"https://x.com/{h}",
                "facebook": f"https://www.facebook.com/{h}",
            }[platform]
            out.append(_candidate(platform, h, canonical, title, body, query))
    ym = _YT_CHANNEL_RE.search(url)
    if ym:
        channel_id, at_handle, c_name, user_name = ym.groups()
        if channel_id:
            out.append(_candidate("youtube", channel_id, f"https://www.youtube.com/channel/{channel_id}", title, body, query))
        else:
            handle = at_handle or c_name or user_name
            cand = _candidate("youtube", handle, f"https://www.youtube.com/@{handle}", title, body, query)
            cand["id"], cand["handle"] = None, handle
            out.append(cand)

    # Bandcamp: artist subdomain (primary) or bandcamp.com/<artist> path.
    bm = _BANDCAMP_SUB_RE.search(url)
    if bm and bm.group(1).lower() not in _RESERVED["bandcamp"]:
        sub = bm.group(1).lower()
        out.append(_candidate("bandcamp", sub, f"https://{sub}.bandcamp.com", title, body, query))
    else:
        bp = _BANDCAMP_PATH_RE.search(url)
        if bp and bp.group(1).lower() not in _RESERVED["bandcamp"] and _host(url) == "bandcamp.com":
            name = bp.group(1).lower()
            out.append(_candidate("bandcamp", name, f"https://{name}.bandcamp.com", title, body, query))

    for platform, rx in (("soundcloud", _SOUNDCLOUD_RE), ("audiomack", _AUDIOMACK_RE), ("reverbnation", _REVERBNATION_RE)):
        sm = rx.search(url)
        if sm and sm.group(1).lower() not in _RESERVED[platform]:
            h = sm.group(1)
            canonical = {
                "soundcloud": f"https://soundcloud.com/{h}",
                "audiomack": f"https://audiomack.com/{h}",
                "reverbnation": f"https://www.reverbnation.com/{h}",
            }[platform]
            out.append(_candidate(platform, h, canonical, title, body, query))

    lm = _LINKINBIO_RE.search(url)
    if lm and lm.group(2).lower() not in _RESERVED["linkinbio"]:
        host, handle = lm.group(1).lower(), lm.group(2)
        out.append(_candidate("linkinbio", f"{host}/{handle}", f"https://{host}/{handle}", title, body, query))

    # Website / curated-list leads only from relevant curated categories.
    host = _host(url)
    known = any(p in url for p in ("open.spotify.com", "instagram.com", "youtube.com", "twitter.com",
                                   "x.com", "facebook.com", "bandcamp.com", "soundcloud.com",
                                   "audiomack.com", "reverbnation.com")) or bool(lm)
    if not known and host:
        if category in ("epk", "websites"):
            # Skip reference/infrastructure hosts — never an artist's own site.
            if not any(host == s or host.endswith("." + s) for s in _WEBSITE_SKIP_HOSTS):
                out.append(_candidate("website", None, url, title, body, query))
        elif category == "curated_lists":
            # Publications (homegrown, rollingstone) are valid list sources to mine.
            out.append(_candidate("curated_list", None, url, title, body, query))
    return out


# ---------------------------------------------------------------------------
# Search (resilient)
# ---------------------------------------------------------------------------

def _search(ddgs: DDGS, query: str, max_results: int, backend: str = "bing",
            region: str = "in-en") -> list[dict[str, Any]]:
    """One search with backoff retry on rate-limit/timeout/transient no-results.

    "No results found" is frequently a transient engine block (verified live),
    so it is retried; if it persists after retries the query is treated as
    genuinely empty (returns []). Other errors raise immediately.

    Bing is the primary backend: live-probed to return genuine location-matched
    artist profiles where the DuckDuckGo-HTML endpoint times out / drifts off
    region. ``region`` biases results to the target country (in-en for India).
    """
    last_exc: Exception | None = None
    no_results = False
    for attempt in range(_MAX_RETRIES + 1):
        try:
            return ddgs.text(query, max_results=max_results, backend=backend, region=region)
        except (RatelimitException, TimeoutException) as exc:
            last_exc, no_results = exc, False
        except DDGSException as exc:
            msg = str(exc).lower()
            if "no results" in msg:
                last_exc, no_results = exc, True
            elif any(t in msg for t in ("ratelimit", "rate limit", "202", "403", "too many")):
                last_exc, no_results = exc, False
            else:
                raise
        if attempt < _MAX_RETRIES:
            time.sleep(2.0 * (attempt + 1))
    if no_results:
        return []
    raise last_exc if last_exc else RuntimeError("search failed")


# ---------------------------------------------------------------------------
# Enrichment (emails + social links per lead)
# ---------------------------------------------------------------------------

def _social_url(platform: str, handle: str) -> str:
    return {
        "instagram": f"https://www.instagram.com/{handle}/",
        "facebook": f"https://www.facebook.com/{handle}",
        "twitter": f"https://x.com/{handle}",
        "youtube": f"https://www.youtube.com/@{handle.lstrip('@')}",
    }.get(platform, handle)


def _emails_from_links(links: list[str], source: str) -> list[dict[str, Any]]:
    from .email_extractor import EMAIL_RE
    hits = []
    for link in links:
        m = EMAIL_RE.search(link)
        if m:
            h = make_hit(m.group(0), source, url=link, context="link")
            if h:
                hits.append(h)
    return hits


def _enrich_candidate(cand: dict[str, Any], max_web_pages: int = 4, event: Any = None) -> dict[str, Any]:
    """Gather emails + social links + name + location for one lead (best-effort)."""
    platform = cand["platform"]
    socials: list[str] = []
    hits: list[dict[str, Any]] = []
    location: str | None = None
    name: str | None = None
    bio: str | None = None
    stats: dict[str, Any] = {}
    genres: list[str] = []
    emails_result: dict[str, Any] | None = None

    def add_socials(links: list[str]) -> None:
        for l in links:
            if l and l not in socials:
                socials.append(l)

    if platform == "spotify":
        from . import email_finder
        res = email_finder.find_artist_emails(cand["url"], max_web_pages=max_web_pages, event=event)
        emails_result = res
        if event:
            event({"type": "fetch", "url": cand["url"], "status": "spotify-waterfall",
                   "emails": len(res.get("emails") or []), "platform": "spotify",
                   "title": (res.get("anchor") or {}).get("name") or cand.get("name") or "",
                   "description": ((res.get("anchor") or {}).get("biography") or "")[:300]})
        anchor = res.get("anchor") or {}
        name = anchor.get("name")
        bio = anchor.get("biography") or None
        stats = {k: anchor.get(k) for k in ("monthly_listeners", "followers", "world_rank") if anchor.get(k) is not None}
        genres = list(cand.get("genres") or [])
        hits = list(res.get("emails") or [])  # already merged
        for plat, st in (res.get("sources_checked") or {}).items():
            h = st.get("handle")
            if h and plat in ("instagram", "facebook", "twitter", "youtube"):
                add_socials([_social_url(plat, h)])
    elif platform in ("instagram", "twitter", "facebook", "youtube"):
        from . import facebook_provider, instagram_provider, twitter_provider, youtube_provider
        key = cand.get("handle") or cand.get("id")
        if event:
            event({"type": "navigate", "url": cand["url"], "platform": platform, "status": "loading"})
        if platform == "instagram":
            prof = instagram_provider.fetch(key)
            hits = extract_from_text(prof.bio, "instagram_bio", url=prof.url) + _emails_from_links(prof.external_links, "instagram_bio")
            add_socials(prof.external_links)
            name = prof.name
            bio = prof.bio or None
        elif platform == "twitter":
            prof = twitter_provider.fetch(key)
            hits = extract_from_text(prof.bio, "twitter_bio", url=prof.url) + _emails_from_links(prof.external_links, "twitter_bio")
            add_socials(prof.external_links)
            location = prof.stats.get("location") or None
            name = prof.name
            bio = prof.bio or None
        elif platform == "facebook":
            prof = facebook_provider.fetch(key)
            pe = (prof.raw or {}).get("page_email")
            if pe:
                h = make_hit(str(pe), "facebook_page_email", url=prof.url, context="page_email")
                if h:
                    hits.append(h)
            hits += extract_from_text(prof.bio, "facebook_about", url=prof.url)
            hits += extract_from_text((prof.raw or {}).get("page_about"), "facebook_about", url=prof.url)
            add_socials([(prof.raw or {}).get("page_website")])
            name = prof.name
            bio = prof.bio or (prof.raw or {}).get("page_about") or None
        else:  # youtube
            prof = youtube_provider.fetch(key)
            hits = extract_from_text(prof.bio, "youtube_description", url=prof.url) + _emails_from_links(prof.external_links, "youtube_description")
            add_socials(prof.external_links)
            name = prof.name
            bio = prof.bio or None
        add_socials([cand["url"]])
        if event:
            event({"type": "fetch", "url": prof.url, "status": "ok", "platform": platform,
                   "emails": len(hits), "title": name or cand.get("name") or "",
                   "description": (bio or "")[:300],
                   "image": getattr(prof, "avatar_url", "") or ""})
    elif platform in ("bandcamp", "soundcloud", "audiomack", "reverbnation", "linkinbio", "website"):
        from . import web_crawler
        crawl = web_crawler.crawl_for_emails([cand["url"]], max_pages=max_web_pages, event=event)
        hits = list(crawl.get("hits") or [])
        add_socials(crawl.get("social_links") or [])
        add_socials([cand["url"]])
    elif platform == "curated_list":
        # Mine the article for outbound social/profile links only (no email crawl
        # — publication addresses are junk). Names come from the links themselves.
        from . import web_crawler
        from curl_cffi import requests as cffi_requests
        if event:
            event({"type": "navigate", "url": cand["url"], "platform": "curated_list", "status": "loading"})
        try:
            r = cffi_requests.get(cand["url"], impersonate="chrome", timeout=15)
            if r.status_code == 200:
                from .email_extractor import extract_links
                for link in extract_links(r.text, cand["url"]):
                    if web_crawler._is_social(link) and urlparse(link).path.strip("/"):
                        add_socials([link])
                if event:
                    event({"type": "fetch", "url": cand["url"], "status": "ok",
                           "platform": "curated_list", "code": r.status_code,
                           "title": cand.get("name") or "", "emails": 0})
            elif event:
                event({"type": "fetch", "url": cand["url"], "status": f"http {r.status_code}",
                       "platform": "curated_list", "code": r.status_code})
        except Exception as exc:  # noqa: BLE001
            if event:
                event({"type": "fetch", "url": cand["url"], "status": f"error: {exc}",
                       "platform": "curated_list"})

    return {
        "name": name or cand.get("name"),
        "socials": socials[:25],
        "emails": merge_hits(hits) if platform != "spotify" else hits,
        "location": location,
        "bio": bio,
        "monthly_listeners": stats.get("monthly_listeners"),
        "world_rank": stats.get("world_rank"),
        "genres": genres or list(cand.get("genres") or []),
        "emails_result": emails_result,
    }


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _enrich_compat(cand: dict[str, Any], max_web_pages: int, event: Any = None) -> dict[str, Any]:
    """Call the enricher with the live hook when it accepts one (test doubles may not)."""
    try:
        return _enrich_candidate(cand, max_web_pages=max_web_pages, event=event)
    except TypeError as exc:
        if "event" not in str(exc).lower():
            raise
        return _enrich_candidate(cand, max_web_pages=max_web_pages)


def _emit_artist_event(event: Any, c: dict[str, Any]) -> None:
    """Emit a live ``artist`` event (grid row + emails + tier + full candidate)."""
    if not event:
        return
    from .export_excel import build_export_rows
    enr = c.get("enrichment") or {}
    row = build_export_rows({"candidates": [c]})[0]
    event({"type": "artist", "row": row,
           "emails": [e.get("email") for e in enr.get("emails") or []],
           "email_details": enr.get("emails") or [],
           "tier": enr.get("tier"), "candidate": c})


def discover_artists(
    niche: str,
    *,
    platforms: tuple[str, ...] = _DEFAULT_PLATFORMS,
    extra_terms: list[str] | None = None,
    max_per_query: int = 10,
    region: str = "in-en",
    with_emails: bool = False,
    max_email_artists: int = 3,
    max_web_pages: int = 8,
    curated: bool = False,
    location: str | None = None,
    cities: list[str] | None = None,
    genres: list[str] | None = None,
    negatives: list[str] | None = None,
    categories: tuple[str, ...] | None = None,
    year: int | None = None,
    enrich: bool = False,
    max_enrich: int = 5,
    skip_scraped: bool = False,
    history_path: str | None = None,
    enrich_delay: float | None = None,
    max_listeners: int | None = None,
    event: Any = None,
    variant: int = 0,
) -> dict[str, Any]:
    """Discover artist profile URLs via free web search; optionally enrich.

    Generic mode (default) uses ``niche`` + ``platforms``. Curated mode
    (``curated=True`` or ``location`` given) uses the vetted location/genre
    library; ``niche`` seeds ``genres`` when none are supplied.

    ``with_emails`` enriches the top Spotify candidates via the waterfall.
    ``enrich`` enriches the top ``max_enrich`` leads across all platforms
    (emails + social links) for the Excel export. Large batches automatically
    scrape fewer pages per artist and pause between artists (rate-limit care).

    ``skip_scraped`` enables the persistent history filter: previously-scraped
    leads are dropped before enrichment and newly-enriched artists are recorded
    to ``history_path`` (default ``data/scrape_history.json``) so re-runs surface
    fresh artists.
    """
    niche = niche.strip()
    use_curated = curated or bool(location)
    if not niche and not use_curated:
        return {"niche": niche, "candidates": [], "counts": {}, "queries": [],
                "errors": ["niche keyword phrase is required"], "notes": []}

    if use_curated:
        eff_genres = genres or ([niche] if niche else None)
        queries = build_curated_queries(
            location=location or "India", cities=cities, genres=eff_genres,
            negatives=negatives, categories=categories, year=year, variant=variant,
        )
    else:
        queries = build_queries(niche, platforms, extra_terms)

    ddgs = DDGS()
    allowed = allowed_platforms(categories) if use_curated else None
    dropped_off_platform = 0
    seen: set[tuple[str, str]] = set()
    candidates: list[dict[str, Any]] = []
    errors: list[str] = []
    notes: list[str] = []

    for i, q in enumerate(queries):
        if event:
            event({"type": "query", "query": q["query"], "category": q.get("category"),
                   "index": i, "total": len(queries)})
        if i:
            time.sleep(_QUERY_DELAY)
        try:
            results = _search(ddgs, q["query"], max_per_query, region=region)
        except Exception:  # noqa: BLE001 — primary backend down; fall back below
            results = []
        if not results:
            try:
                results = _search(ddgs, q["query"], max_per_query, backend="auto", region=region)
            except Exception as exc:  # noqa: BLE001 — a failed query degrades only itself
                errors.append(f"{q['query']}: {exc}")
                continue
        for r in results:
            href = r.get("href") or ""
            title = r.get("title") or ""
            body = r.get("body") or ""
            for cand in _extract_from_url(href, title, body, q["query"], q.get("category")):
                if allowed is not None and cand["platform"] not in allowed:
                    dropped_off_platform += 1
                    continue
                key = (cand["platform"], cand["id"] or cand["handle"] or cand["url"])
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(cand)

    order = {p: i for i, p in enumerate(_PLATFORM_ORDER)}
    candidates.sort(key=lambda c: order.get(c["platform"], 99))

    # Persistent filter: drop leads already scraped in a previous run.
    hist: dict[str, Any] | None = None
    hist_path = None
    skipped = 0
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
            notes.append(f"Skipped {skipped} already-scraped artist(s) from history ({hist_path}).")
        if skipped and not candidates:
            notes.append("All discovered leads were already scraped — broaden queries/cities or reset history to re-scrape.")

    counts: dict[str, int] = {}
    for c in candidates:
        counts[c["platform"]] = counts.get(c["platform"], 0) + 1

    if dropped_off_platform:
        notes.append(f"Dropped {dropped_off_platform} lead(s) outside the selected platforms.")
    if not candidates:
        notes.append("No artist profile URLs found — try broader keywords, more cities, or a different region.")
    notes.append("Candidates are search leads, not confirmed artists — verify before outreach.")

    recorded = 0
    filtered_out = 0
    emitted: set[int] = set()

    def _publish_candidate(c: dict[str, Any]) -> None:
        """Push a fully-scraped artist to the live grid as soon as it is ready."""
        if not event or not c.get("enrichment") or id(c) in emitted:
            return
        emitted.add(id(c))
        _emit_artist_event(event, c)

    def _gate(c: dict[str, Any]) -> bool:
        """Apply the opt-in indie ceiling per candidate; emit gate/artist events."""
        nonlocal filtered_out
        enr = c.get("enrichment")
        if not enr or max_listeners is None:
            c["_gate_checked"] = True
            _publish_candidate(c)
            return True
        from . import relevance
        cls = relevance.assess(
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
        c["_gate_checked"] = True
        if cls["relevant"]:
            _publish_candidate(c)
            return True
        c["_gate_rejected"] = True
        filtered_out += 1
        if event:
            event({"type": "gate", "name": enr.get("name") or c.get("name"),
                   "tier": cls["tier"], "reason": cls["reason"],
                   "monthly_listeners": cls.get("monthly_listeners")})
        return False

    def _remember(c: dict[str, Any], enr: dict[str, Any]) -> None:
        nonlocal recorded
        if hist is not None:
            scrape_history.record(hist, c, enr)
            recorded += 1

    if with_emails:
        spotify_cands = [c for c in candidates if c["platform"] == "spotify"][:max_email_artists]
        for c in spotify_cands:
            try:
                enr = _enrich_compat(c, max_web_pages, event)
                c["enrichment"] = enr
                c["emails_result"] = enr["emails_result"]
                _remember(c, enr)
                _gate(c)
            except Exception as exc:  # noqa: BLE001
                c["emails_error"] = str(exc)
        if not spotify_cands:
            notes.append("with_emails requested but no Spotify candidates were discovered.")

    if enrich:
        targets = [c for c in candidates if "enrichment" not in c][:max_enrich]
        # Adaptive browser budget: large batches crawl fewer pages per artist and
        # pause between artists to stay under target-site / engine rate limits.
        if len(targets) > _BATCH_THRESHOLD:
            per_artist_pages = max(2, min(max_web_pages, _BATCH_PAGE_CAP))
            delay = _BATCH_DELAY if enrich_delay is None else enrich_delay
        else:
            per_artist_pages = min(max_web_pages, 8)
            delay = 0.0 if enrich_delay is None else enrich_delay
        if per_artist_pages < max_web_pages:
            notes.append(f"Crawling {per_artist_pages} page(s)/artist (rate-limit care; requested {max_web_pages}).")
        for i, c in enumerate(targets):
            if i and delay:
                time.sleep(delay)
            try:
                enr = _enrich_compat(c, per_artist_pages, event)
                c["enrichment"] = enr
                _remember(c, enr)
                _gate(c)
            except Exception as exc:  # noqa: BLE001
                c["enrichment_error"] = str(exc)

    if hist is not None:
        scrape_history.save(history_path, hist)

    # Indie relevance gate (opt-in): drop mainstream giants / established acts
    # above the listener ceiling so outreach stays on mid + starting independents.
    # Enriched candidates were already gated inline (so the live grid streams);
    # this pass handles anything left and computes the final kept set.
    if max_listeners is not None:
        kept: list[dict[str, Any]] = []
        for c in candidates:
            if not c.get("enrichment"):
                kept.append(c)
                continue
            if c.get("_gate_checked"):
                if not c.get("_gate_rejected"):
                    kept.append(c)
                continue
            if _gate(c):
                kept.append(c)
        candidates = kept
        counts = {}
        for c in candidates:
            counts[c["platform"]] = counts.get(c["platform"], 0) + 1
        if filtered_out:
            notes.append(
                f"Relevance gate dropped {filtered_out} mainstream/established artist(s) "
                f"(> {max_listeners:,} monthly listeners, charting, or playback/film genre)."
            )

    if event:
        for c in candidates:
            if c.get("enrichment"):
                _publish_candidate(c)

    result: dict[str, Any] = {
        "niche": niche,
        "mode": "curated" if use_curated else "generic",
        "location": location,
        "queries": [q["query"] for q in queries],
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
"""Unified data models shared across providers and the API."""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel


class InstagramPost(BaseModel):
    """A single Instagram post or reel for the embed/last-posts widget.

    Provides the data needed to render an embed card and link to the live
    Instagram post. ``product_type`` distinguishes reels from carousels/photos.
    """
    id: str  # numeric media id
    code: str  # shortcode (links to /p/<code>/ or /reel/<code>/)
    link: str  # full instagram.com URL
    type: str = "reel"  # product_type: reel | carousel | photo
    thumbnail_url: Optional[str] = None  # preview image (reels/carousels)
    video_url: Optional[str] = None  # direct MP4 for reels (best-effort)
    caption: Optional[str] = None  # first line of caption, trimmed
    published_at: Optional[str] = None  # ISO timestamp
    is_pinned: bool = False
    stats: dict[str, Any] = {}  # like_count, comment_count, play_count, view_count...
    duration_seconds: Optional[float] = None  # reels only


class EngagementStats(BaseModel):
    """Instagram reel engagement (computed, see backend/engagement.py).

    Uses median (not mean) because verified live data shows mean is unsafe:
    prateekkuhad mean 48,007 plays vs median 2,468 (19.45x divergence from one
    outlier reel). Pinned reels are curated back-catalogue hits and excluded.
    """
    median_plays: Optional[int] = None
    median_likes: Optional[int] = None
    median_comments: Optional[int] = None
    er_pct: Optional[float] = None  # (median likes + median comments) / followers * 100
    reels_analyzed: int = 0  # non-pinned reels with play_count in the window
    pinned_excluded: int = 0
    window: str = "last 10 non-pinned reels"


class Image(BaseModel):
    url: str
    width: Optional[int] = None
    height: Optional[int] = None


class TopTrack(BaseModel):
    name: str
    album: Optional[str] = None
    preview_url: Optional[str] = None
    explicit: bool = False
    play_count: Optional[int] = None
    duration_ms: Optional[int] = None
    image_url: Optional[str] = None


class AlbumEntry(BaseModel):
    name: str
    type: Optional[str] = None  # "album" | "single" | Apple collectionType
    year: Optional[int] = None  # Apple only (from releaseDate); Spotify path: None
    image_url: Optional[str] = None


class RelatedArtist(BaseModel):
    name: str
    id: Optional[str] = None
    url: Optional[str] = None
    image_url: Optional[str] = None


class TopCity(BaseModel):
    city: str
    country: Optional[str] = None
    region: Optional[str] = None
    listeners: Optional[int] = None


class PinnedItem(BaseModel):
    name: Optional[str] = None
    comment: Optional[str] = None
    image_url: Optional[str] = None


class EventEntry(BaseModel):
    title: str
    city: Optional[str] = None
    start_date: Optional[str] = None


class Availability(BaseModel):
    genre: bool = False
    biography: bool = False
    image: bool = False
    top_tracks: bool = False
    albums: bool = False
    related_artists: bool = False
    events: bool = False
    external_links: bool = False
    stats: bool = False
    region_hint: bool = False


class PrefillField(BaseModel):
    question: str  # e.g. "Q1 — Genre"
    target: str  # e.g. "Onboarding Q1 / EPK genre tags"
    value: Optional[str] = None
    available: bool = False
    note: Optional[str] = None


class SocialProfile(BaseModel):
    """Social media profile from YouTube, Instagram, or Facebook.

    Follows the same shape as ArtistProfile so the frontend renderer can share
    patterns. Provider-specific extras live in ``stats``; Instagram engagement
    (median-based reel analysis) lives in ``engagement``.
    """
    provider: str  # "youtube" | "instagram" | "facebook"
    id: str  # platform-native id: YT channel UC..., IG pk, FB page_id
    handle: str  # @handle / username / page username
    url: str
    name: str
    avatar_url: Optional[str] = None
    cover_url: Optional[str] = None  # FB cover photo, YT banner if ever exposed
    followers: Optional[int] = None  # parsed integer (approximate for FB/YT)
    followers_raw: Optional[str] = None  # source string as received, e.g. "28M followers"
    followers_approx: bool = False  # True when the source only gives a rounded string
    is_verified: Optional[bool] = None  # IG only
    bio: Optional[str] = None
    category: Optional[str] = None  # IG category / FB page category / YT channel title type
    external_links: list[str] = []
    stats: dict[str, Any] = {}  # platform extras: posts/videos/talking_count/joined_date/handle_canonical...
    engagement: Optional[EngagementStats] = None  # IG only
    recent_posts: list[InstagramPost] = []  # IG only: last ~5 posts/reels for embed widget
    growth_30d: Optional[dict[str, Any]] = None  # delta over last 30 days (provider-specific)
    fetched_at: str = ""
    cache_hit: bool = False
    raw: dict[str, Any] = {}


class ArtistProfile(BaseModel):
    provider: str  # "spotify" | "apple"
    id: str
    url: str
    name: str
    image_url: Optional[str] = None
    images: list[Image] = []
    genres: list[str] = []
    region_hint: Optional[str] = None
    biography: Optional[str] = None
    biography_source: Optional[str] = None
    stats: dict[str, Any] = {}
    top_tracks: list[TopTrack] = []
    albums: list[AlbumEntry] = []
    related_artists: list[RelatedArtist] = []
    top_cities: list[TopCity] = []
    banner_images: list[Image] = []
    gallery_images: list[Image] = []
    is_verified: bool = False
    pinned_item: Optional[PinnedItem] = None
    appears_on_count: int = 0
    featuring_count: int = 0
    compilations: list[AlbumEntry] = []
    copyright: Optional[str] = None
    brand_colors: dict[str, str] = {}
    events: list[EventEntry] = []
    external_links: list[str] = []
    availability: Availability = Availability()
    prefilled: list[PrefillField] = []
    raw: dict[str, Any] = {}
    fetched_at: str = ""
    cache_hit: bool = False
    fused: bool = False
    fused_providers: list[str] = []
    fusion_sources: dict[str, str] = {}


class Candidate(BaseModel):
    id: str
    name: str
    genre: Optional[str] = None
    country: Optional[str] = None
    image_url: Optional[str] = None
    url: Optional[str] = None


class ResolveRequest(BaseModel):
    provider: str  # "spotify" | "apple"
    query: str  # URL / URI / ID / artist name


class ResolveResponse(BaseModel):
    provider: str
    resolved: bool = False
    id: Optional[str] = None
    name: Optional[str] = None
    url: Optional[str] = None
    candidates: list[Candidate] = []


class ApplyRequest(BaseModel):
    provider: str
    id: str
    confirmed_fields: list[str] = []  # subset of field keys; empty = all available


class ApplyResponse(BaseModel):
    provider: str
    id: str
    applied: dict[str, Any]  # what would be written to onboarding/EPK
    north_star_impact: dict[str, Any]  # which North Star criteria the import satisfies

"""Pure text-normalisation helpers shared by the opportunity adapters.

No network. Keeps provider names, categories and genres consistent across
sources so grouping/dedupe behaves the same whether a lead came from the Songdew
API, a public directory, or a community web search.
"""
from __future__ import annotations

import html as html_lib
import re

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# Canonical opportunity niches (Songdew ``opportunity_types_choice`` values,
# lower-cased). Unknown values fall back to "other".
CATEGORIES = (
    "playlist", "publication", "radio_play", "contests", "live_gig",
    "content_creation", "professional_services", "video_broadcast",
    "production", "bts", "podcast", "other",
)

_CATEGORY_ALIASES = {
    "radio": "radio_play",
    "radio play": "radio_play",
    "live gig": "live_gig",
    "gig": "live_gig",
    "content creation": "content_creation",
    "professional services": "professional_services",
    "video broadcast": "video_broadcast",
    "contest": "contests",
    "magazine": "publication",
    "blog": "publication",
    "instagram": "other",
    "ig feature": "other",
}


def strip_html(html: str | None) -> str:
    """HTML fragment → readable plain text (tags removed, entities decoded)."""
    if not html:
        return ""
    # Turn block-level breaks into spaces so words don't fuse together.
    text = re.sub(r"(?i)</(p|div|li|ul|ol|h[1-6]|br)\s*>", " ", html)
    text = re.sub(r"(?i)<br\s*/?>", " ", text)
    text = _TAG_RE.sub("", text)
    text = html_lib.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def normalize_name(name: str | None) -> str:
    """Case-folded, whitespace-collapsed provider name used as a grouping key."""
    if not name:
        return ""
    return _WS_RE.sub(" ", name.strip()).casefold()


def clean_genres(raw: str | None) -> list[str]:
    """``"Acoustic,Alternative,Blues_n_RnB"`` → ``["Acoustic", "Alternative", "Blues n RnB"]``."""
    if not raw:
        return []
    out: list[str] = []
    for part in raw.split(","):
        g = part.strip().replace("_n_", " n ").replace("_", " ")
        g = _WS_RE.sub(" ", g).strip()
        if g and g not in out:
            out.append(g)
    return out


def normalize_category(raw: str | None) -> str:
    """Map a source category label onto the canonical niche set."""
    if not raw:
        return "other"
    key = _WS_RE.sub(" ", raw.strip().lower()).replace("_", " ")
    key = _CATEGORY_ALIASES.get(key, key)
    key = key.replace(" ", "_")
    return key if key in CATEGORIES else "other"
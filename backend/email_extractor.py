"""Email extraction, cleaning, and ranking shared by all email-finder sources.

Pure functions only — no network. Input is text (bios, descriptions) or raw
HTML (websites, link-in-bio pages); output is a list of ``EmailHit`` dicts
carrying provenance so the waterfall can dedupe and rank across platforms.

Scoring is heuristic: an explicit contact field (Facebook ``page_email``) or a
``mailto:`` link outranks a regex hit in free text, and booking/management
prefixes outrank generic info@ prefixes, which outrank personal addresses.
"""
from __future__ import annotations

import html as html_lib
import re
from typing import Any
from urllib.parse import unquote, urlparse

from .filter_engine import is_disposable_email

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}")
MAILTO_RE = re.compile(r"mailto:([^\"'>?\s]+)", re.IGNORECASE)

# "name [at] label [dot] com" style obfuscations common in bios/descriptions.
_OBFUSC_AT_RE = re.compile(r"\s*[\[\(\{]\s*at\s*[\]\)\}]\s*", re.IGNORECASE)
_OBFUSC_DOT_RE = re.compile(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*", re.IGNORECASE)

# TLDs that mean the "email" is really an asset filename (sprite@2x.png).
_ASSET_TLDS = {"png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js", "ico", "woff", "woff2", "ttf", "mp4", "webm"}

# Placeholder / infrastructure domains that are never an artist's contact.
_JUNK_DOMAINS = {
    "example.com", "example.org", "example.net", "domain.com", "yourdomain.com",
    "email.com", "test.com", "sentry.io", "sentry-next.wixpress.com", "wixpress.com",
    "schema.org", "w3.org", "googleapis.com", "gstatic.com", "cloudflare.com",
    "facebook.com", "instagram.com", "youtube.com", "twitter.com", "x.com",
    "tiktok.com", "spotify.com", "apple.com", "godaddy.com", "placeholder.com",
    # platform notification / merch infrastructure — never the artist's own contact
    "patreon.com", "substack.com", "bandcamp.com", "mailchimp.com",
    "sendgrid.net", "amazonses.com", "constantcontact.com",
}

_JUNK_LOCALS = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "postmaster", "mailer-daemon",
    # legal/privacy addresses are real but useless for artist outreach
    "privacy", "privacypolicy", "legal", "dmca", "abuse", "copyright",
}

# Prefixes that signal a booking/management contact (highest outreach value).
_BOOKING_PREFIXES = {
    "booking", "bookings", "mgmt", "management", "manager", "agent", "agents",
    "press", "promo", "promotion", "promotions", "label", "records", "demo",
    "demos", "ar", "a&r", "sync", "licensing", "inquiries", "enquiries",
}
# Generic business prefixes (mid value).
_GENERAL_PREFIXES = {"info", "contact", "hello", "hi", "office", "mail", "email", "team", "studio", "music"}

# Source weights: how much trust the extraction context carries.
_SOURCE_WEIGHTS = {
    "facebook_page_email": 25,   # explicit contact field on the page
    "mailto": 15,                # deliberate mailto link on a page
    "spotify_bio": 10,
    "youtube_description": 10,
    "instagram_bio": 10,
    "twitter_bio": 10,
    "facebook_about": 8,
    "website_contact": 10,       # /contact, /booking, /press page
    "website": 6,
    "linkinbio": 6,
    "obfuscated": 4,             # de-obfuscated "[at]" text — lower certainty
}

_ROLE_SCORES = {"booking": 30, "general": 20, "personal": 10}


def normalize_email(raw: str) -> str | None:
    """Lowercase, trim stray punctuation/escapes; return None if malformed."""
    e = raw.strip().strip("\\").rstrip(".,;:!?)]}'\"").lstrip("[({'\"")
    e = e.lower()
    if e.count("@") != 1:
        return None
    local, _, domain = e.partition("@")
    if not local or not domain or len(local) > 64 or len(domain) > 255:
        return None
    if "." not in domain or domain.startswith(".") or domain.endswith("."):
        return None
    if ".." in e or e.endswith(".con"):  # common typo TLD, not a real address
        return None
    return e


def is_junk_email(email: str) -> bool:
    """Asset filenames, placeholder domains, noreply senders, disposables."""
    local, _, domain = email.partition("@")
    tld = domain.rsplit(".", 1)[-1]
    if tld in _ASSET_TLDS:
        return True
    if domain in _JUNK_DOMAINS or any(domain.endswith("." + d) for d in _JUNK_DOMAINS):
        return True
    if local in _JUNK_LOCALS or local.startswith(("noreply", "no-reply", "donotreply")):
        return True
    # Sentry/wix-style hashed locals (32 hex chars) are error-reporting DSNs.
    if re.fullmatch(r"[0-9a-f]{32}", local):
        return True
    # Broken JSON unicode escapes (\u003e → "u003e") leaked into the local part.
    if re.match(r"u00[0-9a-f]{2}", local):
        return True
    if is_disposable_email(email):
        return True
    return False


def classify_role(email: str) -> str:
    local = email.partition("@")[0]
    base = local.rstrip("0123456789").replace(".", "").replace("_", "").replace("-", "")
    if local in _BOOKING_PREFIXES or base in _BOOKING_PREFIXES:
        return "booking"
    if local in _GENERAL_PREFIXES or base in _GENERAL_PREFIXES:
        return "general"
    # Compound locals like "bookingxyz" or "xyz.booking" still signal intent.
    if any(p in local.replace(".", "").replace("_", "").replace("-", "") for p in ("booking", "mgmt", "management", "press")):
        return "booking"
    return "personal"


def _hit(email: str, source: str, *, url: str | None = None, context: str | None = None) -> dict[str, Any]:
    role = classify_role(email)
    weight = _SOURCE_WEIGHTS.get(source, 5)
    return {
        "email": email,
        "role": role,
        "score": _ROLE_SCORES[role] + weight,
        "source": source,
        "url": url,
        "context": context,
    }


def make_hit(email: str, source: str, *, url: str | None = None, context: str | None = None) -> dict[str, Any] | None:
    """Build a hit for an already-known address (e.g. FB page_email); None if junk."""
    e = normalize_email(email)
    if not e or is_junk_email(e):
        return None
    return _hit(e, source, url=url, context=context)


def extract_from_text(text: str | None, source: str, *, url: str | None = None) -> list[dict[str, Any]]:
    """Regex emails out of plain text (bios, descriptions, about sections)."""
    if not text:
        return []
    hits: dict[str, dict[str, Any]] = {}
    for m in EMAIL_RE.finditer(text):
        e = normalize_email(m.group(0))
        if e and not is_junk_email(e) and e not in hits:
            hits[e] = _hit(e, source, url=url, context="text")
    # Second pass: de-obfuscate "[at]"/"[dot]" forms.
    deobf = _OBFUSC_DOT_RE.sub(".", _OBFUSC_AT_RE.sub("@", text))
    if deobf != text:
        for m in EMAIL_RE.finditer(deobf):
            e = normalize_email(m.group(0))
            if e and not is_junk_email(e) and e not in hits:
                hits[e] = _hit(e, "obfuscated", url=url, context="text")
    return list(hits.values())


def extract_from_html(html: str, source: str, *, url: str | None = None) -> list[dict[str, Any]]:
    """mailto: links first (deliberate contacts), then regex over the markup."""
    if not html:
        return []
    hits: dict[str, dict[str, Any]] = {}
    for m in MAILTO_RE.finditer(html):
        raw = unquote(m.group(1)).split("?")[0]
        e = normalize_email(raw)
        if e and not is_junk_email(e):
            hits[e] = _hit(e, "mailto", url=url, context="mailto")
    text = html_lib.unescape(html)
    for m in EMAIL_RE.finditer(text):
        e = normalize_email(m.group(0))
        if e and not is_junk_email(e) and e not in hits:
            hits[e] = _hit(e, source, url=url, context="html")
    return list(hits.values())


def extract_links(html: str, base_url: str) -> list[str]:
    """Absolute http(s) hrefs from a page (for contact-page discovery)."""
    from urllib.parse import urljoin

    out: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(r"""href\s*=\s*["']([^"']+)["']""", html, re.IGNORECASE):
        href = m.group(1).strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if absolute not in seen:
            seen.add(absolute)
            out.append(absolute)
    return out


def merge_hits(all_hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dedupe by address; keep every provenance entry; rank by best score."""
    by_email: dict[str, dict[str, Any]] = {}
    for h in all_hits:
        e = h["email"]
        if e not in by_email:
            by_email[e] = {
                "email": e,
                "role": h["role"],
                "score": h["score"],
                "sources": [],
            }
        entry = by_email[e]
        entry["score"] = max(entry["score"], h["score"])
        # booking role wins over personal for the same address
        if _ROLE_SCORES[h["role"]] > _ROLE_SCORES[entry["role"]]:
            entry["role"] = h["role"]
        src = {"platform": h["source"], "url": h.get("url"), "context": h.get("context")}
        if src not in entry["sources"]:
            entry["sources"].append(src)
    ranked = sorted(by_email.values(), key=lambda x: (-x["score"], x["email"]))
    for i, entry in enumerate(ranked):
        entry["rank"] = i + 1
    return ranked
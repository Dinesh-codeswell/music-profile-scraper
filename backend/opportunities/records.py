"""Normalized record shapes for the opportunity pipeline (plain dicts).

Dict-based to match the rest of the discovery/export code. Two record types:

- **Opportunity** — one posted opportunity (a Songdew listing, a directory entry,
  a community post). Carries the provider name and, when the source exposes it,
  the provider's contact email directly.
- **Provider** — the grouped contact target: one per distinct provider name,
  aggregating its opportunities, resolved profiles and merged email hits.
"""
from __future__ import annotations

from typing import Any

from .util import normalize_category, normalize_name


def make_opportunity(
    *,
    source: str,
    title: str,
    provider_name: str,
    source_id: str | None = None,
    category: str | None = None,
    provider_email: str | None = None,
    about: str | None = None,
    genres: list[str] | None = None,
    city: str | None = None,
    deadline: str | None = None,
    url: str | None = None,
    apply_url: str | None = None,
    raw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "source": source,
        "source_id": source_id,
        "title": title or "",
        "provider_name": provider_name or "",
        "category": normalize_category(category),
        "provider_email": (provider_email or "").strip().lower() or None,
        "about": about or "",
        "genres": genres or [],
        "city": city or "",
        "deadline": deadline or "",
        "url": url or "",
        "apply_url": apply_url or "",
        "raw": raw or {},
    }


def make_provider(name: str, *, category: str | None = None, source: str | None = None) -> dict[str, Any]:
    return {
        "name": name or "",
        "key": provider_key(name),
        "category": normalize_category(category),
        "sources": [source] if source else [],
        "about": "",
        "genres": [],
        "city": "",
        "opportunities": [],
        "profiles": [],
        "emails": [],
        "notes": [],
    }


def provider_key(name: str) -> str:
    """Persistent-history identity for a provider (name-based, source-agnostic)."""
    return f"provider:{normalize_name(name)}"


def opportunity_ref(opp: dict[str, Any]) -> dict[str, Any]:
    """Compact back-reference stored on a provider for each of its opportunities."""
    return {
        "title": opp.get("title"),
        "url": opp.get("url"),
        "category": opp.get("category"),
        "deadline": opp.get("deadline"),
        "source": opp.get("source"),
    }
"""Persistent record of opportunity providers already scraped.

Separate from the artist scrape history: keyed by provider name
(``provider:<normalized-name>``) so re-runs surface fresh providers and never
re-scrape one already contacted. Reuses the artist history's file IO
(``scrape_history.load/save/reset``) with its own default path. Pure file IO.
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any

from .. import scrape_history

DEFAULT_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "opportunity_history.json"


def resolve_path(path: str | Path | None = None) -> Path:
    return Path(path) if path else DEFAULT_PATH


def load(path: str | Path | None = None) -> dict[str, Any]:
    return scrape_history.load(resolve_path(path))


def save(path: str | Path | None, hist: dict[str, Any]) -> Path:
    return scrape_history.save(resolve_path(path), hist)


def reset(path: str | Path | None = None) -> Path:
    return scrape_history.reset(resolve_path(path))


def key_for(provider: dict[str, Any]) -> str:
    return provider.get("key") or f"provider:{(provider.get('name') or '').strip().casefold()}"


def is_seen(hist: dict[str, Any], provider: dict[str, Any]) -> bool:
    return key_for(provider) in (hist.get("scraped") or {})


def record(hist: dict[str, Any], provider: dict[str, Any]) -> None:
    hist.setdefault("scraped", {})[key_for(provider)] = {
        "name": provider.get("name"),
        "sources": provider.get("sources") or [],
        "emails": [e["email"] for e in (provider.get("emails") or []) if e.get("email")],
        "scraped_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }


def count(hist: dict[str, Any]) -> int:
    return scrape_history.count(hist)
"""Persistent record of artists already scraped, so re-runs surface fresh leads.

A small JSON store keyed by the same identity the discovery dedupe uses
(``platform:id-or-handle-or-url``). When ``skip_scraped`` is enabled the
discovery filters out previously-scraped leads *before* enrichment and records
each newly-enriched artist afterwards. Pure file IO — no network.

Default location: ``<repo>/data/scrape_history.json`` (override per call).
"""
from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "scrape_history.json"


def resolve_path(path: str | Path | None = None) -> Path:
    return Path(path) if path else DEFAULT_PATH


def _empty() -> dict[str, Any]:
    return {"version": 1, "scraped": {}}


def load(path: str | Path | None = None) -> dict[str, Any]:
    p = resolve_path(path)
    if not p.exists():
        return _empty()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("scraped"), dict):
        return _empty()
    return data


def save(path: str | Path | None, hist: dict[str, Any]) -> Path:
    p = resolve_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def reset(path: str | Path | None = None) -> Path:
    return save(path, _empty())


def key_for(cand: dict[str, Any]) -> str:
    ident = cand.get("id") or cand.get("handle") or cand.get("url") or ""
    return f"{cand.get('platform', '?')}:{ident}"


def is_seen(hist: dict[str, Any], cand: dict[str, Any]) -> bool:
    return key_for(cand) in (hist.get("scraped") or {})


def record(hist: dict[str, Any], cand: dict[str, Any], enrichment: dict[str, Any] | None = None) -> None:
    enr = enrichment or {}
    hist.setdefault("scraped", {})[key_for(cand)] = {
        "name": enr.get("name") or cand.get("name"),
        "platform": cand.get("platform"),
        "url": cand.get("url"),
        "emails": [e["email"] for e in (enr.get("emails") or []) if e.get("email")],
        "scraped_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }


def count(hist: dict[str, Any]) -> int:
    return len(hist.get("scraped") or {})
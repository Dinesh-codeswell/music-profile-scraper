"""Live scrape event bus — SSE fan-out for the real-time scraping dashboard.

Ported from PulseRadar's research SSE pattern (in-memory per-session queues +
history replay + heartbeat + thread-safe publish), adapted to songdew's HTTP
artist-email pipeline. The batch runs in a worker thread; ``publish`` is safe to
call from that thread and fans events out to subscribed asyncio queues on the
server loop. No browser, no keys, no external broker.

Uniform event envelope (matches the frontend ``EventSource`` consumer)::

    {"stage": str, "percent": int, "message": str, "data": dict}

``make_sink`` turns the pipeline's structured ``event`` hook calls
(``artist`` / ``fetch`` / ``query`` / ``category`` / ``gate`` / ``progress``)
into envelope events and keeps the live session state (rows, candidates,
counts) that backs the grid snapshot and the in-memory Excel download.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

_HEARTBEAT_TIMEOUT = 15.0
_HISTORY_MAX = 250
_PAGES_MAX = 80
_TERMINAL = ("completed", "failed", "stopped")
_RECENT_SESSIONS = 25


@dataclass
class Session:
    id: str
    loop: asyncio.AbstractEventLoop | None = None
    excel_path: str | None = None
    kind: str = "artist"
    status: str = "running"
    stage: str = "start"
    percent: int = 0
    message: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    rows: list[dict[str, Any]] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    opportunities: list[dict[str, Any]] = field(default_factory=list)
    # Exact final {opportunities, providers, emails} payload, stashed by the
    # opportunity worker so a disk-write failure still yields a faithful export.
    export_payload: dict[str, Any] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=lambda: {"artists": 0, "emails": 0, "filtered": 0})
    history: deque = field(default_factory=lambda: deque(maxlen=_HISTORY_MAX))
    queues: list[asyncio.Queue] = field(default_factory=list)
    stop_flag: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Live browser-preview state (latest navigate/fetch event + short page log).
    preview: dict[str, Any] = field(default_factory=dict)
    pages: deque = field(default_factory=lambda: deque(maxlen=_PAGES_MAX))
    queries: list[str] = field(default_factory=list)
    category: str | None = None
    # Bookkeeping so a duplicate artist event does not duplicate a grid row.
    row_keys: set[str] = field(default_factory=set)
    candidate_keys: set[str] = field(default_factory=set)
    opportunity_keys: set[str] = field(default_factory=set)
    # The resolved run configuration, so a resumed/attached page can show what
    # actually ran instead of the form defaults.
    config: dict[str, Any] = field(default_factory=dict)


_sessions: dict[str, Session] = {}


def reset() -> None:
    """Clear all sessions (test isolation)."""
    _sessions.clear()


def _prune() -> None:
    """Keep memory bounded: drop the oldest terminal sessions beyond the cap."""
    while len(_sessions) > _RECENT_SESSIONS:
        oldest = min(_sessions.values(), key=lambda s: s.started_at)
        if oldest.status == "running":
            break
        _sessions.pop(oldest.id, None)


def create_session(*, loop: asyncio.AbstractEventLoop | None = None,
                   excel_path: str | None = None,
                   config: dict[str, Any] | None = None,
                   kind: str = "artist") -> str:
    sid = uuid.uuid4().hex[:12]
    counts = ({"providers": 0, "opportunities": 0, "emails": 0} if kind == "opportunity"
              else {"artists": 0, "emails": 0, "filtered": 0})
    _sessions[sid] = Session(id=sid, loop=loop, excel_path=excel_path, kind=kind,
                             config=dict(config or {}), counts=counts)
    _prune()
    return sid


def get_session(sid: str) -> Session | None:
    return _sessions.get(sid)


def publish(sid: str, stage: str, *, percent: int | None = None,
            message: str = "", data: dict[str, Any] | None = None) -> None:
    """Append an event to history and fan it out to subscribers (thread-safe)."""
    s = _sessions.get(sid)
    if s is None:
        return
    payload = {
        "stage": stage,
        "percent": percent if percent is not None else s.percent,
        "message": message,
        "data": data or {},
    }
    raw = json.dumps(payload, ensure_ascii=False, default=str)
    with s.lock:
        s.history.append(raw)
        s.stage = stage
        s.message = message
        if percent is not None:
            s.percent = percent

    def _fanout() -> None:
        for q in list(s.queues):
            q.put_nowait(raw)

    loop = s.loop
    if loop is not None and loop.is_running():
        try:
            loop.call_soon_threadsafe(_fanout)
        except RuntimeError:
            _fanout()
    else:
        _fanout()


def finish(sid: str, status: str, *, message: str = "",
           data: dict[str, Any] | None = None) -> None:
    """Mark a session terminal (completed/failed/stopped) and emit the last event."""
    s = _sessions.get(sid)
    if s is None:
        return
    with s.lock:
        s.status = status
        s.finished_at = time.time()
    publish(sid, status, percent=100 if status == "completed" else None,
            message=message, data=data)


def snapshot(sid: str) -> dict[str, Any] | None:
    s = _sessions.get(sid)
    if s is None:
        return None
    with s.lock:
        end = s.finished_at or time.time()
        return {
            "id": s.id, "kind": s.kind, "status": s.status, "stage": s.stage,
            "percent": s.percent, "message": s.message,
            "counts": dict(s.counts), "rows": list(s.rows),
            "opportunities": list(s.opportunities),
            "excel_path": s.excel_path, "started_at": s.started_at,
            "finished_at": s.finished_at,
            "elapsed_seconds": round(max(0.0, end - s.started_at), 1),
            "events": len(s.history),
            "preview": dict(s.preview),
            "recent_pages": list(s.pages)[-24:],
            "queries": list(s.queries)[-25:],
            "query_count": len(s.queries),
            "category": s.category,
            "page_count": len(s.pages),
            "candidate_count": len(s.candidates),
            "config": dict(s.config),
        }


def candidates(sid: str) -> list[dict[str, Any]]:
    """Thread-safe copy of the enriched candidate dicts (backs the live workbook)."""
    s = _sessions.get(sid)
    if s is None:
        return []
    with s.lock:
        return list(s.candidates)


def opportunities(sid: str) -> list[dict[str, Any]]:
    """Thread-safe copy of the ingested opportunity rows (opportunity live grid)."""
    s = _sessions.get(sid)
    if s is None:
        return []
    with s.lock:
        return list(s.opportunities)


def set_export_payload(sid: str, payload: dict[str, Any]) -> None:
    """Stash the exact final export payload (worker thread → session)."""
    s = _sessions.get(sid)
    if s is None:
        return
    with s.lock:
        s.export_payload = dict(payload or {})


def export_payload(sid: str) -> dict[str, Any]:
    s = _sessions.get(sid)
    if s is None:
        return {}
    with s.lock:
        return dict(s.export_payload)


def sessions() -> list[dict[str, Any]]:
    """Lightweight list of known sessions, newest first (unfinished first)."""
    out = []
    for s in sorted(_sessions.values(), key=lambda x: x.started_at, reverse=True):
        with s.lock:
            out.append({
                "id": s.id, "kind": s.kind, "status": s.status, "stage": s.stage,
                "percent": s.percent, "message": s.message,
                "started_at": s.started_at, "finished_at": s.finished_at,
                "counts": dict(s.counts), "row_count": len(s.rows),
                "page_count": len(s.pages), "excel_path": s.excel_path,
                "category": s.category,
            })
    return out


async def stream(sid: str):
    """SSE generator: replay history for late joiners, then live fan-out + heartbeat."""
    s = _sessions.get(sid)
    if s is None:
        yield 'data: {"stage": "failed", "percent": 0, "message": "unknown session", "data": {}}\n\n'
        return
    q: asyncio.Queue = asyncio.Queue()
    with s.lock:
        replay = list(s.history)
        s.queues.append(q)
    try:
        for raw in replay:
            yield f"data: {raw}\n\n"
            if json.loads(raw)["stage"] in _TERMINAL:
                return
        while True:
            try:
                raw = await asyncio.wait_for(q.get(), timeout=_HEARTBEAT_TIMEOUT)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            yield f"data: {raw}\n\n"
            if json.loads(raw)["stage"] in _TERMINAL:
                return
    finally:
        with s.lock:
            if q in s.queues:
                s.queues.remove(q)


def _row_key(row: dict[str, Any]) -> str:
    return "|".join(str(row.get(k) or "") for k in ("Artist Name", "Profile URL", "Source Platform"))


def _candidate_key(cand: dict[str, Any]) -> str:
    ident = cand.get("id") or cand.get("handle") or cand.get("url") or ""
    return f"{cand.get('platform', '?')}:{ident}"


def _preview_from_fetch(ev: dict[str, Any]) -> dict[str, Any]:
    """Normalize a fetch/navigate event into the browser-viewport descriptor."""
    url = ev.get("url") or ""
    return {
        "url": url,
        "final_url": ev.get("final_url") or url,
        "platform": ev.get("platform") or "",
        "status": ev.get("status") or "",
        "code": ev.get("code"),
        "title": ev.get("title") or "",
        "description": ev.get("description") or "",
        "image": ev.get("image") or "",
        "site": ev.get("site") or "",
        "favicon": ev.get("favicon") or "",
        "emails": ev.get("emails"),
        "elapsed_ms": ev.get("elapsed_ms"),
        "bytes": ev.get("bytes"),
        "content_type": ev.get("content_type") or "",
        "at": time.time(),
    }


def make_sink(sid: str) -> Callable[[dict[str, Any]], None]:
    """Build the pipeline ``event`` hook bound to a live session."""
    s = _sessions.get(sid)

    def sink(ev: dict[str, Any]) -> None:
        if s is None or not isinstance(ev, dict):
            return
        t = ev.get("type")
        if t == "artist":
            row = ev.get("row") or {}
            emails = ev.get("emails") or []
            key = _row_key(row)
            with s.lock:
                if key and key not in s.row_keys:
                    s.row_keys.add(key)
                    s.rows.append(row)
                if ev.get("candidate") is not None:
                    cand = ev["candidate"]
                    ck = _candidate_key(cand)
                    if ck not in s.candidate_keys:
                        s.candidate_keys.add(ck)
                        s.candidates.append(cand)
                s.counts["artists"] = len(s.rows)
                s.counts["emails"] += len(emails)
            publish(sid, "scraped", message=f"{row.get('Artist Name', '')} (+{len(emails)} email(s))",
                    data={"row": row, "emails": emails, "email_details": ev.get("email_details") or [],
                          "tier": ev.get("tier")})
        elif t == "navigate":
            preview = _preview_from_fetch({**ev, "status": ev.get("status") or "loading"})
            with s.lock:
                s.preview = preview
            publish(sid, "navigate", message=preview["url"], data=preview)
        elif t == "fetch":
            preview = _preview_from_fetch({**ev, "status": ev.get("status") or "ok"})
            with s.lock:
                s.preview = preview
                s.pages.append(preview)
            message = preview["url"]
            if preview.get("title"):
                message = f"{preview['title']} — {preview['url']}"
            publish(sid, "fetch", message=message, data=preview)
        elif t == "query":
            query = ev.get("query", "")
            with s.lock:
                if query and query not in s.queries:
                    s.queries.append(query)
                if ev.get("category"):
                    s.category = ev.get("category")
            publish(sid, "search", message=query, data=ev)
        elif t == "category":
            if ev.get("category"):
                with s.lock:
                    s.category = ev.get("category")
            publish(sid, "category", percent=ev.get("percent"),
                    message=ev.get("category", ""), data=ev)
        elif t == "gate":
            with s.lock:
                s.counts["filtered"] += 1
            publish(sid, "gate", message=ev.get("name", ""), data=ev)
        elif t == "progress":
            publish(sid, ev.get("stage", "progress"), percent=ev.get("percent"),
                    message=ev.get("message", ""), data=ev)
        elif t == "log":
            publish(sid, "log", message=ev.get("message", ""))

    return sink


def _provider_row_key(row: dict[str, Any]) -> str:
    return "|".join(str(row.get(k) or "") for k in ("Provider", "Category", "Sources"))


def _opportunity_row_key(row: dict[str, Any]) -> str:
    return "|".join(str(row.get(k) or "") for k in ("Title", "Provider", "Opportunity URL"))


def make_opportunity_sink(sid: str) -> Callable[[dict[str, Any]], None]:
    """Build the opportunity pipeline ``event`` hook bound to a live session.

    Mirrors :func:`make_sink` but for the opportunity domain: ``provider`` events
    fill the Providers grid + raw candidate store, ``opportunity`` events fill the
    Opportunities grid, and ``fetch``/``navigate`` reuse the shared browser-preview
    state. Counts track providers / opportunities / emails.
    """
    s = _sessions.get(sid)

    def sink(ev: dict[str, Any]) -> None:
        if s is None or not isinstance(ev, dict):
            return
        t = ev.get("type")
        if t == "provider":
            row = ev.get("row") or {}
            emails = ev.get("emails") or []
            key = _provider_row_key(row)
            with s.lock:
                if key and key not in s.row_keys:
                    s.row_keys.add(key)
                    s.rows.append(row)
                prov = ev.get("provider")
                if prov is not None:
                    ck = prov.get("key") or prov.get("name") or ""
                    if ck and ck not in s.candidate_keys:
                        s.candidate_keys.add(ck)
                        s.candidates.append(prov)
                s.counts["providers"] = len(s.rows)
                s.counts["emails"] += len(emails)
            publish(sid, "provider", message=f"{row.get('Provider', '')} (+{len(emails)} email(s))",
                    data={"row": row, "emails": emails,
                          "email_details": ev.get("email_details") or [], "provider": prov})
        elif t == "opportunity":
            row = ev.get("row") or {}
            key = _opportunity_row_key(row)
            with s.lock:
                if key and key not in s.opportunity_keys:
                    s.opportunity_keys.add(key)
                    s.opportunities.append(row)
                s.counts["opportunities"] = len(s.opportunities)
            publish(sid, "opportunity", message=row.get("Title", ""), data={"row": row})
        elif t == "navigate":
            preview = _preview_from_fetch({**ev, "status": ev.get("status") or "loading"})
            with s.lock:
                s.preview = preview
            publish(sid, "navigate", message=preview["url"], data=preview)
        elif t == "fetch":
            preview = _preview_from_fetch({**ev, "status": ev.get("status") or "ok"})
            with s.lock:
                s.preview = preview
                s.pages.append(preview)
            message = preview["url"]
            if preview.get("title"):
                message = f"{preview['title']} — {preview['url']}"
            publish(sid, "fetch", message=message, data=preview)
        elif t == "query":
            query = ev.get("query", "")
            with s.lock:
                if query and query not in s.queries:
                    s.queries.append(query)
                if ev.get("category"):
                    s.category = ev.get("category")
            publish(sid, "search", message=query, data=ev)
        elif t == "category":
            if ev.get("category"):
                with s.lock:
                    s.category = ev.get("category")
            publish(sid, "category", percent=ev.get("percent"),
                    message=ev.get("category", ""), data=ev)
        elif t == "progress":
            publish(sid, ev.get("stage", "progress"), percent=ev.get("percent"),
                    message=ev.get("message", ""), data=ev)
        elif t == "log":
            publish(sid, "log", message=ev.get("message", ""))

    return sink
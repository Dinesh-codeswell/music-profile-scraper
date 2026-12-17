"""Live scrape API — start/poll/stream/stop a batch and download its Excel live.

This is the server half of the *Live Scrape Studio* module. A batch runs in a
worker thread; ``batch_runner`` emits structured events into
``live_events`` (in-memory fan-out with history replay), the browser consumes
them over SSE, and the same rows are mirrored into an ``.xlsx`` workbook that can
be downloaded at any time — even while the scrape is still running.

Endpoints (mounted under ``/api/live``):

- ``POST /start``                  start a run (returns ``session_id``)
- ``GET  /sessions``               recent runs (resume after a refresh)
- ``GET  /{sid}``                  JSON snapshot (rows, counts, preview, pages)
- ``GET  /{sid}/events``           SSE stream (history replay + live events)
- ``GET  /{sid}/export.xlsx``      live workbook (Artists + Emails sheets)
- ``POST /{sid}/stop``             request a clean stop

No network in this module itself. The worker owns the batch lifecycle and is
the only place that marks a session terminal.
"""
from __future__ import annotations

import asyncio
import threading
import traceback
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from . import batch_runner, export_excel, live_events, relevance

LIVE_DIR = Path(__file__).resolve().parent.parent / "data" / "live"

router = APIRouter(prefix="/api/live", tags=["live"])

# Live worker threads, kept so the API can tell a real run from a dead one.
_workers: dict[str, threading.Thread] = {}


class LiveStartRequest(BaseModel):
    """Configuration for a live batch run (mirrors ``batch_runner.run_batch``)."""

    location: str = "India"
    cities: list[str] | None = None
    genres: list[str] | None = None
    negatives: list[str] | None = None
    year: int | None = None
    categories: list[str] | None = None
    base_per_query: int = 15
    base_enrich: int = 10
    max_total: int = 50
    max_artists: int | None = 50
    target_new: int = 0
    max_rounds: int = 20
    stall_limit: int = 3
    max_web_pages: int = 8
    region: str = "in-en"
    max_listeners: int | None = Field(default=relevance.DEFAULT_LISTENER_CEILING)
    include_directory: bool = False
    directory_country: str = "IN"
    directory_tags: list[str] | None = None
    directory_limit: int = 10
    directory_max_enrich: int = 15
    include_wikidata: bool = False
    reset_history: bool = False
    history_path: str | None = None


def _require(sid: str) -> live_events.Session:
    session = live_events.get_session(sid)
    if session is None:
        raise HTTPException(status_code=404, detail={"code": "NO_SESSION", "message": f"unknown live session: {sid}"})
    return session


def _clean_list(values: list[str] | None) -> list[str] | None:
    if not values:
        return None
    cleaned = [v.strip() for v in values if v and v.strip()]
    return cleaned or None


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


def run_in_thread(sid: str, config: dict[str, Any], excel_path: str) -> None:
    """Worker body: run the batch, mirror progress, then mark the session terminal."""
    session = live_events.get_session(sid)
    if session is None:
        return
    sink = live_events.make_sink(sid)

    def progress(message: str) -> None:
        live_events.publish(sid, "log", message=message)

    try:
        result = batch_runner.run_batch(
            location=config["location"],
            cities=config["cities"],
            genres=config["genres"],
            negatives=config["negatives"],
            year=config["year"],
            categories=tuple(config["categories"]) if config["categories"] else None,
            base_per_query=config["base_per_query"],
            base_enrich=config["base_enrich"],
            max_total=config["max_total"],
            max_artists=config["max_artists"],
            target_new=config["target_new"],
            max_rounds=config["max_rounds"],
            stall_limit=config["stall_limit"],
            max_web_pages=config["max_web_pages"],
            region=config["region"],
            max_listeners=config["max_listeners"],
            history_path=config["history_path"],
            excel_path=excel_path,
            reset_history=config["reset_history"],
            include_directory=config["include_directory"],
            directory_country=config["directory_country"],
            directory_tags=tuple(config["directory_tags"]) if config["directory_tags"] else None,
            directory_limit=config["directory_limit"],
            directory_max_enrich=config["directory_max_enrich"],
            include_wikidata=config["include_wikidata"],
            progress=progress,
            event=sink,
            stop_check=session.stop_flag.is_set,
        )
        # Persist the SAME full lead set the CLI sheet uses (enriched + unenriched),
        # so the live download never diverges from the batch workbook. run_batch
        # already writes this per category; this final write covers early stops.
        full = result.get("candidates")
        if full is None:
            full = live_events.candidates(sid)
        try:
            export_excel.export_xlsx({"candidates": full}, excel_path)
        except Exception:  # noqa: BLE001 — the live download endpoint can still rebuild
            pass
        if session.stop_flag.is_set():
            live_events.finish(
                sid, "stopped",
                message=f"Stopped — {result.get('total_artists', 0)} artist(s), "
                        f"{result.get('total_emails', 0)} email(s) saved.",
                data={"result": _public_result(result), "excel_path": excel_path},
            )
        else:
            live_events.finish(
                sid, "completed",
                message=f"Completed — {result.get('total_artists', 0)} artist(s), "
                        f"{result.get('total_emails', 0)} email(s) saved.",
                data={"result": _public_result(result), "excel_path": excel_path},
            )
    except Exception as exc:  # noqa: BLE001 — surface the failure to the UI, keep the server up
        # Keep whatever full workbook run_batch already wrote; only fall back to the
        # enriched in-memory set when no file exists yet (failed before first export).
        if not Path(excel_path).exists():
            try:
                export_excel.export_xlsx({"candidates": live_events.candidates(sid)}, excel_path)
            except Exception:  # noqa: BLE001
                pass
        live_events.finish(
            sid, "failed", message=f"{type(exc).__name__}: {exc}",
            data={"error": str(exc), "traceback": traceback.format_exc(limit=8)},
        )


def reap_dead_workers() -> None:
    """Mark sessions as failed when their worker thread died without a terminal event.

    A worker that raises is already caught inside ``run_in_thread``; this covers
    the harsher cases (interpreter-level failure, killed thread) so a session can
    never stay "running" forever and block future runs.
    """
    for sid, thread in list(_workers.items()):
        if thread.is_alive():
            continue
        session = live_events.get_session(sid)
        if session is not None and session.status == "running":
            live_events.finish(
                sid, "failed",
                message="Worker exited unexpectedly — no further progress will arrive.",
                data={"error": "worker exited without a terminal event"},
            )
        _workers.pop(sid, None)


def _public_result(result: dict[str, Any]) -> dict[str, Any]:
    """Trim the batch result before putting it in the terminal SSE payload."""
    return {
        "excel": result.get("excel"),
        "total_artists": result.get("total_artists", 0),
        "total_emails": result.get("total_emails", 0),
        "categories": result.get("categories") or [],
        "history": result.get("history") or {},
        "errors": result.get("errors") or [],
        "stopped": bool(result.get("stopped")),
    }


@router.post("/start")
async def start(req: LiveStartRequest, force: bool = False) -> dict[str, Any]:
    """Start a live batch in a worker thread and return its session id."""
    LIVE_DIR.mkdir(parents=True, exist_ok=True)

    # One live run at a time: a double-click must not launch parallel scrapes.
    reap_dead_workers()
    active = [s for s in live_events.sessions() if s.get("status") == "running"]
    if active and not force:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "RUN_IN_PROGRESS",
                "message": (
                    f"A live run is already in progress ({active[0]['id']}). "
                    "Stop it or wait for it to finish before starting another."
                ),
                "session_id": active[0]["id"],
                "kind": active[0].get("kind", "artist"),
            },
        )

    config: dict[str, Any] = {
        "location": (req.location or "India").strip(),
        "cities": _clean_list(req.cities),
        "genres": _clean_list(req.genres),
        "negatives": _clean_list(req.negatives),
        "year": req.year,
        "categories": _clean_list(req.categories),
        "base_per_query": _clamp(req.base_per_query, 1, 50),
        "base_enrich": _clamp(req.base_enrich, 0, 1000),
        "max_total": _clamp(req.max_total, 0, 2000),
        "max_artists": None if req.max_artists is None else _clamp(req.max_artists, 0, 2000),
        "target_new": _clamp(req.target_new, 0, 2000),
        "max_rounds": _clamp(req.max_rounds, 1, 50),
        "stall_limit": _clamp(req.stall_limit, 1, 10),
        "max_web_pages": _clamp(req.max_web_pages, 0, 20),
        "region": req.region or "in-en",
        "max_listeners": req.max_listeners,
        "history_path": req.history_path,
        "reset_history": req.reset_history,
        "include_directory": req.include_directory,
        "directory_country": (req.directory_country or "IN").strip(),
        "directory_tags": _clean_list(req.directory_tags),
        "directory_limit": _clamp(req.directory_limit, 1, 50),
        "directory_max_enrich": _clamp(req.directory_max_enrich, 0, 50),
        "include_wikidata": req.include_wikidata,
    }

    sid = live_events.create_session(loop=asyncio.get_running_loop(), config=config)
    excel_path = str(LIVE_DIR / f"live_{sid}.xlsx")
    session = live_events.get_session(sid)
    if session is not None:
        session.excel_path = excel_path

    live_events.publish(sid, "start", percent=1, message="Live scrape starting…",
                        data={"config": {k: v for k, v in config.items() if k != "history_path"}})
    thread = threading.Thread(target=run_in_thread, args=(sid, config, excel_path),
                              name=f"live-scrape-{sid}", daemon=True)
    _workers[sid] = thread
    thread.start()
    return {
        "session_id": sid,
        "excel_path": excel_path,
        "events_url": f"/api/live/{sid}/events",
        "export_url": f"/api/live/{sid}/export.xlsx",
        "config": config,
    }


@router.get("/sessions")
def list_sessions() -> dict[str, Any]:
    """Recent sessions, newest first — lets the UI resume after a page refresh."""
    reap_dead_workers()
    return {"sessions": live_events.sessions()}


@router.get("/{sid}")
def get_session(sid: str) -> dict[str, Any]:
    """JSON snapshot: counters, mirror rows, current browser preview + page log."""
    snap = live_events.snapshot(sid)
    if snap is None:
        raise HTTPException(status_code=404, detail={"code": "NO_SESSION", "message": f"unknown live session: {sid}"})
    return snap


@router.get("/{sid}/events")
async def events(sid: str) -> StreamingResponse:
    """Server-Sent Events stream (history replay for late joiners + heartbeat)."""
    _require(sid)
    return StreamingResponse(
        live_events.stream(sid),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{sid}/export.xlsx")
def export_live(sid: str) -> Response:
    """Download the current workbook — works mid-run (Artists + Emails sheets).

    Serves the authoritative full workbook ``run_batch`` writes after each
    category (enriched + unenriched leads), so the live download matches the CLI
    sheet exactly. Falls back to the in-memory enriched set only before the first
    category has written a file.
    """
    session = _require(sid)
    path = session.excel_path
    if path and Path(path).exists():
        data = Path(path).read_bytes()
    else:
        data = export_excel.export_xlsx_bytes({"candidates": live_events.candidates(sid)})
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="live_{sid}.xlsx"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/{sid}/stop")
def stop(sid: str) -> dict[str, Any]:
    """Ask the worker to stop before its next category/scrape step."""
    session = _require(sid)
    if session.status in live_events._TERMINAL:  # noqa: SLF001 — same package contract
        return {"id": sid, "status": session.status, "message": "session already finished"}
    session.stop_flag.set()
    live_events.publish(sid, "log", message="Stop requested — finishing the current step…")
    return {"id": sid, "status": session.status, "stopping": True}

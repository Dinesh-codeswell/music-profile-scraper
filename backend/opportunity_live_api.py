"""Live opportunity API — start/poll/stream/stop an opportunity batch + Excel.

The server half of the *Live Opportunity Studio* module, isolated from artist
discovery but sharing the same ``live_events`` SSE bus and browser-preview state.
A batch runs in a worker thread; ``opportunities.batch.run_batch`` emits
structured events into ``live_events`` via ``make_opportunity_sink``, the browser
consumes them over SSE, and the same providers/opportunities/emails are mirrored
into a 3-sheet ``.xlsx`` workbook downloadable at any time.

Endpoints (mounted under ``/api/opportunities/live`` — a distinct prefix so the
artist router's ``/api/live/{sid}`` never captures "opportunities" as a sid):

- ``POST /start``                  start a run (returns ``session_id``)
- ``GET  /sessions``               recent opportunity runs (resume after refresh)
- ``GET  /{sid}``                  JSON snapshot (rows, opportunities, preview)
- ``GET  /{sid}/events``           SSE stream (history replay + live events)
- ``GET  /{sid}/export.xlsx``      live workbook (Opportunities/Providers/Emails)
- ``POST /{sid}/stop``             request a clean stop

One global run at a time: the start guard checks the shared bus for ANY running
session (artist or opportunity), so starting either module disables the other.
"""
from __future__ import annotations

import asyncio
import threading
import traceback
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from . import live_events
from .opportunities import batch as opp_batch
from .opportunities import export as opp_export

LIVE_DIR = Path(__file__).resolve().parent.parent / "data" / "live"

router = APIRouter(prefix="/api/opportunities/live", tags=["opportunities-live"])

_workers: dict[str, threading.Thread] = {}


class OpportunityLiveStartRequest(BaseModel):
    """Configuration for a live opportunity batch (mirrors ``opportunities.batch``)."""

    sources: list[str] | None = None
    categories: list[str] | None = None
    keyword: str = ""
    songdew_category: str = "2"
    max_opportunities: int = 50
    max_resolve: int = 10
    max_web_pages: int = 4
    max_per_query: int = 10
    verify_mx: bool = False
    directory_urls: list[str] | None = None
    community_niches: list[str] | None = None
    community_platforms: list[str] | None = None
    skip_scraped: bool = True
    reset_history: bool = False
    history_path: str | None = None


def _require(sid: str) -> live_events.Session:
    session = live_events.get_session(sid)
    if session is None or session.kind != "opportunity":
        raise HTTPException(status_code=404,
                            detail={"code": "NO_SESSION", "message": f"unknown opportunity session: {sid}"})
    return session


def _clean_list(values: list[str] | None) -> list[str] | None:
    if not values:
        return None
    cleaned = [v.strip() for v in values if v and v.strip()]
    return cleaned or None


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


def _public_result(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "excel": result.get("excel"),
        "total_providers": result.get("total_providers", 0),
        "total_emails": result.get("total_emails", 0),
        "total_opportunities": result.get("total_opportunities", 0),
        "steps": result.get("steps", 0),
        "history": result.get("history") or {},
        "errors": result.get("errors") or [],
        "stopped": bool(result.get("stopped")),
    }


def run_in_thread(sid: str, config: dict[str, Any], excel_path: str) -> None:
    """Worker body: run the opportunity batch, mirror progress, mark terminal."""
    session = live_events.get_session(sid)
    if session is None:
        return
    sink = live_events.make_opportunity_sink(sid)

    def progress(message: str) -> None:
        live_events.publish(sid, "log", message=message)

    try:
        result = opp_batch.run_batch(
            sources=tuple(config["sources"]) if config["sources"] else ("songdew",),
            categories=tuple(config["categories"]) if config["categories"] else None,
            keyword=config["keyword"],
            songdew_category=config["songdew_category"],
            max_opportunities=config["max_opportunities"],
            max_resolve=config["max_resolve"],
            max_web_pages=config["max_web_pages"],
            max_per_query=config["max_per_query"],
            verify_mx=config["verify_mx"],
            directory_urls=config["directory_urls"],
            community_niches=config["community_niches"],
            community_platforms=tuple(config["community_platforms"]) if config["community_platforms"] else None,
            skip_scraped=config["skip_scraped"],
            reset_history=config["reset_history"],
            history_path=config["history_path"],
            excel_path=excel_path,
            progress=progress,
            event=sink,
            stop_check=session.stop_flag.is_set,
        )
        payload = result.get("export_payload") or {}
        live_events.set_export_payload(sid, payload)
        # run_batch writes the cumulative 3-sheet workbook per step; this final
        # write covers early stops so the download always matches the batch file.
        try:
            opp_export.export_opportunities_xlsx(payload, excel_path)
        except Exception:  # noqa: BLE001 — the download endpoint can still rebuild
            pass
        status = "stopped" if session.stop_flag.is_set() else "completed"
        live_events.finish(
            sid, status,
            message=f"{'Stopped' if status == 'stopped' else 'Completed'} — "
                    f"{result.get('total_providers', 0)} provider(s), "
                    f"{result.get('total_emails', 0)} email(s) saved.",
            data={"result": _public_result(result), "excel_path": excel_path},
        )
    except Exception as exc:  # noqa: BLE001 — surface the failure, keep the server up
        if not Path(excel_path).exists():
            try:
                opp_export.export_opportunities_xlsx(live_events.export_payload(sid), excel_path)
            except Exception:  # noqa: BLE001
                pass
        live_events.finish(
            sid, "failed", message=f"{type(exc).__name__}: {exc}",
            data={"error": str(exc), "traceback": traceback.format_exc(limit=8)},
        )


def reap_dead_workers() -> None:
    """Mark opportunity sessions failed when their worker died without a terminal event."""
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


@router.post("/start")
async def start(req: OpportunityLiveStartRequest, force: bool = False) -> dict[str, Any]:
    """Start a live opportunity batch in a worker thread; return its session id."""
    LIVE_DIR.mkdir(parents=True, exist_ok=True)

    # ONE global run at a time across BOTH modules: the shared bus holds artist
    # and opportunity sessions alike, so any running session blocks a new start.
    reap_dead_workers()
    from . import live_api
    live_api.reap_dead_workers()
    active = [s for s in live_events.sessions() if s.get("status") == "running"]
    if active and not force:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "RUN_IN_PROGRESS",
                "message": (
                    f"A live run is already in progress ({active[0]['id']}, {active[0].get('kind', 'artist')}). "
                    "Stop it or wait for it to finish before starting another."
                ),
                "session_id": active[0]["id"],
                "kind": active[0].get("kind", "artist"),
            },
        )

    config: dict[str, Any] = {
        "sources": _clean_list(req.sources) or ["songdew"],
        "categories": _clean_list(req.categories),
        "keyword": (req.keyword or "").strip(),
        "songdew_category": (req.songdew_category or "2").strip(),
        "max_opportunities": _clamp(req.max_opportunities, 1, 200),
        "max_resolve": _clamp(req.max_resolve, 0, 50),
        "max_web_pages": _clamp(req.max_web_pages, 0, 20),
        "max_per_query": _clamp(req.max_per_query, 1, 50),
        "verify_mx": req.verify_mx,
        "directory_urls": _clean_list(req.directory_urls),
        "community_niches": _clean_list(req.community_niches),
        "community_platforms": _clean_list(req.community_platforms),
        "skip_scraped": req.skip_scraped,
        "reset_history": req.reset_history,
        "history_path": req.history_path,
    }

    sid = live_events.create_session(loop=asyncio.get_running_loop(), config=config, kind="opportunity")
    excel_path = str(LIVE_DIR / f"opportunities_{sid}.xlsx")
    session = live_events.get_session(sid)
    if session is not None:
        session.excel_path = excel_path

    live_events.publish(sid, "start", percent=1, message="Live opportunity scrape starting…",
                        data={"config": {k: v for k, v in config.items() if k != "history_path"}})
    thread = threading.Thread(target=run_in_thread, args=(sid, config, excel_path),
                              name=f"live-opps-{sid}", daemon=True)
    _workers[sid] = thread
    thread.start()
    return {
        "session_id": sid,
        "excel_path": excel_path,
        "events_url": f"/api/opportunities/live/{sid}/events",
        "export_url": f"/api/opportunities/live/{sid}/export.xlsx",
        "config": config,
    }


@router.get("/sessions")
def list_sessions() -> dict[str, Any]:
    """Recent opportunity sessions, newest first (resume after a page refresh)."""
    reap_dead_workers()
    return {"sessions": [s for s in live_events.sessions() if s.get("kind") == "opportunity"]}


@router.get("/{sid}")
def get_session(sid: str) -> dict[str, Any]:
    snap = live_events.snapshot(sid)
    if snap is None or snap.get("kind") != "opportunity":
        raise HTTPException(status_code=404,
                            detail={"code": "NO_SESSION", "message": f"unknown opportunity session: {sid}"})
    return snap


@router.get("/{sid}/events")
async def events(sid: str) -> StreamingResponse:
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
    """Download the current 3-sheet workbook — works mid-run.

    Serves the authoritative cumulative workbook ``run_batch`` writes after each
    step. Falls back to the exact stashed export payload, then to the in-memory
    provider store, only when no file exists yet.
    """
    session = _require(sid)
    path = session.excel_path
    if path and Path(path).exists():
        data = Path(path).read_bytes()
    else:
        payload = live_events.export_payload(sid)
        if not payload.get("providers"):
            payload = {"providers": live_events.candidates(sid),
                       "opportunities": [], "emails": []}
        data = opp_export.export_opportunities_xlsx_bytes(payload)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="opportunities_{sid}.xlsx"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/{sid}/stop")
def stop(sid: str) -> dict[str, Any]:
    session = _require(sid)
    if session.status in live_events._TERMINAL:  # noqa: SLF001 — same package contract
        return {"id": sid, "status": session.status, "message": "session already finished"}
    session.stop_flag.set()
    live_events.publish(sid, "log", message="Stop requested — finishing the current step…")
    return {"id": sid, "status": session.status, "stopping": True}
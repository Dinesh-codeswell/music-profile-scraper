#!/usr/bin/env python
"""Launch the app and open the Live Scrape Studio in your browser.

The Live Scrape Studio (`/live`) streams every search, page fetch and extracted
contact over SSE while a batch runs, and mirrors the results into an Excel
workbook that can be downloaded at any point.

Usage (from the repo root, with the venv active):
    python run_live.py
    python run_live.py --port 8010
    python run_live.py --no-browser

This is a convenience wrapper around the same ASGI app used by
`uvicorn backend.app:app`; it just opens the right page for you.
"""
from __future__ import annotations

import argparse
import threading
import webbrowser


def _open(url: str, delay: float = 1.5) -> None:
    """Open the browser shortly after the server starts binding."""
    timer = threading.Timer(delay, lambda: webbrowser.open(url))
    timer.daemon = True
    timer.start()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Serve the app and open the Live Scrape Studio (/live)."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="auto-reload on code changes")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    parser.add_argument("--page", default="/live", help="page to open (default: /live)")
    args = parser.parse_args()

    try:
        import uvicorn
    except ImportError:  # pragma: no cover - dependency is in requirements.txt
        print("uvicorn is not installed. Run: pip install -r requirements.txt")
        return 1

    url = f"http://{args.host}:{args.port}{args.page}"
    print(f"Live Scrape Studio → {url}")
    if not args.no_browser:
        _open(url)

    uvicorn.run(
        "backend.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

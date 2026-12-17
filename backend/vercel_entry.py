"""Vercel entrypoint: imports the real app, or reports why it failed.

If backend.app crashes while importing on Vercel, the platform only shows
FUNCTION_INVOCATION_FAILED. This wrapper catches the import error and serves
the traceback on every route so the cause is visible in the browser.
"""
from __future__ import annotations

import platform
import sys
import traceback

try:
    from backend.app import app  # noqa: F401
except Exception:  # pragma: no cover - only hit on a broken deploy
    _tb = traceback.format_exc()
    print(_tb, file=sys.stderr, flush=True)

    from fastapi import FastAPI
    from fastapi.responses import PlainTextResponse

    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    def _import_failed(path: str) -> PlainTextResponse:
        return PlainTextResponse(
            f"backend.app failed to import\nPython {platform.python_version()} "
            f"on {platform.platform()}\n\n{_tb}",
            status_code=500,
        )

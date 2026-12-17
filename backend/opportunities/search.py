"""Resilient free web search for the opportunity module (DuckDuckGo via ddgs).

Self-contained so the opportunity module never imports the artist orchestration.
Mirrors the proven retry behaviour: ``backend="auto"`` rotates engines, and a
transient "No results found" / rate-limit / timeout is retried with backoff
(verified live — these are usually temporary IP blocks, not bad syntax). A query
that stays empty after retries returns ``[]``; other errors raise.
"""
from __future__ import annotations

import time
from typing import Any

from ddgs import DDGS
from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException

_MAX_RETRIES = 2


def web_search(query: str, max_results: int = 10, *, region: str = "us-en",
               backend: str = "auto", ddgs: DDGS | None = None) -> list[dict[str, Any]]:
    client = ddgs or DDGS()
    last_exc: Exception | None = None
    no_results = False
    for attempt in range(_MAX_RETRIES + 1):
        try:
            return client.text(query, max_results=max_results, region=region, backend=backend)
        except (RatelimitException, TimeoutException) as exc:
            last_exc, no_results = exc, False
        except DDGSException as exc:
            msg = str(exc).lower()
            if "no results" in msg:
                last_exc, no_results = exc, True
            elif any(t in msg for t in ("ratelimit", "rate limit", "202", "403", "too many")):
                last_exc, no_results = exc, False
            else:
                raise
        if attempt < _MAX_RETRIES:
            time.sleep(2.0 * (attempt + 1))
    if no_results:
        return []
    raise last_exc if last_exc else RuntimeError("search failed")
#!/usr/bin/env python3
"""
Quick capability probe for candidate external-social providers.

Goal: touch the real public surface of each candidate with one real artist
handle and see what it returns, how long it takes, and whether it is usable
as a free source of truth for follower counts / posts / profile data.

Runs live against the network. Not cached. Designed to be re-run.
"""
from __future__ import annotations

import json
import time
from typing import Any

results: list[dict[str, Any]] = []


def _record(name: str, ok: bool, payload: Any, duration_s: float, note: str = "") -> None:
    results.append({
        "name": name,
        "ok": ok,
        "payload": payload,
        "duration_s": round(duration_s, 3),
        "note": note,
    })


# ---------------------------------------------------------------------------
# SoundCloud — omkarcloud/soundcloud-scraper local API (free, self-hosted)
# ---------------------------------------------------------------------------
def probe_soundcloud() -> None:
    try:
        import requests as _requests
    except Exception as exc:
        _record("soundcloud-scraper", False, None, 0.0, f"requests not available: {exc}")
        return

    t0 = time.time()
    try:
        resp = _requests.get(
            "http://localhost:8000/tracks/details",
            params={"track": "https://soundcloud.com/billieeilish/ocean-eyes"},
            timeout=40,
        )
        payload = resp.json()
        _record(
            "soundcloud-scraper",
            ok=resp.ok,
            payload={
                "title": payload.get("title"),
                "artist": (payload.get("user") or {}).get("username"),
                "followers_count": (payload.get("user") or {}).get("followers_count"),
                "plays": (payload.get("stats") or {}).get("plays"),
                "is_verified": (payload.get("user") or {}).get("is_verified"),
            },
            duration_s=time.time() - t0,
            note=f"HTTP {resp.status_code}" + (f" — {resp.text[:200]}" if not resp.ok else ""),
        )
    except Exception as exc:
        _record("soundcloud-scraper", False, None, time.time() - t0, f"error: {exc}")


def probe_twscrape() -> None:
    try:
        import twscrape  # noqa: F401
    except Exception as exc:
        _record("twscrape", False, None, 0.0, f"twscrape not installed: {exc}")
        return

    _record(
        "twscrape",
        ok=True,
        payload={
            "installed": True,
            "surface": [
                "user_by_login(handle) -> User(followersCount, ...)",
                "user_by_id(id) -> User",
                "followers(user_id)",
                "following(user_id)",
                "user_tweets(user_id)",
                "search(query)",
            ],
            "auth_model": "browser cookies (auth_token + ct0); no official API key",
        },
        duration_s=0.0,
        note="No account cookies configured in this probe - profile fetch not executed here.",
    )


def probe_scweet() -> None:
    try:
        from Scweet import Scweet  # noqa: F401
    except Exception as exc:
        _record("Scweet", False, None, 0.0, f"Scweet not installed: {exc}")
        return

    _record(
        "Scweet",
        ok=True,
        payload={
            "installed": True,
            "surface": [
                "get_user_info([handles]) -> profiles with follower count + bio + verification",
                "get_profile_tweets",
                "get_followers / get_following / get_verified_followers",
                "search",
            ],
            "auth_model": "browser auth_token cookie; multi-account pooling + proxy support",
        },
        duration_s=0.0,
        note="No auth_token configured in this probe - profile fetch not executed here.",
    )


def run() -> None:
    probe_soundcloud()
    probe_twscrape()
    probe_scweet()

    print(json.dumps(results, indent=2, ensure_ascii=False))

    # Registry note for anyone re-running this file.
    print(
        "\nRegistry note: "
        "X/Twitter -> twscrape or Scweet (both need active X account cookies); "
        "SoundCloud -> soundcloud-scraper local API (no key, separate localhost process); "
        "not yet wired into the active resolve/fetch flow."
    )


if __name__ == "__main__":
    run()

"""Instagram reel engagement aggregation (median-based, verified).

Design constraint proven by live data: **mean is unsafe — median is mandatory.**
Verified ``prateekkuhad``: mean 48,007 plays vs median 2,468 (19.45x divergence
from one outlier reel); ``anirudhofficial``: 1.00x. Pinned reels are curated
back-catalogue hits and must be excluded (payload flags ``is_pinned``).

Verified reference values for regression tests:
- ``prateekkuhad`` → ``median_plays≈2468``, ``er_pct≈0.01``
- ``anirudhofficial`` → ``median_plays≈6_674_328``, ``er_pct≈3.67``
- ``arijitsingh`` page-1 → ``median_plays≈5_087_821`` with 3 pinned excluded
"""
from __future__ import annotations

import statistics

from .models import EngagementStats


def aggregate(reels: list[dict], followers: int | None, window: int = 10) -> EngagementStats:
    """Compute median-based engagement stats from a list of Instagram reels.

    Args:
        reels: raw reel dicts from ``instagram.users.get_reels``.
        followers: account follower count (exact int from ``get_profile``).
        window: number of non-pinned reels to consider (default 10).

    Returns:
        EngagementStats. When fewer than 5 reels have ``play_count`` the block
        renders empty (``median_plays`` stays ``None``) — this mirrors the
        product's omit-not-zero rule.
    """
    active = [r for r in reels if not r.get("is_pinned")]
    pinned = len(reels) - len(active)
    window_reels = active[:window]

    plays = [
        r["stats"]["play_count"]
        for r in window_reels
        if (r.get("stats") or {}).get("play_count") is not None
    ]
    likes = [
        r["stats"]["like_count"]
        for r in window_reels
        if (r.get("stats") or {}).get("like_count") is not None
    ]
    comments = [
        r["stats"].get("comment_count")
        for r in window_reels
        if (r.get("stats") or {}).get("comment_count") is not None
    ]

    if len(plays) < 5:
        return EngagementStats(reels_analyzed=len(plays), pinned_excluded=pinned)

    med_likes = statistics.median(likes) if likes else 0
    med_comments = statistics.median(comments) if comments else 0
    er = round((med_likes + med_comments) / followers * 100, 2) if followers else None

    return EngagementStats(
        median_plays=int(statistics.median(plays)),
        median_likes=int(med_likes),
        median_comments=int(med_comments),
        er_pct=er,
        reels_analyzed=len(plays),
        pinned_excluded=pinned,
    )

#!/usr/bin/env python
"""Discover opportunity providers and scrape their public contact emails.

A module separate from artist discovery: it finds the people/organisations who
*post* music opportunities (playlist curators, online radios, magazines, IG
feature pages, podcasts, YouTube channels) and extracts their contact emails.

Usage (from the repo root, with the venv active):
    python run_opportunities.py --excel opportunities.xlsx
    python run_opportunities.py --source songdew --category radio_play --verify-mx
    python run_opportunities.py --source songdew directories community --resolve --excel opps.xlsx
    python run_opportunities.py --skip-scraped --excel opportunities.xlsx

Songdew exposes each provider's email directly (no waterfall needed). Re-running
with --skip-scraped filters providers already in data/opportunity_history.json;
use --reset-history to start fresh. Free sources only — no logins/keys/CAPTCHA.
"""
import sys

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass

from backend.cli import main

if __name__ == "__main__":
    sys.argv = ["artist-studio", "opportunities", *sys.argv[1:]]
    main()
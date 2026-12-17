#!/usr/bin/env python
"""Sequential opportunity batch: every niche category, one by one, into one Excel.

Runs the opportunity pipeline per Songdew niche category (playlist, radio_play,
publication, …) and optionally the directory/community adapters, accumulating
providers + emails into a single workbook and a persistent provider history.
Re-running skips already-scraped providers, so each run surfaces fresh contacts.

Usage (from the repo root, with the venv active):
    python run_opportunity_batch.py --excel opportunities.xlsx
    python run_opportunity_batch.py --category playlist radio_play publication --verify-mx
    python run_opportunity_batch.py --source songdew directories community --excel opps.xlsx
    python run_opportunity_batch.py --reset-history --excel opportunities.xlsx

Songdew publishes new opportunities every Wednesday — schedule this weekly
(e.g. a cron job) to keep the contact list fresh. Free sources only.
"""
import sys

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass

from backend.opportunities.batch import main

if __name__ == "__main__":
    raise SystemExit(main())
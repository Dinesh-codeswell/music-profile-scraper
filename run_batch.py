#!/usr/bin/env python
"""Run the full artist-discovery batch: every keyword category, one by one.

Search → scrape (emails + socials) → filter already-scraped → accumulate into a
single Excel, then move to the next keyword until all are done. Spotify,
Instagram and Twitter are weighted highest (processed first, larger budget).

Usage (from the repo root, with the venv active):
    python run_batch.py --location India --cities Mumbai Bangalore --max-total 50
    python run_batch.py --excel artists.xlsx --reset-history
    python run_batch.py --category spotify instagram twitter --max-total 30

Re-running skips artists already scraped (persistent data/scrape_history.json);
use --reset-history to start fresh.
"""
from backend.batch_runner import main

if __name__ == "__main__":
    raise SystemExit(main())
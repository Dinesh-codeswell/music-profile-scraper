#!/usr/bin/env python
"""Merge a fresh artist-batch workbook into the cumulative master Excel.

The batch runner rewrites its own workbook from empty each run (the persistent
scrape history is the cross-run memory). This helper folds a new run's artists
and emails into the master sheet so it grows over time instead of being replaced:

- Artists are deduped by Profile URL (fallback: name + source platform).
- Emails are deduped by (Artist Name, Email) pair.
- Existing master rows are kept first; only genuinely new rows are appended.

Usage (from the repo root, with the venv active):
    python merge_artists_excel.py --new artists_new_run.xlsx
    python merge_artists_excel.py --master artists_full.xlsx --new run1.xlsx run2.xlsx
"""
from __future__ import annotations

import argparse
import sys

from openpyxl import Workbook, load_workbook

from backend.export_excel import _ARTIST_COLUMNS, _EMAIL_COLUMNS, _write_sheet


def _rows(path: str, sheet: str, columns) -> list[dict]:
    wb = load_workbook(path, read_only=True, data_only=True)
    if sheet not in wb.sheetnames:
        wb.close()
        return []
    ws = wb[sheet]
    wanted = [h for h, _w in columns]
    rows_iter = ws.iter_rows(values_only=True)
    header = next(rows_iter, None)
    if not header:
        wb.close()
        return []
    # Map by the file's own header names so older/sparser schemas align correctly.
    idx = {str(h): i for i, h in enumerate(header) if h is not None}
    out: list[dict] = []
    for raw in rows_iter:
        if raw is None or all(v in (None, "") for v in raw):
            continue
        row = {}
        for h in wanted:
            i = idx.get(h)
            val = raw[i] if i is not None and i < len(raw) else None
            row[h] = val if val is not None else ""
        out.append(row)
    wb.close()
    return out


def _artist_key(row: dict) -> str:
    url = (row.get("Profile URL") or "").strip().lower()
    if url:
        return f"url:{url}"
    return f"name:{(row.get('Artist Name') or '').strip().lower()}|{(row.get('Source Platform') or '').strip().lower()}"


def _email_key(row: dict) -> str:
    return f"{(row.get('Artist Name') or '').strip().lower()}|{(row.get('Email') or '').strip().lower()}"


def merge(master: str, new_paths: list[str]) -> dict:
    artists = _rows(master, "Artists", _ARTIST_COLUMNS)
    emails = _rows(master, "Emails", _EMAIL_COLUMNS)
    by_a = {_artist_key(r): r for r in artists}
    seen_e = {_email_key(r) for r in emails}
    added_a = added_e = backfilled = 0
    # Fields where a longer/newer value is richer (full bio vs partial snippet).
    richer = {"Bio", "Snippet", "Emails", "Social Links", "Email Sources"}
    for path in new_paths:
        for r in _rows(path, "Artists", _ARTIST_COLUMNS):
            k = _artist_key(r)
            cur = by_a.get(k)
            if cur is None:
                by_a[k] = r
                artists.append(r)
                added_a += 1
                continue
            changed = False
            for h, _w in _ARTIST_COLUMNS:
                nv = r.get(h) or ""
                if not nv:
                    continue
                ov = cur.get(h) or ""
                if not ov or (h in richer and len(str(nv)) > len(str(ov))):
                    cur[h] = nv
                    changed = True
            if changed:
                backfilled += 1
        for r in _rows(path, "Emails", _EMAIL_COLUMNS):
            k = _email_key(r)
            if k not in seen_e:
                seen_e.add(k)
                emails.append(r)
                added_e += 1
    wb = Workbook()
    ws_a = wb.active
    ws_a.title = "Artists"
    _write_sheet(ws_a, _ARTIST_COLUMNS, artists)
    _write_sheet(wb.create_sheet("Emails"), _EMAIL_COLUMNS, emails)
    wb.save(master)
    return {"master": master, "artists_total": len(artists), "emails_total": len(emails),
            "artists_added": added_a, "emails_added": added_e, "artists_backfilled": backfilled}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Merge new artist-batch workbooks into the master Excel")
    p.add_argument("--master", default="artists_full.xlsx", metavar="PATH")
    p.add_argument("--new", nargs="+", required=True, metavar="PATH")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass
    summary = merge(args.master, args.new)
    print(f"== Merged into {summary['master']}: +{summary['artists_added']} artists, "
          f"+{summary['emails_added']} emails, {summary['artists_backfilled']} backfilled "
          f"| total {summary['artists_total']} artists, {summary['emails_total']} emails", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
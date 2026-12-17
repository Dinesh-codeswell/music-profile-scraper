"""Excel export for discovered artists — name, social links, emails, source.

Turns a ``artist_discovery.discover_artists`` result (optionally enriched) into
an ``.xlsx`` workbook with two sheets:

- **Artists** — one row per lead: artist name, the platform it was extracted
  from (spotify / twitter / bandcamp / linkinbio / …), profile URL, aggregated
  social links, emails, email sources, top contact role, location, snippet and
  the query that surfaced it.
- **Emails** — one row per (artist, address) for outreach granularity: email,
  role, score, the platform(s) it was found on, provenance URL(s), and the
  discovery source platform.

Uses ``openpyxl`` (already in the venv). Pure functions: ``build_export_rows``
returns plain dicts (testable without writing a file); ``export_xlsx`` writes
the styled workbook. No network access.
"""
from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

_ARTIST_COLUMNS = [
    ("Artist Name", 28),
    ("Source Platform", 16),
    ("Profile URL", 42),
    ("Social Links", 50),
    ("Emails", 38),
    ("Email Sources", 24),
    ("Top Role", 12),
    ("Location", 18),
    ("Snippet", 50),
    ("Matched Query", 50),
    ("Bio", 60),
    ("Monthly Listeners", 16),
    ("Tier", 12),
]

_EMAIL_COLUMNS = [
    ("Artist Name", 28),
    ("Email", 38),
    ("Role", 12),
    ("Score", 8),
    ("Found On", 26),
    ("Provenance URLs", 55),
    ("Discovery Source", 16),
]

_HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_WRAP = Alignment(wrap_text=True, vertical="top")


def _email_sources(emails: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for e in emails:
        for s in e.get("sources") or []:
            p = s.get("platform")
            if p and p not in seen:
                seen.append(p)
    return seen


def build_export_rows(result: dict[str, Any]) -> list[dict[str, Any]]:
    """One dict per candidate, keyed by the Artists-sheet column headers."""
    rows: list[dict[str, Any]] = []
    for c in result.get("candidates") or []:
        enr = c.get("enrichment") or {}
        emails = enr.get("emails") or []
        socials = enr.get("socials") or []
        if not socials:
            socials = [c.get("url")] if c.get("url") else []
        rows.append({
            "Artist Name": enr.get("name") or c.get("name") or "",
            "Source Platform": c.get("platform") or "",
            "Profile URL": c.get("url") or "",
            "Social Links": "\n".join(dict.fromkeys(socials)),
            "Emails": "\n".join(e["email"] for e in emails),
            "Email Sources": ", ".join(_email_sources(emails)),
            "Top Role": emails[0]["role"] if emails else "",
            "Location": enr.get("location") or "",
            "Snippet": c.get("snippet") or "",
            "Matched Query": c.get("matched_query") or "",
            "Bio": enr.get("bio") or "",
            "Monthly Listeners": enr.get("monthly_listeners") if enr.get("monthly_listeners") is not None else "",
            "Tier": enr.get("tier") or "",
        })
    return rows


def build_email_rows(result: dict[str, Any]) -> list[dict[str, Any]]:
    """One dict per (artist, email) for the Emails sheet."""
    rows: list[dict[str, Any]] = []
    for c in result.get("candidates") or []:
        enr = c.get("enrichment") or {}
        name = enr.get("name") or c.get("name") or ""
        for e in enr.get("emails") or []:
            sources = e.get("sources") or []
            rows.append({
                "Artist Name": name,
                "Email": e.get("email") or "",
                "Role": e.get("role") or "",
                "Score": e.get("score") or 0,
                "Found On": ", ".join(dict.fromkeys(s.get("platform") for s in sources if s.get("platform"))),
                "Provenance URLs": "\n".join(dict.fromkeys(s.get("url") for s in sources if s.get("url"))),
                "Discovery Source": c.get("platform") or "",
            })
    return rows


def _write_sheet(ws, columns: list[tuple[str, int]], rows: list[dict[str, Any]]) -> None:
    for col, (header, width) in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = width
    for r, row in enumerate(rows, start=2):
        for col, (header, _width) in enumerate(columns, start=1):
            cell = ws.cell(row=r, column=col, value=row.get(header, ""))
            cell.alignment = _WRAP
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{max(len(rows) + 1, 1)}"


def _build_workbook(result: dict[str, Any]) -> Workbook:
    """Assemble the styled Artists + Emails workbook (shared by file/bytes export)."""
    wb = Workbook()
    ws_artists = wb.active
    ws_artists.title = "Artists"
    _write_sheet(ws_artists, _ARTIST_COLUMNS, build_export_rows(result))
    _write_sheet(wb.create_sheet("Emails"), _EMAIL_COLUMNS, build_email_rows(result))
    return wb


def export_xlsx(result: dict[str, Any], filepath: str) -> dict[str, Any]:
    """Write the Artists + Emails workbook to ``filepath``. Returns a summary."""
    artist_rows = build_export_rows(result)
    email_rows = build_email_rows(result)
    _build_workbook(result).save(filepath)
    return {
        "filepath": filepath,
        "artist_rows": len(artist_rows),
        "email_rows": len(email_rows),
        "sheets": ["Artists", "Emails"],
    }


def export_xlsx_bytes(result: dict[str, Any]) -> bytes:
    """Return the workbook as in-memory .xlsx bytes (live dashboard download)."""
    buf = io.BytesIO()
    _build_workbook(result).save(buf)
    return buf.getvalue()
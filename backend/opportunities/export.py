"""Excel export for opportunity providers — Opportunities / Providers / Emails.

Three sheets:
- **Opportunities** — one row per posted opportunity (title, provider, niche,
  source, deadline, city, genres, exposed email, links).
- **Providers** — one row per distinct provider (contact target): emails, top
  role, resolved profiles, about, genres, opportunity count.
- **Emails** — one row per unique address (deduped across providers): role,
  score, provenance, the provider(s) it belongs to, optional MX status.

Reuses the artist exporter's styled-sheet writer. Pure row builders are
testable without writing a file; no network.
"""
from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook

from ..export_excel import _write_sheet

_OPP_COLUMNS = [
    ("Title", 50), ("Provider", 28), ("Category", 16), ("Source", 12),
    ("Deadline", 14), ("City", 18), ("Genres", 30), ("Provider Email", 34),
    ("Opportunity URL", 46), ("Apply URL", 40),
]
_PROVIDER_COLUMNS = [
    ("Provider", 28), ("Category", 16), ("Sources", 16), ("Emails", 38),
    ("Top Role", 12), ("Profiles", 50), ("Opportunities", 12), ("Genres", 30),
    ("City", 18), ("About", 60),
]
_EMAIL_COLUMNS = [
    ("Provider(s)", 32), ("Email", 38), ("Role", 12), ("Score", 8),
    ("Found On", 24), ("Provenance URLs", 55), ("MX", 12),
]


def _email_sources(emails: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for e in emails:
        for s in e.get("sources") or []:
            p = s.get("platform")
            if p and p not in seen:
                seen.append(p)
    return seen


def build_opportunity_rows(result: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for o in result.get("opportunities") or []:
        rows.append({
            "Title": o.get("title") or "",
            "Provider": o.get("provider_name") or "",
            "Category": o.get("category") or "",
            "Source": o.get("source") or "",
            "Deadline": o.get("deadline") or "",
            "City": o.get("city") or "",
            "Genres": ", ".join(o.get("genres") or []),
            "Provider Email": o.get("provider_email") or "",
            "Opportunity URL": o.get("url") or "",
            "Apply URL": o.get("apply_url") or "",
        })
    return rows


def build_provider_rows(result: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for p in result.get("providers") or []:
        emails = p.get("emails") or []
        profiles = p.get("profiles") or []
        rows.append({
            "Provider": p.get("name") or "",
            "Category": p.get("category") or "",
            "Sources": ", ".join(p.get("sources") or []),
            "Emails": "\n".join(e["email"] for e in emails),
            "Top Role": emails[0]["role"] if emails else "",
            "Profiles": "\n".join(dict.fromkeys(pr.get("url") for pr in profiles if pr.get("url"))),
            "Opportunities": len(p.get("opportunities") or []),
            "Genres": ", ".join(p.get("genres") or []),
            "City": p.get("city") or "",
            "About": p.get("about") or "",
        })
    return rows


def build_email_rows(result: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for e in result.get("emails") or []:
        sources = e.get("sources") or []
        mx = e.get("mx")
        mx_tag = ""
        if mx:
            mx_tag = "ok" if mx.get("mx_valid") else ("unknown" if mx.get("mx_valid") is None else "none")
        rows.append({
            "Provider(s)": ", ".join(e.get("providers") or []),
            "Email": e.get("email") or "",
            "Role": e.get("role") or "",
            "Score": e.get("score") or 0,
            "Found On": ", ".join(dict.fromkeys(s.get("platform") for s in sources if s.get("platform"))),
            "Provenance URLs": "\n".join(dict.fromkeys(s.get("url") for s in sources if s.get("url"))),
            "MX": mx_tag,
        })
    return rows


def _build_workbook(result: dict[str, Any]) -> Workbook:
    """Assemble the styled Opportunities + Providers + Emails workbook."""
    wb = Workbook()
    ws_opp = wb.active
    ws_opp.title = "Opportunities"
    _write_sheet(ws_opp, _OPP_COLUMNS, build_opportunity_rows(result))
    _write_sheet(wb.create_sheet("Providers"), _PROVIDER_COLUMNS, build_provider_rows(result))
    _write_sheet(wb.create_sheet("Emails"), _EMAIL_COLUMNS, build_email_rows(result))
    return wb


def export_opportunities_xlsx(result: dict[str, Any], filepath: str) -> dict[str, Any]:
    opp_rows = build_opportunity_rows(result)
    prov_rows = build_provider_rows(result)
    email_rows = build_email_rows(result)
    _build_workbook(result).save(filepath)
    return {
        "filepath": filepath,
        "opportunity_rows": len(opp_rows),
        "provider_rows": len(prov_rows),
        "email_rows": len(email_rows),
        "sheets": ["Opportunities", "Providers", "Emails"],
    }


def export_opportunities_xlsx_bytes(result: dict[str, Any]) -> bytes:
    """Return the 3-sheet workbook as in-memory .xlsx bytes (live dashboard download)."""
    buf = io.BytesIO()
    _build_workbook(result).save(buf)
    return buf.getvalue()
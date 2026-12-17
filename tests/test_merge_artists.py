"""Network-free tests for the cumulative artist Excel merge helper."""
from __future__ import annotations

import os
import tempfile
import unittest

from openpyxl import Workbook, load_workbook

import merge_artists_excel as m
from backend import export_excel


def _result(name, url, *, bio="", snippet="", emails=()):
    enr = {"name": name, "bio": bio, "socials": [url],
           "emails": [{"email": e, "role": "personal", "score": 10,
                       "sources": [{"platform": "instagram_bio", "url": url}]} for e in emails]}
    return {"candidates": [{"platform": "instagram", "url": url, "name": name,
                            "snippet": snippet, "matched_query": "q", "enrichment": enr}]}


def _write_old_schema(path, rows):
    """A legacy 10-column Artists workbook (no Bio column)."""
    cols = [c for c in export_excel._ARTIST_COLUMNS if c[0] != "Bio"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Artists"
    export_excel._write_sheet(ws, cols, rows)
    export_excel._write_sheet(wb.create_sheet("Emails"), export_excel._EMAIL_COLUMNS, [])
    wb.save(path)


class TestMerge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.master = os.path.join(self.tmp.name, "master.xlsx")
        self.new = os.path.join(self.tmp.name, "new.xlsx")

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_dedup(self):
        export_excel.export_xlsx(_result("A", "https://instagram.com/a/", emails=["a@gmail.com"]), self.master)
        export_excel.export_xlsx(_result("A", "https://instagram.com/a/", emails=["a@gmail.com"]), self.new)
        export_excel.export_xlsx(_result("B", "https://instagram.com/b/", emails=["b@gmail.com"]),
                                 os.path.join(self.tmp.name, "new2.xlsx"))
        s = m.merge(self.master, [self.new, os.path.join(self.tmp.name, "new2.xlsx")])
        self.assertEqual(s["artists_added"], 1)  # B only; A deduped
        self.assertEqual(s["artists_total"], 2)
        self.assertEqual(s["emails_total"], 2)

    def test_backfill_bio_for_matching_artist(self):
        export_excel.export_xlsx(_result("A", "https://instagram.com/a/", snippet="short"), self.master)
        export_excel.export_xlsx(_result("A", "https://instagram.com/a/", bio="Full biography " * 40,
                                         snippet="longer snippet " * 20), self.new)
        s = m.merge(self.master, [self.new])
        self.assertEqual(s["artists_added"], 0)
        self.assertEqual(s["artists_backfilled"], 1)
        wb = load_workbook(self.master)
        headers = [c.value for c in wb["Artists"][1]]
        bio_col = headers.index("Bio") + 1
        snip_col = headers.index("Snippet") + 1
        self.assertTrue(wb["Artists"].cell(row=2, column=bio_col).value.startswith("Full biography"))
        self.assertGreater(len(wb["Artists"].cell(row=2, column=snip_col).value), len("short"))

    def test_old_schema_master_aligns_by_header(self):
        _write_old_schema(self.master, [{
            "Artist Name": "Legacy", "Source Platform": "spotify",
            "Profile URL": "https://open.spotify.com/artist/legacy123456",
            "Social Links": "", "Emails": "old@gmail.com", "Email Sources": "spotify_bio",
            "Top Role": "personal", "Location": "", "Snippet": "old snippet", "Matched Query": "q",
        }])
        export_excel.export_xlsx(_result("New", "https://instagram.com/new/", bio="new bio",
                                         emails=["new@gmail.com"]), self.new)
        s = m.merge(self.master, [self.new])
        self.assertEqual(s["artists_total"], 2)
        wb = load_workbook(self.master)
        headers = [c.value for c in wb["Artists"][1]]
        self.assertIn("Bio", headers)
        rows = list(wb["Artists"].iter_rows(min_row=2, values_only=True))
        legacy = next(r for r in rows if r[0] == "Legacy")
        # legacy email preserved despite column-count mismatch
        self.assertIn("old@gmail.com", legacy[headers.index("Emails")])
        self.assertEqual(legacy[headers.index("Snippet")], "old snippet")


if __name__ == "__main__":
    unittest.main()
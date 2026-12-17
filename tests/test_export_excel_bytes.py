"""Network-free tests for the in-memory Excel bytes export (live download)."""
import io
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from backend import export_excel as ex

_RESULT = {"candidates": [
    {"platform": "spotify", "url": "https://open.spotify.com/artist/x", "name": "A",
     "enrichment": {"name": "A", "emails": [{"email": "a@b.com", "role": "booking", "score": 9,
                                            "sources": [{"platform": "website", "url": "https://a.com"}]}],
                    "socials": ["https://instagram.com/a"], "monthly_listeners": 12000, "tier": "emerging"}},
    {"platform": "bandcamp", "url": "https://b.bandcamp.com", "name": "B",
     "enrichment": {"name": "B", "emails": [], "socials": []}},
]}


class TestExcelBytes(unittest.TestCase):
    def test_bytes_loadable_with_both_sheets(self):
        data = ex.export_xlsx_bytes(_RESULT)
        self.assertIsInstance(data, bytes)
        wb = load_workbook(io.BytesIO(data))
        self.assertEqual(wb.sheetnames, ["Artists", "Emails"])
        self.assertEqual(wb["Artists"].max_row, 3)  # header + 2 artists
        self.assertEqual(wb["Emails"].max_row, 2)   # header + 1 email

    def test_bytes_match_file_export(self):
        with tempfile.TemporaryDirectory() as d:
            p = str(Path(d) / "out.xlsx")
            ex.export_xlsx(_RESULT, p)
            file_wb = load_workbook(p)
            bytes_wb = load_workbook(io.BytesIO(ex.export_xlsx_bytes(_RESULT)))
            for sheet in ("Artists", "Emails"):
                f = [[c.value for c in row] for row in file_wb[sheet].iter_rows()]
                b = [[c.value for c in row] for row in bytes_wb[sheet].iter_rows()]
                self.assertEqual(f, b)

    def test_empty_result(self):
        wb = load_workbook(io.BytesIO(ex.export_xlsx_bytes({"candidates": []})))
        self.assertEqual(wb["Artists"].max_row, 1)
        self.assertEqual(wb["Emails"].max_row, 1)


if __name__ == "__main__":
    unittest.main()
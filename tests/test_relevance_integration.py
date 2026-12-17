"""Network-free integration tests for the relevance gate wired into discovery,
export and the batch runner (Phase 0)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from openpyxl import load_workbook

from backend import artist_discovery as disc
from backend import batch_runner as br
from backend import relevance as rel
from backend.export_excel import build_export_rows, export_xlsx


def _results(ids):
    return [{"title": f"A{i}", "href": f"https://open.spotify.com/artist/{aid}", "body": ""}
            for i, aid in enumerate(ids)]


_LISTENERS = {"giant111aaa2": 45_000_000, "est222bbb333": 2_400_000,
              "mid333ccc444": 200_000, "emerg444ddd5": 10_000}


def _enr(cand, max_web_pages=4):
    lid = cand["id"]
    return {"name": lid, "socials": [], "emails": [], "location": None,
            "monthly_listeners": _LISTENERS.get(lid), "world_rank": None, "genres": [],
            "emails_result": None}


def _ddgs(lists):
    inst = MagicMock()
    inst.text.side_effect = lists
    return MagicMock(return_value=inst)


class TestDiscoveryGate(unittest.TestCase):
    def _run(self, **kw):
        ids = list(_LISTENERS)
        with patch.object(disc, "DDGS", _ddgs([_results(ids)])), \
             patch.object(disc, "_enrich_candidate", side_effect=_enr), \
             patch.object(disc.time, "sleep"):
            return disc.discover_artists("", location="India", categories=("spotify",),
                                         enrich=True, max_enrich=10, **kw)

    def test_gate_drops_giant_and_established_keeps_mid_emerging(self):
        out = self._run(max_listeners=500_000)
        names = {c["enrichment"]["name"] for c in out["candidates"]}
        self.assertEqual(names, {"mid333ccc444", "emerg444ddd5"})
        self.assertEqual(out["filtered_out"], 2)
        self.assertEqual(out["counts"]["spotify"], 2)
        self.assertTrue(any("Relevance gate" in n for n in out["notes"]))

    def test_tier_labels_attached(self):
        out = self._run(max_listeners=500_000)
        tiers = {c["enrichment"]["name"]: c["enrichment"]["tier"] for c in out["candidates"]}
        self.assertEqual(tiers["mid333ccc444"], "mid")
        self.assertEqual(tiers["emerg444ddd5"], "emerging")
        self.assertTrue(all(c["enrichment"]["relevant"] for c in out["candidates"]))

    def test_gate_off_keeps_everyone(self):
        out = self._run(max_listeners=None)
        self.assertEqual(len(out["candidates"]), 4)
        self.assertEqual(out["filtered_out"], 0)

    def test_tighter_ceiling_drops_mid(self):
        out = self._run(max_listeners=100_000)
        names = {c["enrichment"]["name"] for c in out["candidates"]}
        self.assertEqual(names, {"emerg444ddd5"})

    def test_genre_gate_drops_playback(self):
        def enr_genre(cand, max_web_pages=4):
            e = _enr(cand, max_web_pages)
            e["monthly_listeners"] = 5_000
            e["genres"] = ["playback singer"]
            return e
        with patch.object(disc, "DDGS", _ddgs([_results(["giant111aaa2"])])), \
             patch.object(disc, "_enrich_candidate", side_effect=enr_genre), \
             patch.object(disc.time, "sleep"):
            out = disc.discover_artists("", location="India", categories=("spotify",),
                                        enrich=True, max_enrich=5, max_listeners=500_000)
        self.assertEqual(out["candidates"], [])
        self.assertEqual(out["filtered_out"], 1)


class TestExportColumns(unittest.TestCase):
    def test_monthly_listeners_and_tier_exported(self):
        result = {"candidates": [{"platform": "spotify", "url": "u", "name": "N",
                                  "enrichment": {"name": "N", "emails": [], "socials": [],
                                                 "monthly_listeners": 229_677, "tier": "mid"}}]}
        row = build_export_rows(result)[0]
        self.assertEqual(row["Monthly Listeners"], 229_677)
        self.assertEqual(row["Tier"], "mid")

    def test_workbook_has_new_headers(self):
        with tempfile.TemporaryDirectory() as d:
            p = str(Path(d) / "o.xlsx")
            export_xlsx({"candidates": [{"platform": "spotify", "url": "u", "name": "N",
                                         "enrichment": {"name": "N", "emails": [], "monthly_listeners": 10_000, "tier": "emerging"}}]}, p)
            wb = load_workbook(p)
            headers = [c.value for c in wb["Artists"][1]]
            self.assertIn("Monthly Listeners", headers)
            self.assertIn("Tier", headers)


class TestBatchRunnerGate(unittest.TestCase):
    def test_default_ceiling_passed_to_discovery(self):
        with tempfile.TemporaryDirectory() as d:
            mock = MagicMock(return_value={"candidates": [], "counts": {}, "errors": [], "notes": [], "filtered_out": 0})
            with patch.object(br, "discover_artists", mock):
                br.run_batch(categories=("spotify",), excel_path=str(Path(d) / "o.xlsx"),
                             history_path=str(Path(d) / "h.json"), progress=lambda s: None)
            self.assertEqual(mock.call_args.kwargs["max_listeners"], rel.DEFAULT_LISTENER_CEILING)

    def test_gate_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as d:
            mock = MagicMock(return_value={"candidates": [], "counts": {}, "errors": [], "notes": [], "filtered_out": 0})
            with patch.object(br, "discover_artists", mock):
                br.run_batch(categories=("spotify",), excel_path=str(Path(d) / "o.xlsx"),
                             history_path=str(Path(d) / "h.json"), progress=lambda s: None, max_listeners=None)
            self.assertIsNone(mock.call_args.kwargs["max_listeners"])


if __name__ == "__main__":
    unittest.main()
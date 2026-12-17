"""Network-free tests for the sequential batch runner + Twitter category."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from openpyxl import load_workbook

from backend import artist_discovery as disc
from backend import batch_runner as br
from backend import scrape_history as sh


def _res(cands, recorded=0, skipped=0, total=0):
    return {"candidates": cands, "counts": {}, "errors": [], "notes": [],
            "history": {"skipped": skipped, "recorded": recorded, "total": total}}


def _cand(platform, ident, enriched=False):
    c = {"platform": platform, "id": ident if platform == "spotify" else None,
         "handle": None if platform == "spotify" else ident,
         "url": f"https://{platform}.com/{ident}", "name": ident}
    if enriched:
        c["enrichment"] = {"name": ident, "socials": [],
                           "emails": [{"email": f"{ident}@x.com", "role": "personal", "score": 10,
                                       "sources": [{"platform": "spotify_bio", "url": "u"}]}]}
    return c


class TestTwitterCategory(unittest.TestCase):
    def test_twitter_queries_present(self):
        qs = disc.build_curated_queries(location="India", categories=("twitter",))
        self.assertTrue(qs)
        self.assertTrue(all(q["category"] == "twitter" for q in qs))
        self.assertTrue(any("site:x.com" in q["query"] for q in qs))
        self.assertIn("twitter", disc._CURATED_CATEGORIES)


class TestWeightOrdering(unittest.TestCase):
    def test_high_value_platforms_first(self):
        ordered = br._ordered_categories(None, br.PLATFORM_WEIGHTS)
        self.assertEqual(ordered[0], "spotify")
        self.assertEqual(set(ordered[:3]), {"spotify", "instagram", "twitter"})
        self.assertLess(ordered.index("spotify"), ordered.index("soundcloud"))
        self.assertLess(ordered.index("twitter"), ordered.index("genre_regional"))
        self.assertNotIn("curated_lists", ordered)  # article mining dropped from default rotation

    def test_custom_categories_still_weight_ordered(self):
        ordered = br._ordered_categories(["soundcloud", "spotify", "bandcamp"], br.PLATFORM_WEIGHTS)
        self.assertEqual(ordered[0], "spotify")


class TestRunBatch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.excel = str(Path(self._tmp.name) / "out.xlsx")
        self.hist = str(Path(self._tmp.name) / "hist.json")

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, mock, **kw):
        defaults = dict(categories=("spotify",), excel_path=self.excel, history_path=self.hist,
                        progress=lambda s: None)
        defaults.update(kw)
        with patch.object(br, "discover_artists", mock):
            return br.run_batch(**defaults)

    def test_weight_scaled_budgets_and_order(self):
        mock = MagicMock(return_value=_res([]))
        self._run(mock, categories=("spotify", "soundcloud"), base_per_query=15, base_enrich=10, max_total=50)
        calls = mock.call_args_list
        self.assertEqual(calls[0].kwargs["categories"], ("spotify",))
        self.assertEqual(calls[0].kwargs["max_per_query"], 50)   # 15×4 capped at 50
        self.assertEqual(calls[0].kwargs["max_enrich"], 40)      # 10×4
        self.assertEqual(calls[1].kwargs["categories"], ("soundcloud",))
        self.assertEqual(calls[1].kwargs["max_per_query"], 15)   # 15×1
        self.assertEqual(calls[1].kwargs["max_enrich"], 10)
        self.assertTrue(all(c.kwargs["skip_scraped"] for c in calls))

    def test_global_cap_exhausts_enrichment(self):
        first = _res([_cand("spotify", f"a{i}", enriched=True) for i in range(5)], recorded=5, total=5)
        mock = MagicMock(side_effect=[first, _res([])])
        out = self._run(mock, categories=("spotify", "instagram"), base_enrich=10, max_total=5)
        self.assertEqual(mock.call_args_list[0].kwargs["max_enrich"], 5)  # capped by remaining
        self.assertTrue(mock.call_args_list[0].kwargs["enrich"])
        self.assertFalse(mock.call_args_list[1].kwargs["enrich"])         # budget exhausted
        self.assertEqual(mock.call_args_list[1].kwargs["max_enrich"], 0)
        self.assertEqual(out["total_artists"], 5)

    def test_excel_accumulates_and_dedupes(self):
        cat1 = _res([_cand("spotify", "A"), _cand("spotify", "B")])
        cat2 = _res([_cand("spotify", "B"), _cand("bandcamp", "C")])  # B is a dup
        mock = MagicMock(side_effect=[cat1, cat2])
        out = self._run(mock, categories=("spotify", "bandcamp"))
        self.assertEqual(out["total_artists"], 3)
        wb = load_workbook(self.excel)
        self.assertEqual(wb["Artists"].max_row, 4)  # header + 3 unique artists

    def test_reset_history_clears_store(self):
        h = sh.load(self.hist)
        sh.record(h, _cand("spotify", "old"), None)
        sh.save(self.hist, h)
        self.assertEqual(sh.count(sh.load(self.hist)), 1)
        self._run(MagicMock(return_value=_res([])), reset_history=True)
        self.assertEqual(sh.count(sh.load(self.hist)), 0)

    def test_error_isolation(self):
        mock = MagicMock(side_effect=[RuntimeError("boom"), _res([_cand("soundcloud", "ok")])])
        out = self._run(mock, categories=("spotify", "soundcloud"))
        self.assertEqual(len(out["errors"]), 1)
        self.assertIn("spotify", out["errors"][0])
        self.assertEqual(out["total_artists"], 1)  # soundcloud still processed
        self.assertEqual(len(out["categories"]), 2)

    def test_max_artists_caps_total_rows(self):
        cat1 = _res([_cand("spotify", "A"), _cand("spotify", "B"), _cand("spotify", "C")])
        cat2 = _res([_cand("bandcamp", "D"), _cand("bandcamp", "E")])
        mock = MagicMock(side_effect=[cat1, cat2])
        out = self._run(mock, categories=("spotify", "bandcamp"), max_artists=2)
        self.assertEqual(out["total_artists"], 2)  # hard row cap, not enrichment budget
        wb = load_workbook(self.excel)
        self.assertEqual(wb["Artists"].max_row, 3)  # header + 2

    def test_result_exposes_full_candidate_set(self):
        """The live dashboard exports from result['candidates'] — it must be the
        same full lead set (enriched + unenriched) the CLI sheet writes."""
        cat1 = _res([_cand("spotify", "A", enriched=True), _cand("bandcamp", "B")])
        mock = MagicMock(return_value=cat1)
        out = self._run(mock, categories=("spotify",))
        self.assertEqual(len(out["candidates"]), 2)
        self.assertEqual(out["total_artists"], len(out["candidates"]))
        wb = load_workbook(self.excel)
        self.assertEqual(wb["Artists"].max_row, len(out["candidates"]) + 1)


class TestProgress(unittest.TestCase):
    def test_default_progress_flushes(self):
        import io
        buf = io.StringIO()
        with patch.object(br.sys, "stdout", buf):
            br._flush_print("hello-live")
        self.assertIn("hello-live", buf.getvalue())

    def test_progress_reported_per_category(self):
        msgs = []
        with tempfile.TemporaryDirectory() as d:
            mock = MagicMock(side_effect=[_res([_cand("spotify", "A")]), _res([_cand("bandcamp", "B")])])
            with patch.object(br, "discover_artists", mock):
                br.run_batch(categories=("spotify", "bandcamp"), excel_path=str(Path(d) / "o.xlsx"),
                             history_path=str(Path(d) / "h.json"), progress=msgs.append)
        self.assertTrue(any("Batch:" in m for m in msgs))
        self.assertTrue(any("[spotify]" in m for m in msgs))
        self.assertTrue(any("[bandcamp]" in m for m in msgs))
        self.assertTrue(any("Done:" in m for m in msgs))


if __name__ == "__main__":
    unittest.main()
"""Network-free tests for the target-new-artists repeat-round workflow and the
parameter-honoring fixes (no silent truncation, no form clobber on start)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend import artist_discovery as disc
from backend import batch_runner as br


def _res(cands, recorded=0, skipped=0, total=0):
    return {"candidates": cands, "counts": {}, "errors": [], "notes": [],
            "history": {"skipped": skipped, "recorded": recorded, "total": total}}


def _cand(ident):
    return {"platform": "spotify", "id": ident, "handle": None,
            "url": f"https://open.spotify.com/artist/{ident}", "name": ident}


_SPOTIFY_RESULT = {"href": "https://open.spotify.com/artist/1CGbcdGB3aFFUCjaJimwER",
                   "title": "Rahgir — Spotify", "body": "indie"}


class TestQueryVariant(unittest.TestCase):
    def test_variant_diversifies_spotify_queries(self):
        q0 = disc.build_curated_queries(location="India", categories=("spotify",), variant=0)
        q1 = disc.build_curated_queries(location="India", categories=("spotify",), variant=1)
        self.assertTrue(q0 and q1)
        self.assertNotEqual([q["query"] for q in q0], [q["query"] for q in q1])

    def test_variant_zero_is_unchanged_default(self):
        a = disc.build_curated_queries(location="India", categories=("spotify",))
        b = disc.build_curated_queries(location="India", categories=("spotify",), variant=0)
        self.assertEqual([q["query"] for q in a], [q["query"] for q in b])

    def test_single_genre_few_cities_no_query_repeats_across_rounds(self):
        # The user's exact narrow config: one genre + 3 cities. Every round must
        # search genuinely different queries, else history skips the same anchors.
        cfg = dict(location="India", cities=["Gurugram", "Delhi", "Mumbai"],
                   genres=["indie pop"], categories=("spotify",))
        per_variant = [[q["query"] for q in disc.build_curated_queries(variant=v, **cfg)]
                       for v in (0, 1, 2)]
        allq = [q for qs in per_variant for q in qs]
        # Broadened surface: each round runs well beyond the original 4 anchors
        # so a spotify-only run can still reach the target on fresh profiles.
        for qs in per_variant:
            self.assertGreater(len(qs), 4)
        self.assertEqual(len(allq), len(set(allq)))

    def test_discover_forwards_variant(self):
        captured = {}

        def fake_build(**kw):
            captured.update(kw)
            return []

        with patch.object(disc, "build_curated_queries", fake_build), \
             patch.object(disc, "DDGS"):
            disc.discover_artists("", location="India", categories=("spotify",), variant=3)
        self.assertEqual(captured.get("variant"), 3)


class TestTargetLoop(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.excel = str(Path(self._tmp.name) / "out.xlsx")
        self.hist = str(Path(self._tmp.name) / "hist.json")

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, mock, **kw):
        defaults = dict(categories=("spotify",), excel_path=self.excel, history_path=self.hist,
                        progress=lambda s: None, include_directory=False)
        defaults.update(kw)
        with patch.object(br, "discover_artists", mock):
            return br.run_batch(**defaults)

    def test_target_zero_runs_single_round(self):
        mock = MagicMock(return_value=_res([_cand("A")]))
        out = self._run(mock, target_new=0, max_rounds=10)
        self.assertEqual(mock.call_count, 1)  # one category, one round
        self.assertEqual(out["total_artists"], 1)

    def test_loops_until_target_new_rows(self):
        # Each round surfaces 2 fresh artists; target 5 -> needs 3 rounds.
        counter = {"n": 0}

        def fake(*_a, **kw):
            base = counter["n"]
            counter["n"] += 2
            return _res([_cand(f"a{base}"), _cand(f"a{base + 1}")])

        mock = MagicMock(side_effect=fake)
        out = self._run(mock, target_new=5, max_rounds=10, stall_limit=3)
        self.assertGreaterEqual(out["total_artists"], 5)
        self.assertEqual(mock.call_count, 3)
        self.assertTrue(out["target_met"])
        # variant advances per round so queries diversify
        variants = [c.kwargs.get("variant") for c in mock.call_args_list]
        self.assertEqual(variants, [0, 1, 2])

    def test_stall_limit_stops_when_no_new(self):
        # First round yields 2, every later round yields nothing new.
        calls = {"n": 0}

        def fake(*_a, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return _res([_cand("A"), _cand("B")])
            return _res([])

        mock = MagicMock(side_effect=fake)
        out = self._run(mock, target_new=100, max_rounds=20, stall_limit=2)
        self.assertEqual(out["total_artists"], 2)
        self.assertFalse(out["target_met"])
        # round0 (2 new) + 2 zero-new rounds = 3 calls, then exhausted stop
        self.assertEqual(mock.call_count, 3)

    def test_stop_check_breaks_loop(self):
        stops = {"n": 0}

        def stop():
            stops["n"] += 1
            return stops["n"] > 2  # allow first round, then stop

        def fake(*_a, **kw):
            return _res([_cand(f"a{kw.get('variant', 0)}")])

        mock = MagicMock(side_effect=fake)
        out = self._run(mock, target_new=100, max_rounds=20, stop_check=stop)
        self.assertTrue(out["stopped"])
        self.assertLess(mock.call_count, 20)

    def test_max_rounds_bounds_loop(self):
        mock = MagicMock(return_value=_res([]))  # never any new artists
        out = self._run(mock, target_new=100, max_rounds=4, stall_limit=99)
        self.assertEqual(mock.call_count, 4)
        self.assertFalse(out["target_met"])

    def test_max_artists_caps_rows_in_target_mode(self):
        counter = {"n": 0}

        def fake(*_a, **kw):
            base = counter["n"]
            counter["n"] += 3
            return _res([_cand(f"a{base}"), _cand(f"a{base + 1}"), _cand(f"a{base + 2}")])

        mock = MagicMock(side_effect=fake)
        out = self._run(mock, target_new=100, max_rounds=20, max_artists=4)
        self.assertEqual(out["total_artists"], 4)


class TestEnrichCapHonored(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.excel = str(Path(self._tmp.name) / "out.xlsx")
        self.hist = str(Path(self._tmp.name) / "hist.json")

    def tearDown(self):
        self._tmp.cleanup()

    def test_large_enrich_budget_not_capped_at_50(self):
        mock = MagicMock(return_value=_res([]))
        with patch.object(br, "discover_artists", mock):
            br.run_batch(categories=("spotify",), excel_path=self.excel, history_path=self.hist,
                         progress=lambda s: None, include_directory=False,
                         base_enrich=1000, max_total=1000)
        # 1000×weight4 bounded only by the global remaining budget (1000), not 50.
        self.assertEqual(mock.call_args_list[0].kwargs["max_enrich"], 1000)
        self.assertTrue(mock.call_args_list[0].kwargs["enrich"])

    def test_per_query_still_engine_capped_at_50(self):
        mock = MagicMock(return_value=_res([]))
        with patch.object(br, "discover_artists", mock):
            br.run_batch(categories=("spotify",), excel_path=self.excel, history_path=self.hist,
                         progress=lambda s: None, include_directory=False, base_per_query=50)
        self.assertEqual(mock.call_args_list[0].kwargs["max_per_query"], 50)


class TestLiveApiHonorsConfig(unittest.TestCase):
    def setUp(self):
        from backend import live_events as le
        le.reset()

    def test_start_does_not_truncate_user_budgets(self):
        import time
        from fastapi.testclient import TestClient
        from backend import live_api
        from backend.app import app
        captured = {}

        def fake(**kw):
            captured.update(kw)
            return {"total_artists": 0}

        with patch.object(live_api.batch_runner, "run_batch", side_effect=fake):
            with TestClient(app) as c:
                r = c.post("/api/live/start", json={
                    "include_directory": False, "base_enrich": 1000,
                    "max_total": 1000, "max_artists": 1000, "max_web_pages": 20,
                    "target_new": 100, "max_rounds": 12})
                self.assertEqual(r.status_code, 200)
                cfg = r.json()["config"]
                sid = r.json()["session_id"]
                end = time.time() + 5
                while time.time() < end and not captured:
                    time.sleep(0.02)
        self.assertEqual(cfg["base_enrich"], 1000)
        self.assertEqual(cfg["max_total"], 1000)
        self.assertEqual(cfg["max_artists"], 1000)
        self.assertEqual(cfg["max_web_pages"], 20)
        self.assertEqual(cfg["target_new"], 100)
        self.assertEqual(captured["target_new"], 100)
        self.assertEqual(captured["base_enrich"], 1000)
        self.assertEqual(captured["max_total"], 1000)


class TestSearchQuality(unittest.TestCase):
    def test_search_defaults_to_bing_and_india_region(self):
        fake = MagicMock()
        fake.text.return_value = []
        disc._search(fake, "q", 5)
        kw = fake.text.call_args.kwargs
        self.assertEqual(kw["backend"], "bing")
        self.assertEqual(kw["region"], "in-en")

    def test_search_forwards_region(self):
        fake = MagicMock()
        fake.text.return_value = []
        disc._search(fake, "q", 5, region="us-en")
        self.assertEqual(fake.text.call_args.kwargs["region"], "us-en")

    def _discover_with_search(self, side_effect):
        calls = []

        def fake_search(ddgs, query, max_results, backend="bing", region="in-en"):
            calls.append({"backend": backend, "region": region})
            item = side_effect[len(calls) - 1]
            if isinstance(item, Exception):
                raise item
            return item

        with patch.object(disc, "_search", fake_search), patch.object(disc, "DDGS"):
            out = disc.discover_artists("", location="India", categories=("spotify",),
                                        enrich=False, skip_scraped=False)
        return out, calls

    def test_discover_falls_back_to_auto_when_bing_empty(self):
        out, calls = self._discover_with_search([[], [_SPOTIFY_RESULT]])
        self.assertEqual(calls[0]["backend"], "bing")
        self.assertEqual(calls[1]["backend"], "auto")
        self.assertTrue(out["candidates"])

    def test_discover_falls_back_to_auto_when_bing_raises(self):
        out, calls = self._discover_with_search([RuntimeError("bing down"), [_SPOTIFY_RESULT]])
        self.assertEqual(calls[1]["backend"], "auto")
        self.assertTrue(out["candidates"])


if __name__ == "__main__":
    unittest.main()
"""Network-free tests for the scrape-history filter, 50-artist batch limits,
and the wired CLI/API params."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient as FastAPITestClient

from backend import artist_discovery as disc
from backend import scrape_history as sh
from backend import web_crawler
from backend.app import app


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_ENR = {"name": "X", "socials": [], "emails": [{"email": "a@b.com"}], "location": None, "emails_result": None}


def _spotify_results(ids):
    return [{"title": f"A{i}", "href": f"https://open.spotify.com/artist/{aid}", "body": ""} for i, aid in enumerate(ids)]


# ---------------------------------------------------------------------------
# scrape_history store
# ---------------------------------------------------------------------------

class TestScrapeHistory(unittest.TestCase):
    def test_key_for(self):
        self.assertEqual(sh.key_for({"platform": "spotify", "id": "abc", "url": "u"}), "spotify:abc")
        self.assertEqual(sh.key_for({"platform": "bandcamp", "handle": "h", "url": "u"}), "bandcamp:h")
        self.assertEqual(sh.key_for({"platform": "website", "url": "https://x.in"}), "website:https://x.in")

    def test_roundtrip_record_filter(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "hist.json"
            hist = sh.load(p)
            self.assertEqual(sh.count(hist), 0)
            cand = {"platform": "spotify", "id": "abc", "url": "u", "name": "A"}
            self.assertFalse(sh.is_seen(hist, cand))
            sh.record(hist, cand, _ENR)
            sh.save(p, hist)
            reloaded = sh.load(p)
            self.assertEqual(sh.count(reloaded), 1)
            self.assertTrue(sh.is_seen(reloaded, cand))
            self.assertEqual(reloaded["scraped"]["spotify:abc"]["emails"], ["a@b.com"])
            sh.reset(p)
            self.assertEqual(sh.count(sh.load(p)), 0)

    def test_load_corrupt_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "hist.json"
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(sh.count(sh.load(p)), 0)


# ---------------------------------------------------------------------------
# discover_artists history filtering
# ---------------------------------------------------------------------------

class TestDiscoverHistoryFilter(unittest.TestCase):
    def _ddgs(self, lists):
        inst = MagicMock()
        inst.text.side_effect = lists
        return MagicMock(return_value=inst)

    def test_first_run_records_second_run_filters(self):
        lists = [_spotify_results(["aaa111bbb222"]), _spotify_results(["ccc333ddd444"])]
        with tempfile.TemporaryDirectory() as d:
            p = str(Path(d) / "hist.json")
            with patch.object(disc, "DDGS", self._ddgs(lists)), \
                 patch.object(disc, "_enrich_candidate", return_value=dict(_ENR)), \
                 patch.object(disc.time, "sleep"):
                first = disc.discover_artists("", location="India", categories=("spotify",),
                                              enrich=True, max_enrich=5, skip_scraped=True, history_path=p)
            self.assertEqual(first["history"]["recorded"], 2)
            self.assertEqual(first["history"]["skipped"], 0)
            self.assertEqual(first["counts"]["spotify"], 2)
            self.assertEqual(sh.count(sh.load(p)), 2)

            with patch.object(disc, "DDGS", self._ddgs(lists)), \
                 patch.object(disc, "_enrich_candidate", return_value=dict(_ENR)), \
                 patch.object(disc.time, "sleep"):
                second = disc.discover_artists("", location="India", categories=("spotify",),
                                               enrich=True, max_enrich=5, skip_scraped=True, history_path=p)
            self.assertEqual(second["history"]["skipped"], 2)
            self.assertEqual(second["history"]["recorded"], 0)
            self.assertEqual(second["candidates"], [])
            self.assertEqual(second["counts"], {})

    def test_no_history_key_when_disabled(self):
        lists = [_spotify_results(["aaa111bbb222"]), _spotify_results(["ccc333ddd444"])]
        with patch.object(disc, "DDGS", self._ddgs(lists)), patch.object(disc.time, "sleep"):
            out = disc.discover_artists("", location="India", categories=("spotify",))
        self.assertNotIn("history", out)


# ---------------------------------------------------------------------------
# Adaptive batch browser limits
# ---------------------------------------------------------------------------

class TestBatchLimits(unittest.TestCase):
    def test_large_batch_reduces_pages_and_pauses(self):
        ids1 = [f"aaa{i:011d}" for i in range(12)]
        ids2 = [f"bbb{i:011d}" for i in range(12)]
        lists = [_spotify_results(ids1), _spotify_results(ids2)]
        inst = MagicMock()
        inst.text.side_effect = lists
        enrich = MagicMock(return_value=dict(_ENR))
        with patch.object(disc, "DDGS", MagicMock(return_value=inst)), \
             patch.object(disc, "_enrich_candidate", enrich), \
             patch.object(disc.time, "sleep") as sleep:
            out = disc.discover_artists("", location="India", categories=("spotify",),
                                        enrich=True, max_enrich=20, max_web_pages=8)
        self.assertGreater(len(out["candidates"]), 10)
        # every enrichment used the reduced batch page budget
        for call in enrich.call_args_list:
            self.assertLessEqual(call.kwargs["max_web_pages"], disc._BATCH_PAGE_CAP)
        # inter-artist pause applied
        self.assertTrue(any(c.args == (disc._BATCH_DELAY,) for c in sleep.call_args_list))

    def test_small_batch_keeps_full_budget(self):
        lists = [_spotify_results(["aaa111bbb222"]), _spotify_results(["ccc333ddd444"])]
        inst = MagicMock()
        inst.text.side_effect = lists
        enrich = MagicMock(return_value=dict(_ENR))
        with patch.object(disc, "DDGS", MagicMock(return_value=inst)), \
             patch.object(disc, "_enrich_candidate", enrich), \
             patch.object(disc.time, "sleep"):
            disc.discover_artists("", location="India", categories=("spotify",),
                                  enrich=True, max_enrich=5, max_web_pages=8)
        for call in enrich.call_args_list:
            self.assertEqual(call.kwargs["max_web_pages"], 8)


class TestCrawlerPageDelay(unittest.TestCase):
    def test_polite_delay_between_pages(self):
        resp = _Obj(status_code=200, text="<html></html>", url="https://a.com")
        with patch.object(web_crawler.requests, "get", return_value=resp), \
             patch.object(web_crawler.time, "sleep") as sleep:
            out = web_crawler.crawl_for_emails(["https://a.com", "https://b.com"], max_pages=8, page_delay=0.5)
        self.assertEqual(len(out["pages"]), 2)
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(sleep.call_args.args, (0.5,))


# ---------------------------------------------------------------------------
# API wiring
# ---------------------------------------------------------------------------

class TestBatchAPI(unittest.TestCase):
    def setUp(self):
        self.client = FastAPITestClient(app)

    def test_clamps_raised_to_50(self):
        fake = {"candidates": [], "counts": {}, "queries": [], "errors": [], "notes": []}
        with patch.object(disc, "discover_artists", return_value=fake) as m:
            r = self.client.get("/api/discover/artists", params={"niche": "test", "max_enrich": 999, "max_per_query": 999})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(m.call_args.kwargs["max_enrich"], 50)
        self.assertEqual(m.call_args.kwargs["max_per_query"], 50)

    def test_skip_scraped_param_passed(self):
        fake = {"candidates": [], "counts": {}, "queries": [], "errors": [], "notes": []}
        with patch.object(disc, "discover_artists", return_value=fake) as m:
            r = self.client.get("/api/discover/artists", params={"niche": "test", "skip_scraped": "true", "history": "/tmp/h.json"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(m.call_args.kwargs["skip_scraped"])
        self.assertEqual(m.call_args.kwargs["history_path"], "/tmp/h.json")


if __name__ == "__main__":
    unittest.main()
"""Network-free tests that the optional event hook threads through the pipeline
and emits structured live events (default None = no behavior change)."""
import unittest
from unittest.mock import MagicMock, patch

from backend import artist_directory as ad
from backend import artist_discovery as disc
from backend import batch_runner as br
from backend import web_crawler


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_ENR = {"name": "A", "socials": [], "emails": [{"email": "a@b.com", "role": "booking", "score": 9,
                                               "sources": [{"platform": "website", "url": "https://a.com"}]}],
        "location": None, "bio": None, "monthly_listeners": 10000, "world_rank": None,
        "genres": [], "emails_result": None}


def _spotify_results(ids):
    return [{"title": f"A{i}", "href": f"https://open.spotify.com/artist/{aid}", "body": ""}
            for i, aid in enumerate(ids)]


class TestCrawlerFetchEvents(unittest.TestCase):
    def test_fetch_event_per_page(self):
        resp = _Obj(status_code=200, text="<html></html>", url="https://a.com")
        events = []
        with patch.object(web_crawler.requests, "get", return_value=resp), \
             patch.object(web_crawler, "extract_from_html", return_value=[{"email": "a@b.com"}]), \
             patch.object(web_crawler, "extract_links", return_value=[]), \
             patch.object(web_crawler.time, "sleep"):
            web_crawler.crawl_for_emails(["https://a.com"], max_pages=4, event=events.append)
        fetches = [e for e in events if e["type"] == "fetch"]
        self.assertEqual(len(fetches), 1)
        self.assertEqual(fetches[0]["url"], "https://a.com")
        self.assertEqual(fetches[0]["emails"], 1)

    def test_no_event_no_emit(self):
        resp = _Obj(status_code=200, text="<html></html>", url="https://a.com")
        with patch.object(web_crawler.requests, "get", return_value=resp), \
             patch.object(web_crawler, "extract_from_html", return_value=[]), \
             patch.object(web_crawler, "extract_links", return_value=[]), \
             patch.object(web_crawler.time, "sleep"):
            out = web_crawler.crawl_for_emails(["https://a.com"], max_pages=4)
        self.assertEqual(len(out["pages"]), 1)


class TestDiscoveryEvents(unittest.TestCase):
    def _ddgs(self, lists):
        inst = MagicMock()
        inst.text.side_effect = lists
        return MagicMock(return_value=inst)

    def test_query_and_artist_events(self):
        events = []
        lists = [_spotify_results(["aaa111bbb222"])]
        with patch.object(disc, "DDGS", self._ddgs(lists)), \
             patch.object(disc, "_enrich_candidate", return_value=dict(_ENR)), \
             patch.object(disc.time, "sleep"):
            disc.discover_artists("", location="India", categories=("spotify",),
                                  enrich=True, max_enrich=5, max_listeners=500000,
                                  event=events.append)
        self.assertTrue(any(e["type"] == "query" for e in events))
        artists = [e for e in events if e["type"] == "artist"]
        self.assertEqual(len(artists), 1)
        self.assertEqual(artists[0]["row"]["Artist Name"], "A")
        self.assertEqual(artists[0]["tier"], "emerging")
        self.assertIn("candidate", artists[0])

    def test_gate_event_on_drop(self):
        events = []
        giant = dict(_ENR, monthly_listeners=9000000)
        lists = [_spotify_results(["aaa111bbb222"])]
        with patch.object(disc, "DDGS", self._ddgs(lists)), \
             patch.object(disc, "_enrich_candidate", return_value=giant), \
             patch.object(disc.time, "sleep"):
            disc.discover_artists("", location="India", categories=("spotify",),
                                  enrich=True, max_enrich=5, max_listeners=500000,
                                  event=events.append)
        self.assertTrue(any(e["type"] == "gate" for e in events))
        self.assertFalse(any(e["type"] == "artist" for e in events))


class TestDirectoryEvents(unittest.TestCase):
    def test_artist_events(self):
        events = []
        cands = [{"platform": "spotify", "url": "https://open.spotify.com/artist/x",
                  "id": "x", "name": "A"}]
        with patch.object(ad, "build_candidates", return_value=(cands, [])), \
             patch.object(ad.disc, "_enrich_candidate", return_value=dict(_ENR)), \
             patch.object(ad.time, "sleep"):
            ad.discover(tags=("indie pop",), max_enrich=5, max_listeners=500000,
                        event=events.append)
        self.assertTrue(any(e["type"] == "artist" for e in events))


class TestBatchEvents(unittest.TestCase):
    def test_category_events_and_stop_check(self):
        events = []
        fake = {"candidates": [{"platform": "spotify", "url": "u", "id": "x", "name": "A",
                                "enrichment": dict(_ENR)}],
                "counts": {"spotify": 1}, "filtered_out": 0, "history": {"skipped": 0, "total": 1}}
        with patch.object(br, "discover_artists", return_value=fake), \
             patch.object(br, "export_xlsx"):
            br.run_batch(categories=("spotify",), include_directory=False,
                         max_total=5, event=events.append)
        self.assertTrue(any(e["type"] == "category" for e in events))
        # run_batch does not emit the terminal event (the live worker owns lifecycle)
        self.assertFalse(any(e["type"] in ("completed", "failed") for e in events))

    def test_stop_check_halts_before_any_category(self):
        events = []
        with patch.object(br, "discover_artists") as m, patch.object(br, "export_xlsx"):
            br.run_batch(categories=("spotify", "instagram"), include_directory=False,
                         event=events.append, stop_check=lambda: True)
        m.assert_not_called()


if __name__ == "__main__":
    unittest.main()
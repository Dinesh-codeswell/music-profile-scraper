"""Phase 3 tests: community adapter + sequential batch runner (network-free)."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from backend.email_extractor import make_hit
from backend.opportunities import batch, community
from backend.opportunities.records import make_opportunity, make_provider


def _prov(name, emails, *, category="playlist", opps=None):
    p = make_provider(name, category=category, source="songdew")
    p["emails"] = [make_hit(e, "songdew_api", url="https://songdew.com/x") for e in emails]
    p["emails"] = [h for h in p["emails"] if h]
    p["opportunities"] = opps or [{"title": f"{name} opp", "url": f"https://songdew.com/{name}", "category": category}]
    return p


class TestCommunity(unittest.TestCase):
    def test_niche_category(self):
        self.assertEqual(community._niche_category("playlist curator"), "playlist")
        self.assertEqual(community._niche_category("online radio submissions"), "radio_play")
        self.assertEqual(community._niche_category("indie music blog"), "publication")
        self.assertEqual(community._niche_category("music podcast"), "podcast")
        self.assertEqual(community._niche_category("call for submissions"), "other")

    def test_collect_social_lead(self):
        def search(query, n):
            if "instagram" in query:
                return [{"href": "https://www.instagram.com/curatorpage/", "title": "Curator"}]
            return []
        with mock.patch.object(community.time, "sleep"):
            res = community.collect(niches=["playlist curator"], platforms=("instagram",),
                                    search_fn=search, delay=0)
        opps = res["opportunities"]
        self.assertEqual(len(opps), 1)  # two queries, same url -> deduped
        self.assertEqual(opps[0]["provider_name"], "curatorpage")
        self.assertEqual(opps[0]["source"], "community")
        self.assertEqual(opps[0]["category"], "playlist")
        self.assertIsNone(opps[0]["provider_email"])

    def test_collect_max_leads_cap(self):
        def search(query, n):
            return [{"href": f"https://www.instagram.com/page{n}_{query[-3:]}/", "title": "x"}]
        with mock.patch.object(community.time, "sleep"):
            res = community.collect(niches=["playlist curator"], platforms=("instagram",),
                                    max_leads=1, search_fn=search, delay=0)
        self.assertEqual(len(res["opportunities"]), 1)

    def test_query_error_isolated(self):
        calls = {"n": 0}
        def search(query, n):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("ratelimit")
            return [{"href": "https://www.instagram.com/okpage/", "title": "ok"}]
        with mock.patch.object(community.time, "sleep"):
            res = community.collect(niches=["playlist curator"], platforms=("instagram",),
                                    search_fn=search, delay=0)
        self.assertTrue(any("query failed" in note for note in res["notes"]))
        self.assertEqual(len(res["opportunities"]), 1)

    def test_reddit_mining_emails_and_links(self):
        html = (
            '<html><body>Send tracks to contact@brumradio.com '
            '<a href="https://www.instagram.com/radiopage/">IG</a></body></html>'
        )
        def search(query, n):
            return [{"href": "https://www.reddit.com/r/WeAreTheMusicMakers/comments/abc/thread/", "title": "submissions"}]
        res = community.collect(niches=["online radio submissions"], platforms=("reddit",),
                                search_fn=search, fetcher=lambda url: html, delay=0)
        opps = res["opportunities"]
        emails = [o["provider_email"] for o in opps if o["provider_email"]]
        self.assertIn("contact@brumradio.com", emails)
        self.assertTrue(any(o["provider_name"] == "radiopage" for o in opps))
        self.assertTrue(all(o["category"] == "radio_play" for o in opps))

    def test_reddit_fetch_error_isolated(self):
        def search(query, n):
            return [{"href": "https://www.reddit.com/r/music/comments/abc/t/", "title": "x"}]
        def fetch(url):
            raise RuntimeError("403 blocked")
        res = community.collect(niches=["music submissions"], platforms=("reddit",),
                                search_fn=search, fetcher=fetch, delay=0)
        self.assertEqual(res["opportunities"], [])
        self.assertTrue(any("reddit fetch failed" in n for n in res["notes"]))


class TestBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.excel = os.path.join(self.tmp.name, "batch.xlsx")
        self.hist = os.path.join(self.tmp.name, "hist.json")
        self.messages: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def _progress(self, msg):
        self.messages.append(msg)

    def test_accumulates_and_dedups(self):
        # Same provider appears in two categories -> merged, email not duplicated.
        def pipe(**kw):
            cat = kw["category"]
            p = _prov("Curator One", ["curator@gmail.com"], category=cat)
            return {"opportunities": [make_opportunity(source="songdew", title=f"{cat} opp",
                    provider_name="Curator One", category=cat, provider_email="curator@gmail.com",
                    source_id=cat, url=f"https://songdew.com/{cat}")],
                    "providers": [p], "emails": p["emails"], "history": {"total": 1}}
        summary = batch.run_batch(categories=("playlist", "radio_play"), excel_path=self.excel,
                                  history_path=self.hist, pipeline_fn=pipe, progress=self._progress, delay=0)
        self.assertEqual(summary["total_providers"], 1)
        self.assertEqual(summary["total_emails"], 1)
        self.assertEqual(summary["total_opportunities"], 2)
        self.assertEqual(summary["steps"], 2)
        self.assertTrue(os.path.exists(self.excel))

    def test_shared_email_unique_index(self):
        def pipe(**kw):
            cat = kw["category"]
            name = "Alpha" if cat == "playlist" else "Beta"
            p = _prov(name, ["shared@gmail.com"], category=cat)
            return {"opportunities": [], "providers": [p], "emails": p["emails"], "history": {"total": 1}}
        summary = batch.run_batch(categories=("playlist", "radio_play"), excel_path=self.excel,
                                  history_path=self.hist, pipeline_fn=pipe, progress=self._progress, delay=0)
        self.assertEqual(summary["total_providers"], 2)
        self.assertEqual(summary["total_emails"], 1)  # shared address deduped

    def test_error_isolation(self):
        def pipe(**kw):
            if kw["category"] == "playlist":
                raise RuntimeError("boom")
            p = _prov("Survivor", ["ok@gmail.com"], category=kw["category"])
            return {"opportunities": [], "providers": [p], "emails": p["emails"], "history": {"total": 1}}
        summary = batch.run_batch(categories=("playlist", "radio_play"), excel_path=self.excel,
                                  history_path=self.hist, pipeline_fn=pipe, progress=self._progress, delay=0)
        self.assertEqual(summary["total_providers"], 1)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertIn("playlist", summary["errors"][0])

    def test_step_plan_sources(self):
        seen = []
        def pipe(**kw):
            seen.append((kw["sources"], kw["category"]))
            return {"opportunities": [], "providers": [], "emails": [], "history": {"total": 0}}
        batch.run_batch(sources=("songdew", "directories"), categories=("playlist", "radio_play"),
                        excel_path=self.excel, history_path=self.hist, pipeline_fn=pipe,
                        progress=self._progress, delay=0)
        self.assertEqual(seen, [(("songdew",), "playlist"), (("songdew",), "radio_play"), (("directories",), None)])

    def test_reset_history(self):
        from backend.opportunities import history as oh
        hist = oh.load(self.hist)
        oh.record(hist, _prov("Old", []))
        oh.save(self.hist, hist)
        self.assertEqual(oh.count(oh.load(self.hist)), 1)
        def pipe(**kw):
            return {"opportunities": [], "providers": [], "emails": [], "history": {"total": 0}}
        batch.run_batch(categories=("playlist",), excel_path=self.excel, history_path=self.hist,
                        reset_history=True, pipeline_fn=pipe, progress=self._progress, delay=0)
        self.assertEqual(oh.count(oh.load(self.hist)), 0)
        self.assertTrue(any("[reset]" in m for m in self.messages))


if __name__ == "__main__":
    unittest.main()
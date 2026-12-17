"""Network-free tests for Phase 2: search retry, provider resolution, the
provider email waterfall, the directory adapter, and pipeline integration.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from ddgs.exceptions import DDGSException, RatelimitException

from backend.opportunities import search, resolve, waterfall, directories, pipeline, records
from backend.email_extractor import make_hit


class _FakeDDGS:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def text(self, query, **kw):
        self.calls += 1
        item = self.outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class TestSearch(unittest.TestCase):
    def test_success(self):
        fake = _FakeDDGS([[{"href": "https://x.com/a"}]])
        with mock.patch.object(search.time, "sleep"):
            res = search.web_search("q", 5, ddgs=fake)
        self.assertEqual(len(res), 1)
        self.assertEqual(fake.calls, 1)

    def test_retry_on_ratelimit(self):
        fake = _FakeDDGS([RatelimitException("slow down"), [{"href": "https://x.com/a"}]])
        with mock.patch.object(search.time, "sleep"):
            res = search.web_search("q", 5, ddgs=fake)
        self.assertEqual(len(res), 1)
        self.assertEqual(fake.calls, 2)

    def test_persistent_no_results_returns_empty(self):
        fake = _FakeDDGS([DDGSException("No results found")] * 3)
        with mock.patch.object(search.time, "sleep"):
            res = search.web_search("q", 5, ddgs=fake)
        self.assertEqual(res, [])
        self.assertEqual(fake.calls, 3)

    def test_other_error_raises(self):
        fake = _FakeDDGS([DDGSException("bad syntax")])
        with mock.patch.object(search.time, "sleep"):
            with self.assertRaises(DDGSException):
                search.web_search("q", 5, ddgs=fake)


class TestResolveParsing(unittest.TestCase):
    def test_social_profiles(self):
        self.assertEqual(resolve._profiles_from_url("https://www.instagram.com/glacerfm/")[0]["platform"], "instagram")
        self.assertEqual(resolve._profiles_from_url("https://x.com/glacerfm")[0]["platform"], "twitter")
        self.assertEqual(resolve._profiles_from_url("https://www.facebook.com/glacerfm")[0]["platform"], "facebook")

    def test_youtube(self):
        p = resolve._profiles_from_url("https://www.youtube.com/@indieindia")
        self.assertEqual(p[0]["platform"], "youtube")
        self.assertEqual(p[0]["handle"], "indieindia")
        p2 = resolve._profiles_from_url("https://www.youtube.com/channel/UC1234567890")
        self.assertEqual(p2[0]["handle"], "UC1234567890")

    def test_website_and_linkinbio(self):
        self.assertEqual(resolve._profiles_from_url("https://glacerfm.com/contact")[0]["platform"], "website")
        self.assertEqual(resolve._profiles_from_url("https://linktr.ee/glacerfm")[0]["platform"], "linkinbio")

    def test_skip_hosts(self):
        self.assertEqual(resolve._profiles_from_url("https://en.wikipedia.org/wiki/Radio"), [])
        self.assertEqual(resolve._profiles_from_url("https://www.google.com/search?q=x"), [])

    def test_infra_hosts_skipped(self):
        self.assertEqual(resolve._profiles_from_url("https://fonts.googleapis.com/css?family=X"), [])
        self.assertEqual(resolve._profiles_from_url("https://cdn.cloudfront.net/asset"), [])


class TestResolveProvider(unittest.TestCase):
    def test_dedupe_and_cap(self):
        results = [
            {"href": "https://www.instagram.com/glacerfm/"},
            {"href": "https://www.instagram.com/glacerfm/"},  # dup
            {"href": "https://x.com/glacerfm"},
            {"href": "https://glacerfm.com"},
        ]
        fn = lambda q, n: results
        prov = records.make_provider("Glacer FM", category="radio_play")
        profiles = resolve.resolve_provider(prov, search_fn=fn, delay=0, max_profiles=10)
        keys = [(p["platform"], p["handle"]) for p in profiles]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn(("instagram", "glacerfm"), keys)

    def test_cap(self):
        fn = lambda q, n: [{"href": f"https://www.instagram.com/h{i}/"} for i in range(20)]
        prov = records.make_provider("X")
        profiles = resolve.resolve_provider(prov, search_fn=fn, delay=0, max_profiles=3)
        self.assertEqual(len(profiles), 3)

    def test_empty_name(self):
        self.assertEqual(resolve.resolve_provider(records.make_provider(""), search_fn=lambda q, n: []), [])


class TestWaterfall(unittest.TestCase):
    def test_instagram_bio_and_crawl(self):
        ig = SimpleNamespace(bio="book us: booking@glacerfm.com", external_links=["https://glacerfm.com"], url="https://instagram.com/glacerfm")
        crawl_hits = [make_hit("info@glacerfm.com", "website_contact", url="https://glacerfm.com/contact")]
        profiles = [{"platform": "instagram", "handle": "glacerfm", "url": ig.url}]
        with mock.patch("backend.instagram_provider.fetch", return_value=ig), \
             mock.patch("backend.web_crawler.crawl_for_emails", return_value={"hits": crawl_hits, "pages": []}):
            hits = waterfall.extract_provider_emails({}, profiles, max_web_pages=3)
        emails = {h["email"] for h in hits}
        self.assertIn("booking@glacerfm.com", emails)
        self.assertIn("info@glacerfm.com", emails)

    def test_facebook_page_email(self):
        fb = SimpleNamespace(bio="", raw={"page_email": "contact@radio.com", "page_website": "https://radio.com"}, url="https://facebook.com/radio")
        profiles = [{"platform": "facebook", "handle": "radio", "url": fb.url}]
        with mock.patch("backend.facebook_provider.fetch", return_value=fb), \
             mock.patch("backend.web_crawler.crawl_for_emails", return_value={"hits": [], "pages": []}):
            hits = waterfall.extract_provider_emails({}, profiles)
        self.assertIn("contact@radio.com", {h["email"] for h in hits})

    def test_provider_failure_isolated(self):
        profiles = [{"platform": "instagram", "handle": "bad", "url": "u"},
                    {"platform": "website", "handle": "site", "url": "https://good.com"}]
        with mock.patch("backend.instagram_provider.fetch", side_effect=RuntimeError("blocked")), \
             mock.patch("backend.web_crawler.crawl_for_emails", return_value={"hits": [make_hit("a@good.com", "website", url="https://good.com")], "pages": []}):
            hits = waterfall.extract_provider_emails({}, profiles)
        self.assertIn("a@good.com", {h["email"] for h in hits})


class TestDirectories(unittest.TestCase):
    def test_mine_provider_links(self):
        html = '''
        <a href="https://www.instagram.com/curator1/">Curator 1</a>
        <a href="https://linktr.ee/glacerfm">Glacer FM</a>
        <a href="https://glacerfm.com">website (excluded)</a>
        <a href="https://en.wikipedia.org/wiki/Radio">skip</a>
        <a href="https://www.facebook.com/sharer.php">share</a>
        '''
        res = directories.collect(urls=["https://dir.example/list"], fetcher=lambda u: html, delay=0)
        names = {o["provider_name"] for o in res["opportunities"]}
        self.assertIn("curator1", names)
        self.assertNotIn("glacerfm.com", names)  # generic website excluded
        self.assertNotIn("wikipedia.org", names)
        self.assertTrue(all(o["source"] == "directories" for o in res["opportunities"]))

    def test_fetch_error_isolated(self):
        def fetcher(u):
            raise RuntimeError("timeout")
        res = directories.collect(urls=["https://dir.example"], fetcher=fetcher, delay=0)
        self.assertEqual(res["opportunities"], [])
        self.assertTrue(any("failed" in n for n in res["notes"]))

    def test_max_cap(self):
        html = "".join(f'<a href="https://www.instagram.com/c{i}/">c</a>' for i in range(30))
        res = directories.collect(urls=["https://dir.example"], fetcher=lambda u: html, max_pages=5, delay=0)
        self.assertEqual(len(res["opportunities"]), 5)

    def test_self_links_skipped(self):
        html = '''
        <a href="https://dir.example/about">self</a>
        <a href="https://www.instagram.com/curatorblog/">curator</a>
        '''
        res = directories.collect(urls=["https://dir.example/list"], fetcher=lambda u: html, delay=0)
        names = {o["provider_name"] for o in res["opportunities"]}
        self.assertIn("curatorblog", names)
        self.assertNotIn("dir.example", names)

    def test_self_brand_social_skipped(self):
        html = '''
        <a href="https://www.instagram.com/droptrack/">own social</a>
        <a href="https://www.instagram.com/realcurator/">curator</a>
        '''
        res = directories.collect(urls=["https://droptrack.com/curators"], fetcher=lambda u: html, delay=0)
        names = {o["provider_name"] for o in res["opportunities"]}
        self.assertIn("realcurator", names)
        self.assertNotIn("droptrack", names)


class TestPipelineResolveIntegration(unittest.TestCase):
    def test_resolve_fills_missing_email(self):
        opp = records.make_opportunity(source="songdew", title="AND Radio", provider_name="AND Radio",
                                       category="radio_play", provider_email=None, url="https://songdew.com/o/and")
        adapter = lambda **k: {"opportunities": [opp], "notes": []}
        resolver = lambda prov: [{"platform": "instagram", "handle": "andradio", "url": "https://instagram.com/andradio"}]
        wf = lambda prov, profiles, pages, event=None: [make_hit("contact@andradio.com", "instagram_bio", url="https://instagram.com/andradio")]
        res = pipeline.find_opportunity_contacts(adapters={"songdew": adapter}, resolve=True,
                                                 resolver=resolver, waterfall=wf, delay=0)
        self.assertEqual(res["counts"]["emails"], 1)
        self.assertEqual(res["providers"][0]["emails"][0]["email"], "contact@andradio.com")
        self.assertEqual(res["providers"][0]["profiles"][0]["handle"], "andradio")

    def test_direct_email_skips_resolution(self):
        opp = records.make_opportunity(source="songdew", title="Glacer", provider_name="Glacer FM",
                                       provider_email="administrator@glacerfm.com", url="u")
        adapter = lambda **k: {"opportunities": [opp], "notes": []}
        resolver = mock.Mock(return_value=[])
        wf = mock.Mock(return_value=[])
        pipeline.find_opportunity_contacts(adapters={"songdew": adapter}, resolve=True,
                                           resolver=resolver, waterfall=wf, delay=0)
        resolver.assert_not_called()
        wf.assert_not_called()


if __name__ == "__main__":
    unittest.main()
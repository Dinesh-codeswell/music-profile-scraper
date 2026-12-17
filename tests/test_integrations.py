"""Network-free tests for the OS-project integrations.

Covers: twitter_provider (FxEmbed free API), the Twitter waterfall branch,
artist_discovery (ddgs), email_verifier (MX-only), and the new/extended API
endpoints. Mirrors test_email_finder.py style: unittest + TestClient, mock all
network access.
"""
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient as FastAPITestClient

from backend import artist_discovery as disc
from backend import email_finder, email_verifier, twitter_provider
from backend.app import app


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


# ---------------------------------------------------------------------------
# twitter_provider — FxEmbed free API
# ---------------------------------------------------------------------------

def _tw_response(payload, status=200):
    return _Obj(status_code=status, json=lambda: payload)


_USER_PAYLOAD = {
    "code": 200,
    "user": {
        "id": "123", "screen_name": "testartist", "name": "Test Artist",
        "description": "singer | booking@testartist.com",
        "raw_description": {"text": "singer", "facets": [{"url": "https://linktr.ee/testartist"}]},
        "website": {"url": "https://testartist.com", "display_url": "testartist.com"},
        "followers": 5000, "following": 10, "tweets": 100,
        "avatar_url": "https://img/a.jpg", "banner_url": "https://img/b.jpg",
        "location": "India", "verified": False,
    },
}


class TestTwitterNormalize(unittest.TestCase):
    def test_strips_urls_and_at(self):
        for q in ("https://x.com/testartist", "https://twitter.com/testartist/",
                  "http://www.x.com/testartist?lang=en", "@testartist", "testartist"):
            with self.subTest(q=q):
                self.assertEqual(twitter_provider._normalize_query(q), "testartist")

    def test_facet_urls_defensive(self):
        facets = [{"url": "https://a.com"}, {"expanded_url": "https://b.com"},
                  {"display_url": "c.com"}, "not-a-dict", {"text": "no url"}]
        self.assertEqual(twitter_provider._facet_urls(facets), ["https://a.com", "https://b.com"])


class TestTwitterFetch(unittest.TestCase):
    def test_fetch_maps_profile_and_links(self):
        with patch.object(twitter_provider.cffi_requests, "get", return_value=_tw_response(_USER_PAYLOAD)):
            prof = twitter_provider.fetch("testartist")
        self.assertEqual(prof.provider, "twitter")
        self.assertEqual(prof.handle, "testartist")
        self.assertEqual(prof.followers, 5000)
        self.assertIn("booking@testartist.com", prof.bio)
        self.assertEqual(prof.external_links, ["https://testartist.com", "https://linktr.ee/testartist"])
        self.assertEqual(prof.stats["location"], "India")

    def test_empty_handle_raises_value_error(self):
        with self.assertRaises(ValueError):
            twitter_provider.fetch("  ")

    def test_http_404_maps_to_value_error(self):
        with patch.object(twitter_provider.cffi_requests, "get", return_value=_tw_response({}, status=404)):
            with self.assertRaises(ValueError):
                twitter_provider.fetch("ghost")

    def test_api_code_404_maps_to_value_error(self):
        with patch.object(twitter_provider.cffi_requests, "get", return_value=_tw_response({"code": 404, "message": "not found"})):
            with self.assertRaises(ValueError):
                twitter_provider.fetch("ghost")

    def test_upstream_error_maps_to_runtime_error(self):
        with patch.object(twitter_provider.cffi_requests, "get", return_value=_tw_response({}, status=503)):
            with self.assertRaises(RuntimeError):
                twitter_provider.fetch("testartist")

    def test_transport_failure_maps_to_runtime_error(self):
        with patch.object(twitter_provider.cffi_requests, "get", side_effect=Exception("conn reset")):
            with self.assertRaises(RuntimeError):
                twitter_provider.fetch("testartist")


# ---------------------------------------------------------------------------
# email_finder — Twitter branch in the waterfall
# ---------------------------------------------------------------------------

def _spotify_with_twitter():
    return _Obj(
        name="Test Artist", url="https://open.spotify.com/artist/abc",
        biography="Booking: booking@testartist.com",
        external_links=["https://x.com/testartist", "https://testartist.com"],
    )


class TestTwitterWaterfall(unittest.TestCase):
    def _run(self, **tw_kwargs):
        resolve = _Obj(resolved=True, id="abc", name="Test Artist", candidates=[])
        with patch.object(email_finder.spotify_provider, "resolve", return_value=resolve), \
             patch.object(email_finder.spotify_provider, "fetch_artist", return_value=_spotify_with_twitter()), \
             patch.object(email_finder.instagram_provider, "fetch", side_effect=ValueError("no link")), \
             patch.object(email_finder.facebook_provider, "fetch", side_effect=ValueError("no link")), \
             patch.object(email_finder.twitter_provider, "fetch", **tw_kwargs), \
             patch.object(email_finder.youtube_provider, "resolve", return_value=_Obj(resolved=False, id=None, candidates=[])), \
             patch.object(email_finder.web_crawler, "crawl_for_emails", return_value={"hits": [], "pages": []}) as mock_crawl:
            result = email_finder.find_artist_emails("Test Artist")
        return result, mock_crawl

    def test_twitter_bio_email_collected_and_seeded(self):
        tw = _Obj(bio="mgmt: press@testartist.com", url="https://x.com/testartist",
                  external_links=["https://testartist.com"])
        result, mock_crawl = self._run(return_value=tw)
        self.assertIn("press@testartist.com", {e["email"] for e in result["emails"]})
        self.assertEqual(result["sources_checked"]["twitter"]["status"], "ok")
        self.assertIn("https://testartist.com", mock_crawl.call_args[0][0])

    def test_twitter_failure_degrades(self):
        result, _ = self._run(side_effect=RuntimeError("rate limited"))
        self.assertEqual(result["sources_checked"]["twitter"]["status"], "error")
        self.assertIn("booking@testartist.com", {e["email"] for e in result["emails"]})

    def test_no_twitter_link_skipped(self):
        resolve = _Obj(resolved=True, id="abc", name="Test Artist", candidates=[])
        sp = _Obj(name="Test Artist", url="u", biography="booking@testartist.com", external_links=[])
        with patch.object(email_finder.spotify_provider, "resolve", return_value=resolve), \
             patch.object(email_finder.spotify_provider, "fetch_artist", return_value=sp), \
             patch.object(email_finder.youtube_provider, "resolve", return_value=_Obj(resolved=False, id=None, candidates=[])), \
             patch.object(email_finder.web_crawler, "crawl_for_emails", return_value={"hits": [], "pages": []}):
            result = email_finder.find_artist_emails("Test Artist")
        self.assertEqual(result["sources_checked"]["twitter"]["status"], "skipped")


# ---------------------------------------------------------------------------
# artist_discovery — query building, extraction, search, orchestration
# ---------------------------------------------------------------------------

class TestDiscoveryQueries(unittest.TestCase):
    def test_build_queries_site_and_boolean(self):
        qs = disc.build_queries("indie folk", platforms=("spotify", "instagram"))
        joined = " ".join(q["query"] for q in qs)
        self.assertIn("site:open.spotify.com/artist indie folk", joined)
        self.assertIn("site:instagram.com", joined)
        self.assertIn("booking OR contact", joined)
        self.assertTrue(any(q["platform"] == "web" for q in qs))

    def test_extra_terms_appended(self):
        qs = disc.build_queries("indie folk", platforms=("spotify",), extra_terms=["india"])
        self.assertIn("indie folk india", qs[0]["query"])

    def test_clean_name_strips_suffix(self):
        self.assertEqual(disc._clean_name("Prateek Kuhad | Spotify"), "Prateek Kuhad")
        self.assertEqual(disc._clean_name("Artist - YouTube"), "Artist")

    def test_clean_name_strips_music_page_wrapper(self):
        # Bing titles Spotify artist pages as "Listen to <Artist> Songs"; the
        # genuine artist name must survive, not the page wrapper.
        self.assertEqual(disc._clean_name("Listen to Rito Riba Songs"), "Rito Riba")
        self.assertEqual(disc._clean_name("Listen to sufr Songs"), "sufr")
        self.assertEqual(disc._clean_name("Shashaa Tirupati Songs"), "Shashaa Tirupati")


class TestDiscoveryExtraction(unittest.TestCase):
    def test_spotify_url(self):
        cands = disc._extract_from_url("https://open.spotify.com/artist/abc123def456", "A | Spotify", "bio", "q")
        self.assertEqual(cands[0]["platform"], "spotify")
        self.assertEqual(cands[0]["id"], "abc123def456")

    def test_instagram_handle_and_reserved_path(self):
        ok = disc._extract_from_url("https://www.instagram.com/testartist/", "T", "", "q")
        self.assertEqual(ok[0]["handle"], "testartist")
        self.assertEqual(disc._extract_from_url("https://instagram.com/p/abc123/", "T", "", "q"), [])

    def test_twitter_both_domains(self):
        for url in ("https://x.com/testartist", "https://twitter.com/testartist"):
            cands = disc._extract_from_url(url, "T", "", "q")
            self.assertEqual(cands[0]["platform"], "twitter")
            self.assertEqual(cands[0]["handle"], "testartist")
        self.assertEqual(disc._extract_from_url("https://x.com/home", "T", "", "q"), [])

    def test_youtube_channel_and_handle_not_watch(self):
        ch = disc._extract_from_url("https://youtube.com/channel/UCabcdef123456", "T", "", "q")
        self.assertEqual(ch[0]["id"], "UCabcdef123456")
        at = disc._extract_from_url("https://youtube.com/@testartist", "T", "", "q")
        self.assertEqual(at[0]["handle"], "testartist")
        self.assertEqual(disc._extract_from_url("https://youtube.com/watch?v=xyz", "T", "", "q"), [])

    def test_facebook_handle_and_reserved(self):
        ok = disc._extract_from_url("https://facebook.com/testartist", "T", "", "q")
        self.assertEqual(ok[0]["platform"], "facebook")
        self.assertEqual(disc._extract_from_url("https://facebook.com/pages/foo/123", "T", "", "q"), [])


class TestDiscoverySearchRetry(unittest.TestCase):
    def test_retries_on_ratelimit_then_succeeds(self):
        from ddgs.exceptions import RatelimitException
        fake = MagicMock()
        fake.text.side_effect = [RatelimitException("slow down"), RatelimitException("slow down"), [{"href": "x"}]]
        with patch.object(disc.time, "sleep"):
            out = disc._search(fake, "q", 5)
        self.assertEqual(out, [{"href": "x"}])
        self.assertEqual(fake.text.call_count, 3)

    def test_non_ratelimit_error_raises_immediately(self):
        from ddgs.exceptions import DDGSException
        fake = MagicMock()
        fake.text.side_effect = DDGSException("bad query")
        with patch.object(disc.time, "sleep"):
            with self.assertRaises(DDGSException):
                disc._search(fake, "q", 5)
        self.assertEqual(fake.text.call_count, 1)


class TestDiscoverArtists(unittest.TestCase):
    def _ddgs_mock(self, result_lists):
        instance = MagicMock()
        instance.text.side_effect = result_lists
        cls = MagicMock(return_value=instance)
        return cls, instance

    def test_dedupe_and_spotify_first(self):
        results = [
            [{"title": "A | Spotify", "href": "https://open.spotify.com/artist/aaa111bbb222", "body": "b"},
             {"title": "IG", "href": "https://instagram.com/testartist", "body": "b"}],
            [{"title": "IG again", "href": "https://instagram.com/testartist/", "body": "b"}],
            [{"title": "A dup", "href": "https://open.spotify.com/artist/aaa111bbb222", "body": "b"},
             {"title": "B", "href": "https://open.spotify.com/artist/ccc333ddd444", "body": "b"}],
        ]
        cls, _ = self._ddgs_mock(results)
        with patch.object(disc, "DDGS", cls), patch.object(disc.time, "sleep"):
            out = disc.discover_artists("indie folk", platforms=("spotify", "instagram"))
        self.assertEqual(out["counts"]["spotify"], 2)
        self.assertEqual(out["counts"]["instagram"], 1)
        self.assertEqual(out["candidates"][0]["platform"], "spotify")
        self.assertEqual(len(out["candidates"]), 3)

    def test_failed_query_records_error_and_continues(self):
        cls, instance = self._ddgs_mock([Exception("boom"), [{"title": "A", "href": "https://open.spotify.com/artist/aaa111bbb222", "body": ""}]])
        with patch.object(disc, "DDGS", cls), patch.object(disc.time, "sleep"):
            out = disc.discover_artists("indie folk", platforms=("spotify",))
        self.assertTrue(out["errors"])
        self.assertEqual(out["counts"].get("spotify"), 1)

    def test_empty_niche(self):
        out = disc.discover_artists("  ")
        self.assertEqual(out["candidates"], [])
        self.assertTrue(out["errors"])

    def test_with_emails_enriches_spotify_candidates(self):
        results = [[{"title": "A | Spotify", "href": "https://open.spotify.com/artist/aaa111bbb222", "body": ""}]]
        cls, _ = self._ddgs_mock(results)
        fake_emails = {"anchor": {"id": "aaa111bbb222"}, "emails": [{"email": "booking@a.com"}]}
        with patch.object(disc, "DDGS", cls), patch.object(disc.time, "sleep"), \
             patch.object(email_finder, "find_artist_emails", return_value=fake_emails) as mock_find:
            out = disc.discover_artists("indie folk", platforms=("spotify",), with_emails=True)
        mock_find.assert_called_once()
        self.assertEqual(out["candidates"][0]["emails_result"]["emails"][0]["email"], "booking@a.com")


# ---------------------------------------------------------------------------
# email_verifier — MX-only check
# ---------------------------------------------------------------------------

class TestVerifyMX(unittest.TestCase):
    def _resolver(self, answers=None, exc=None):
        instance = MagicMock()
        if exc is not None:
            instance.resolve.side_effect = exc
        else:
            instance.resolve.return_value = answers
        return MagicMock(return_value=instance)

    def test_valid_mx(self):
        answers = [_Obj(exchange="mx1.test.com."), _Obj(exchange="mx2.test.com.")]
        with patch.object(email_verifier.dns.resolver, "Resolver", self._resolver(answers=answers)):
            out = email_verifier.verify_mx("booking@test.com")
        self.assertTrue(out["mx_valid"])
        self.assertEqual(out["mx_hosts"], ["mx1.test.com", "mx2.test.com"])

    def test_nxdomain(self):
        import dns.resolver
        with patch.object(email_verifier.dns.resolver, "Resolver", self._resolver(exc=dns.resolver.NXDOMAIN())):
            out = email_verifier.verify_mx("booking@doesnotexist.invalid")
        self.assertFalse(out["mx_valid"])

    def test_no_answer(self):
        import dns.resolver
        with patch.object(email_verifier.dns.resolver, "Resolver", self._resolver(exc=dns.resolver.NoAnswer())):
            out = email_verifier.verify_mx("booking@nomx.com")
        self.assertFalse(out["mx_valid"])

    def test_null_mx_means_no_mail(self):
        with patch.object(email_verifier.dns.resolver, "Resolver", self._resolver(answers=[_Obj(exchange=".")])):
            out = email_verifier.verify_mx("booking@nullmx.com")
        self.assertFalse(out["mx_valid"])

    def test_timeout_is_unknown_not_rejected(self):
        with patch.object(email_verifier.dns.resolver, "Resolver", self._resolver(exc=Exception("timed out"))):
            out = email_verifier.verify_mx("booking@slow.com")
        self.assertIsNone(out["mx_valid"])
        self.assertIn("timed out", out["error"])

    def test_invalid_domain(self):
        out = email_verifier.verify_mx("not-an-email")
        self.assertFalse(out["mx_valid"])

    def test_batch_dedupes(self):
        answers = [_Obj(exchange="mx.test.com.")]
        with patch.object(email_verifier.dns.resolver, "Resolver", self._resolver(answers=answers)):
            out = email_verifier.verify_emails(["A@x.com", "a@x.com", "b@y.com"])
        self.assertEqual(len(out), 2)


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------

class TestDiscoverEndpoint(unittest.TestCase):
    def setUp(self):
        self.client = FastAPITestClient(app)

    def test_requires_niche(self):
        r = self.client.get("/api/discover/artists", params={"niche": " "})
        self.assertEqual(r.status_code, 400)

    def test_returns_result_and_caches(self):
        fake = {"niche": "indie folk", "candidates": [], "counts": {}, "queries": [], "errors": [], "notes": []}
        with patch.object(disc, "discover_artists", return_value=fake) as mock_disc:
            r1 = self.client.get("/api/discover/artists", params={"niche": "indie folk"})
            r2 = self.client.get("/api/discover/artists", params={"niche": "indie folk"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(mock_disc.call_count, 1)
        self.assertTrue(r2.json().get("cache_hit"))

    def test_platforms_and_extra_parsed(self):
        fake = {"niche": "x", "candidates": [], "counts": {}, "queries": [], "errors": [], "notes": []}
        with patch.object(disc, "discover_artists", return_value=fake) as mock_disc:
            self.client.get("/api/discover/artists", params={"niche": "x", "platforms": "spotify,instagram", "extra": "india,hindi"})
        kwargs = mock_disc.call_args.kwargs
        self.assertEqual(kwargs["platforms"], ("spotify", "instagram"))
        self.assertEqual(kwargs["extra_terms"], ["india", "hindi"])


class TestEmailsVerifyMXEndpoint(unittest.TestCase):
    def setUp(self):
        self.client = FastAPITestClient(app)

    def test_verify_mx_attaches_mx_block(self):
        fake = {"anchor": {"id": "abc", "name": "A"}, "emails": [{"email": "booking@a.com"}],
                "sources_checked": {}, "web_crawl": [], "notes": []}
        mx = {"booking@a.com": {"email": "booking@a.com", "domain": "a.com", "mx_valid": True, "mx_hosts": ["mx.a.com"]}}
        with patch.object(email_finder, "find_artist_emails", return_value=fake), \
             patch.object(email_verifier, "verify_emails", return_value=mx):
            r = self.client.get("/api/emails/artist", params={"name": "A", "verify_mx": "true"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["emails"][0]["mx"]["mx_valid"])


if __name__ == "__main__":
    unittest.main()
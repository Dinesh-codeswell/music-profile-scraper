"""Network-free tests for the email discovery waterfall.

Mirrors test_social_providers.py style: unittest + TestClient, mock everything.
"""
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient as FastAPITestClient

from backend import email_extractor as ex
from backend import email_finder, web_crawler, youtube_provider
from backend.app import app


# ---------------------------------------------------------------------------
# email_extractor — normalization & junk filtering
# ---------------------------------------------------------------------------

class TestNormalizeAndJunk(unittest.TestCase):
    def test_normalize_strips_punctuation_and_lowercases(self):
        self.assertEqual(ex.normalize_email("Booking@Artist.COM."), "booking@artist.com")
        self.assertEqual(ex.normalize_email("x@y.com;"), "x@y.com")

    def test_normalize_rejects_malformed(self):
        for bad in ("no-at-sign", "a@@b.com", "a@b", "@b.com", "a@.com", "a@b..com"):
            with self.subTest(bad=bad):
                self.assertIsNone(ex.normalize_email(bad))

    def test_junk_asset_filenames(self):
        self.assertTrue(ex.is_junk_email("sprite@2x.png"))
        self.assertTrue(ex.is_junk_email("logo@3x.jpg"))

    def test_junk_placeholder_and_infra_domains(self):
        for e in ("a@example.com", "a@yourdomain.com", "abc@sentry.io",
                  "a@noreply.facebook.com", "a@schema.org"):
            with self.subTest(e=e):
                self.assertTrue(ex.is_junk_email(e))

    def test_junk_locals(self):
        for e in ("noreply@label.com", "no-reply@label.com",
                  "privacypolicy@wmg.com", "dmca@label.com"):
            with self.subTest(e=e):
                self.assertTrue(ex.is_junk_email(e))

    def test_junk_sentry_dsn_local(self):
        self.assertTrue(ex.is_junk_email("a" * 32 + "@sentry.example.org"))

    def test_junk_platform_notification_domains(self):
        for e in ("merch@patreon.com", "guidelines@patreon.com", "notify@substack.com",
                  "orders@bandcamp.com", "bounce@sendgrid.net"):
            with self.subTest(e=e):
                self.assertTrue(ex.is_junk_email(e))

    def test_junk_broken_unicode_escape_local(self):
        for e in ("u003eguidelines@patreon.com", "u003emerch@label.com", "u0026info@x.com"):
            with self.subTest(e=e):
                self.assertTrue(ex.is_junk_email(e))

    def test_junk_disposable_reuses_filter_engine(self):
        self.assertTrue(ex.is_junk_email("someone@niepodam.pl"))

    def test_real_addresses_pass(self):
        for e in ("booking@artist.com", "artistname@gmail.com", "mgmt@label.co.uk"):
            with self.subTest(e=e):
                self.assertFalse(ex.is_junk_email(e))


class TestClassifyRole(unittest.TestCase):
    def test_booking_prefixes(self):
        for e in ("booking@x.com", "mgmt@x.com", "management@x.com",
                  "press@x.com", "bookingxyz@x.com", "artist.booking@x.com"):
            with self.subTest(e=e):
                self.assertEqual(ex.classify_role(e), "booking")

    def test_general_prefixes(self):
        for e in ("info@x.com", "contact@x.com", "hello@x.com", "office@x.com"):
            with self.subTest(e=e):
                self.assertEqual(ex.classify_role(e), "general")

    def test_personal(self):
        self.assertEqual(ex.classify_role("johnsmith@gmail.com"), "personal")


# ---------------------------------------------------------------------------
# email_extractor — text / HTML extraction & merging
# ---------------------------------------------------------------------------

class TestExtraction(unittest.TestCase):
    def test_text_extraction(self):
        hits = ex.extract_from_text("Booking: booking@artist.com, say hi to info@artist.com!", "spotify_bio")
        emails = {h["email"] for h in hits}
        self.assertEqual(emails, {"booking@artist.com", "info@artist.com"})

    def test_text_obfuscated(self):
        hits = ex.extract_from_text("contact: management [at] label [dot] com", "instagram_bio")
        self.assertIn("management@label.com", {h["email"] for h in hits})
        self.assertEqual(hits[0]["source"], "obfuscated")

    def test_html_mailto_outranks_regex(self):
        html = '<a href="mailto:booking@artist.com?subject=Hi">mail</a><p>info@artist.com</p>'
        hits = ex.extract_from_html(html, "website", url="https://artist.com")
        by_email = {h["email"]: h for h in hits}
        self.assertEqual(by_email["booking@artist.com"]["source"], "mailto")
        self.assertGreater(by_email["booking@artist.com"]["score"], by_email["info@artist.com"]["score"])

    def test_html_entity_decoding(self):
        hits = ex.extract_from_html("press&#64;artist.com", "website")
        self.assertIn("press@artist.com", {h["email"] for h in hits})

    def test_merge_dedupe_rank_provenance(self):
        hits = (
            ex.extract_from_text("info@artist.com", "spotify_bio")
            + ex.extract_from_html('<a href="mailto:booking@artist.com">x</a>', "website_contact", url="https://artist.com/contact")
            + [ex.make_hit("booking@artist.com", "facebook_page_email", url="https://fb.com/artist")]
        )
        merged = ex.merge_hits(hits)
        self.assertEqual(merged[0]["email"], "booking@artist.com")
        self.assertEqual(merged[0]["rank"], 1)
        self.assertEqual(len(merged[0]["sources"]), 2)
        self.assertEqual(merged[1]["email"], "info@artist.com")

    def test_make_hit_rejects_junk(self):
        self.assertIsNone(ex.make_hit("noreply@x.com", "facebook_page_email"))


# ---------------------------------------------------------------------------
# youtube_provider — aboutChannelViewModel parsing
# ---------------------------------------------------------------------------

_VIEW_MODEL = {
    "channelId": "UCabcdefghijklmnopqrstuu",
    "description": "Official channel. Booking: booking@artist.com",
    "country": "India",
    "canonicalChannelUrl": "http://www.youtube.com/@artist",
    "subscriberCountText": "1.23M subscribers",
    "viewCountText": "45,678,901 views",
    "videoCountText": "120 videos",
    "joinedDateText": {"content": "Joined Jan 1, 2015"},
    "businessEmailRevealButton": {"buttonRenderer": {}},
    "links": [
        {"channelExternalLinkViewModel": {
            "title": {"content": "Instagram"},
            "link": {
                "content": "instagram.com/artist",
                "commandRuns": [{"onTap": {"innertubeCommand": {
                    "urlEndpoint": {"url": "https://www.youtube.com/redirect?q=https%3A%2F%2Finstagram.com%2Fartist"}
                }}}],
            },
        }},
        {"channelExternalLinkViewModel": {
            "title": {"content": "Website"},
            "link": {"content": "artist.com"},
        }},
    ],
}

# _find_key searches recursively, so shallow nesting exercises the same path.
_ABOUT_FIXTURE = {
    "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [
        {"tabRenderer": {"content": {"sectionListRenderer": {"contents": [
            {"itemSectionRenderer": {"contents": [
                {"aboutChannelRenderer": {"metadata": {"aboutChannelViewModel": _VIEW_MODEL}}}
            ]}}
        ]}}}}
    ]}},
}

_FIXTURE_HTML = (
    "<html><head><script>var ytInitialData = "
    + json.dumps(_ABOUT_FIXTURE)
    + ';</script></head><body>"externalId":"UCabcdefghijklmnopqrstuu"</body></html>'
)


class TestYouTubeAboutParsing(unittest.TestCase):
    def test_view_model_fields(self):
        about = youtube_provider._parse_about_view_model(_FIXTURE_HTML)
        self.assertIsNotNone(about)
        self.assertEqual(about["channel_id"], "UCabcdefghijklmnopqrstuu")
        self.assertIn("booking@artist.com", about["description"])
        self.assertEqual(about["country"], "India")
        self.assertEqual(about["view_count_text"], "45,678,901 views")
        self.assertTrue(about["has_business_email_button"])
        self.assertEqual(about["joined_date_text"], "Joined Jan 1, 2015")

    def test_redirect_unwrap_and_display_fallback(self):
        about = youtube_provider._parse_about_view_model(_FIXTURE_HTML)
        urls = [l["url"] for l in about["links"]]
        self.assertIn("https://instagram.com/artist", urls)
        self.assertIn("https://artist.com", urls)

    def test_missing_view_model_returns_none(self):
        self.assertIsNone(youtube_provider._parse_about_view_model("<html>no data</html>"))

    def test_fetch_uses_view_model(self):
        class FakeResponse:
            status_code = 200
            text = _FIXTURE_HTML

        with patch.object(youtube_provider.requests, "get", return_value=FakeResponse()):
            profile = youtube_provider.fetch("https://www.youtube.com/channel/UCabcdefghijklmnopqrstuu")
        self.assertEqual(profile.id, "UCabcdefghijklmnopqrstuu")
        self.assertIn("booking@artist.com", profile.bio)
        self.assertIn("https://instagram.com/artist", profile.external_links)
        self.assertEqual(profile.stats["total_views"], 45_678_901)
        self.assertEqual(profile.stats["country"], "India")
        self.assertEqual(profile.stats["joined_date"], "Jan 1, 2015")
        self.assertTrue(profile.stats["has_business_email_button"])
        self.assertEqual(profile.followers, 1_230_000)


# ---------------------------------------------------------------------------
# web_crawler — safety, link selection, bounded crawl
# ---------------------------------------------------------------------------

class TestWebCrawlerHelpers(unittest.TestCase):
    def test_safe_url_refuses_private_targets(self):
        for bad in ("http://localhost/x", "http://127.0.0.1/", "http://192.168.1.1/",
                    "http://10.0.0.5/", "http://[::1]/", "ftp://x.com", "file:///etc/passwd"):
            with self.subTest(bad=bad):
                self.assertFalse(web_crawler._is_safe_url(bad))
        self.assertTrue(web_crawler._is_safe_url("https://artist.com/contact"))

    def test_linkinbio_detection(self):
        self.assertTrue(web_crawler.is_linkinbio("https://linktr.ee/artist"))
        self.assertFalse(web_crawler.is_linkinbio("https://artist.com"))

    def test_contact_links_same_host_only(self):
        html = (
            '<a href="/contact">Contact</a><a href="/booking">Book</a>'
            '<a href="https://other.com/contact">Other</a><a href="/music">Music</a>'
        )
        links = web_crawler._contact_links(html, "https://artist.com/")
        self.assertEqual(links, ["https://artist.com/contact", "https://artist.com/booking"])

    def test_external_site_links_skip_social_and_self(self):
        html = (
            '<a href="https://instagram.com/artist">IG</a>'
            '<a href="https://linktr.ee/artist">LT</a>'
            '<a href="https://linktr.ee/artist/shop">Shop</a>'
            '<a href="https://artist-site.com">Site</a>'
        )
        links = web_crawler._external_site_links(html, "https://linktr.ee/artist")
        self.assertEqual(links, ["https://artist-site.com"])


class TestCrawlForEmails(unittest.TestCase):
    def _fake_get(self, pages):
        def get(url, **kwargs):
            class R:
                status_code = 200 if url in pages else 404
                text = pages.get(url, "")
            R.url = url
            return R()
        return get

    def test_homepage_follows_contact_page_and_caps(self):
        pages = {
            "https://artist.com/": '<a href="/contact">Contact</a><p>hi@artist.com</p>',
            "https://artist.com/contact": '<a href="mailto:booking@artist.com">Book</a>',
        }
        with patch.object(web_crawler.requests, "get", side_effect=self._fake_get(pages)):
            result = web_crawler.crawl_for_emails(["https://artist.com/"], max_pages=5)
        emails = {h["email"] for h in result["hits"]}
        self.assertEqual(emails, {"hi@artist.com", "booking@artist.com"})
        self.assertEqual(len(result["pages"]), 2)
        contact_hit = next(h for h in result["hits"] if h["email"] == "booking@artist.com")
        self.assertEqual(contact_hit["source"], "mailto")

    def test_max_pages_cap(self):
        pages = {"https://artist.com/": '<a href="/contact">c</a><a href="/about">a</a><a href="/press">p</a>'}
        with patch.object(web_crawler.requests, "get", side_effect=self._fake_get(pages)):
            result = web_crawler.crawl_for_emails(["https://artist.com/"], max_pages=1)
        self.assertEqual(len(result["pages"]), 1)

    def test_skips_social_wikipedia_and_dedupes_scheme(self):
        with patch.object(web_crawler.requests, "get", side_effect=self._fake_get({})) as mock_get:
            result = web_crawler.crawl_for_emails([
                "https://instagram.com/artist",
                "https://en.wikipedia.org/wiki/Artist",
                "https://artist.com",
                "http://www.artist.com/",
            ])
        # only the deduped artist.com seed is fetched; social/wiki never are
        self.assertEqual(mock_get.call_count, 1)
        self.assertEqual(len(result["pages"]), 1)
        self.assertEqual(result["pages"][0]["url"], "https://artist.com")

    def test_linkinbio_follows_personal_site(self):
        pages = {
            "https://linktr.ee/artist": '<a href="https://artist-site.com">Website</a>',
            "https://artist-site.com": '<p>booking@artist.com</p>',
        }
        with patch.object(web_crawler.requests, "get", side_effect=self._fake_get(pages)):
            result = web_crawler.crawl_for_emails(["https://linktr.ee/artist"])
        self.assertIn("booking@artist.com", {h["email"] for h in result["hits"]})


# ---------------------------------------------------------------------------
# email_finder — waterfall orchestration (all providers mocked)
# ---------------------------------------------------------------------------

class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _spotify_profile():
    return _Obj(
        name="Test Artist", url="https://open.spotify.com/artist/abc",
        biography="New album out now. Booking: booking@testartist.com",
        external_links=["https://instagram.com/testartist", "https://facebook.com/testartist",
                        "https://testartist.com"],
    )


def _ig_profile():
    return _Obj(
        bio="singer | mgmt [at] testartist [dot] com", url="https://instagram.com/testartist",
        external_links=["https://linktr.ee/testartist"],
    )


def _fb_profile():
    return _Obj(
        bio="Official page", url="https://facebook.com/testartist",
        raw={"page_email": "team@testartist.com", "page_website": "https://testartist.com"},
    )


def _yt_profile():
    return _Obj(
        handle="@testartist", url="https://youtube.com/@testartist",
        bio="For inquiries: press@testartist.com",
        external_links=["booking2@testartist.com"],
        stats={"has_business_email_button": True},
    )


class TestEmailFinderWaterfall(unittest.TestCase):
    def _run(self, query="Test Artist"):
        resolve = _Obj(resolved=True, id="abc", name="Test Artist", candidates=[])
        yt_resolve = _Obj(resolved=False, id=None, candidates=[_Obj(id="UCxyz", name="Test Artist")])
        crawl = {"hits": ex.extract_from_html('<a href="mailto:hello@testartist.com">x</a>', "website_contact", url="https://testartist.com/contact"), "pages": []}
        with patch.object(email_finder.spotify_provider, "resolve", return_value=resolve), \
             patch.object(email_finder.spotify_provider, "fetch_artist", return_value=_spotify_profile()), \
             patch.object(email_finder.instagram_provider, "fetch", return_value=_ig_profile()), \
             patch.object(email_finder.facebook_provider, "fetch", return_value=_fb_profile()), \
             patch.object(email_finder.youtube_provider, "resolve", return_value=yt_resolve), \
             patch.object(email_finder.youtube_provider, "fetch", return_value=_yt_profile()), \
             patch.object(email_finder.web_crawler, "crawl_for_emails", return_value=crawl) as mock_crawl:
            result = email_finder.find_artist_emails(query)
        return result, mock_crawl

    def test_waterfall_collects_all_sources(self):
        result, mock_crawl = self._run()
        emails = {e["email"] for e in result["emails"]}
        self.assertEqual(emails, {
            "booking@testartist.com",      # spotify bio
            "mgmt@testartist.com",         # IG obfuscated bio
            "team@testartist.com",         # FB page_email
            "press@testartist.com",        # YT description
            "booking2@testartist.com",     # YT email-as-link
            "hello@testartist.com",        # website crawl
        })
        # explicit FB contact field (general prefix, weight 25) outranks regex hits
        self.assertEqual(result["emails"][0]["email"], "team@testartist.com")
        self.assertEqual(result["emails"][0]["sources"][0]["platform"], "facebook_page_email")
        self.assertTrue(any(e["role"] == "booking" for e in result["emails"][:4]))
        # seeds passed to the crawler include spotify site, IG linktree, YT email-link filtered by crawler
        seeds = mock_crawl.call_args[0][0]
        self.assertIn("https://testartist.com", seeds)
        self.assertIn("https://linktr.ee/testartist", seeds)

    def test_provenance_and_statuses(self):
        result, _ = self._run()
        team = next(e for e in result["emails"] if e["email"] == "team@testartist.com")
        self.assertEqual(team["sources"][0]["platform"], "facebook_page_email")
        self.assertEqual(result["sources_checked"]["youtube"]["needs_confirmation"], True)
        self.assertTrue(result["sources_checked"]["youtube"]["has_business_email_button"])
        self.assertEqual(result["sources_checked"]["instagram"]["status"], "ok")

    def test_no_anchor_returns_error(self):
        resolve = _Obj(resolved=False, id=None, name=None, candidates=[])
        with patch.object(email_finder.spotify_provider, "resolve", return_value=resolve):
            result = email_finder.find_artist_emails("Nobody Here")
        self.assertIn("error", result)
        self.assertEqual(result["emails"], [])

    def test_spotify_url_anchor_skips_name_resolve(self):
        with patch.object(email_finder.spotify_provider, "resolve") as mock_resolve, \
             patch.object(email_finder.spotify_provider, "fetch_artist", return_value=_spotify_profile()), \
             patch.object(email_finder.instagram_provider, "fetch", return_value=_ig_profile()), \
             patch.object(email_finder.facebook_provider, "fetch", return_value=_fb_profile()), \
             patch.object(email_finder.youtube_provider, "resolve", return_value=_Obj(resolved=False, id=None, candidates=[])), \
             patch.object(email_finder.web_crawler, "crawl_for_emails", return_value={"hits": [], "pages": []}):
            result = email_finder.find_artist_emails("https://open.spotify.com/artist/abc123def456")
        mock_resolve.assert_not_called()
        self.assertEqual(result["anchor"]["id"], "abc123def456")
        self.assertIn("booking@testartist.com", {e["email"] for e in result["emails"]})

    def test_platform_failure_degrades_gracefully(self):
        resolve = _Obj(resolved=True, id="abc", name="Test Artist", candidates=[])
        with patch.object(email_finder.spotify_provider, "resolve", return_value=resolve), \
             patch.object(email_finder.spotify_provider, "fetch_artist", return_value=_spotify_profile()), \
             patch.object(email_finder.instagram_provider, "fetch", side_effect=RuntimeError("blocked")), \
             patch.object(email_finder.facebook_provider, "fetch", side_effect=ValueError("not found")), \
             patch.object(email_finder.youtube_provider, "resolve", side_effect=RuntimeError("down")), \
             patch.object(email_finder.web_crawler, "crawl_for_emails", return_value={"hits": [], "pages": []}):
            result = email_finder.find_artist_emails("Test Artist")
        self.assertEqual(result["sources_checked"]["instagram"]["status"], "error")
        self.assertEqual(result["sources_checked"]["facebook"]["status"], "error")
        self.assertEqual(result["sources_checked"]["youtube"]["status"], "error")
        self.assertIn("booking@testartist.com", {e["email"] for e in result["emails"]})


# ---------------------------------------------------------------------------
# API endpoint
# ---------------------------------------------------------------------------

class TestEmailsEndpoint(unittest.TestCase):
    def setUp(self):
        self.client = FastAPITestClient(app)

    def test_requires_name(self):
        r = self.client.get("/api/emails/artist", params={"name": " "})
        self.assertEqual(r.status_code, 400)

    def test_returns_result_and_caches(self):
        fake = {"anchor": {"id": "abc", "name": "Test Artist"}, "emails": [], "sources_checked": {}, "web_crawl": [], "notes": []}
        with patch.object(email_finder, "find_artist_emails", return_value=fake) as mock_find:
            r1 = self.client.get("/api/emails/artist", params={"name": "Test Artist"})
            r2 = self.client.get("/api/emails/artist", params={"name": "Test Artist"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(mock_find.call_count, 1)
        self.assertTrue(r2.json().get("cache_hit"))

    def test_no_anchor_maps_to_400(self):
        with patch.object(email_finder, "find_artist_emails", return_value={"error": "Could not resolve"}):
            r = self.client.get("/api/emails/artist", params={"name": "Nobody"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["detail"]["code"], "NO_ANCHOR")


if __name__ == "__main__":
    unittest.main()
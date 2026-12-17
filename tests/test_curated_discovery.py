"""Network-free tests for curated discovery, extended extraction, enrichment
and Excel export. Mirrors test_integrations.py style (mock all network)."""
import io
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient as FastAPITestClient
from openpyxl import load_workbook

from backend import artist_discovery as disc
from backend import (email_finder, export_excel, facebook_provider, instagram_provider,
                     twitter_provider, web_crawler, youtube_provider)
from backend.app import app


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


# ---------------------------------------------------------------------------
# Curated query library — syntax fixes + parameterisation
# ---------------------------------------------------------------------------

class TestCuratedQueries(unittest.TestCase):
    def test_syntax_fixes(self):
        qs = [q["query"] for q in disc.build_curated_queries(location="India", cities=["Mumbai", "Delhi"])]
        joined = "\n".join(qs)
        self.assertNotIn("@*", joined)                       # unsupported YT wildcard dropped
        self.assertNotIn("site:beacons.ai OR site:bio.link", joined)  # OR-sites split
        self.assertIn('intitle:("EPK" OR "press kit")', joined)       # grouped intitle
        self.assertIn("-builder", joined)                    # EPK-builder noise excluded
        self.assertIn('site:bandcamp.com "India"', joined)
        self.assertIn('"Mumbai, India"', joined)             # city matching
        self.assertIn("-inurl:/p/", joined)                  # kept for google
        self.assertTrue(any("site:beacons.ai" in q for q in qs))
        self.assertTrue(any("site:bio.link" in q for q in qs))

    def test_categories_and_year(self):
        qs = disc.build_curated_queries(location="India", categories=("bandcamp",), year=2026)
        self.assertTrue(all(q["category"] == "bandcamp" for q in qs))
        lists = disc.build_curated_queries(location="India", categories=("curated_lists",), year=2026)
        self.assertTrue(any("2026" in q["query"] for q in lists))

    def test_genres_and_negatives_substituted(self):
        qs = disc.build_curated_queries(location="India", genres=["bedroom pop"], negatives=["playback"], categories=("spotify",))
        self.assertIn('"bedroom pop"', qs[0]["query"])
        epk = disc.build_curated_queries(location="India", negatives=["Bollywood"], categories=("websites",))
        self.assertTrue(any('-"Bollywood"' in q["query"] for q in epk))

    def test_regional_gated_on_india(self):
        india = "\n".join(q["query"] for q in disc.build_curated_queries(location="India"))
        other = "\n".join(q["query"] for q in disc.build_curated_queries(location="Brazil"))
        self.assertIn("Shillong", india)
        self.assertNotIn("Shillong", other)


class TestSocialScopeExpansion(unittest.TestCase):
    def test_article_roundups_removed(self):
        qs = [q["query"] for q in disc.build_curated_queries(location="India")]
        joined = "\n".join(qs)
        self.assertNotIn("artists to watch", joined)
        self.assertNotIn("emerging artists", joined)
        self.assertNotIn('intitle:("indie artists"', joined)
        self.assertNotIn("curated_lists", disc._CURATED_CATEGORIES)

    def test_default_india_cities_and_states(self):
        qs = [q["query"] for q in disc.build_curated_queries(location="India")]
        joined = "\n".join(qs)
        for city in ("Mumbai", "Bangalore", "Chennai", "Kolkata", "Guwahati", "Shillong"):
            self.assertIn(city, joined)
        self.assertIn("Maharashtra", joined)  # state-scoped regional query
        self.assertIn("Meghalaya", joined)

    def test_explicit_cities_override_default(self):
        qs = [q["query"] for q in disc.build_curated_queries(location="India", cities=["Pune"])]
        joined = "\n".join(qs)
        self.assertIn("Pune", joined)
        self.assertNotIn("Ahmedabad", joined)  # default-only city replaced by explicit list

    def test_brazil_has_no_india_geography(self):
        qs = [q["query"] for q in disc.build_curated_queries(location="Brazil")]
        joined = "\n".join(qs)
        self.assertNotIn("Mumbai", joined)
        self.assertNotIn("Maharashtra", joined)
        self.assertNotIn("Shillong", joined)

    def test_expanded_social_keywords(self):
        ig = "\n".join(q["query"] for q in disc.build_curated_queries(location="India", categories=("instagram",)))
        sc = "\n".join(q["query"] for q in disc.build_curated_queries(location="India", categories=("soundcloud",)))
        sp = "\n".join(q["query"] for q in disc.build_curated_queries(location="India", categories=("spotify",)))
        self.assertIn("rapper", ig)
        self.assertIn("music producer", ig)
        self.assertIn("rapper", sc)
        self.assertIn("desi hip hop", sp)

    def test_expanded_linkinbio_hosts(self):
        qs = [q["query"] for q in disc.build_curated_queries(location="India", categories=("linkinbio",))]
        joined = "\n".join(qs)
        for host in ("site:linktr.ee", "site:beacons.ai", "site:bio.link", "site:solo.to", "site:heylink.me"):
            self.assertIn(host, joined)
        # extractor recognises the new hosts
        c = disc._extract_from_url("https://heylink.me/artistx", "T", "", "q")
        self.assertEqual(c[0]["platform"], "linkinbio")
        self.assertEqual(c[0]["handle"], "heylink.me/artistx")

    def test_more_queries_than_before(self):
        # Social categories now carry several keyword/city variants each.
        for cat in ("instagram", "twitter", "soundcloud", "spotify", "linkinbio"):
            qs = disc.build_curated_queries(location="India", categories=(cat,))
            self.assertGreaterEqual(len(qs), 4, cat)


# ---------------------------------------------------------------------------
# Extended extraction
# ---------------------------------------------------------------------------

class TestExtendedExtraction(unittest.TestCase):
    def test_bandcamp_subdomain_and_reserved(self):
        c = disc._extract_from_url("https://tienas.bandcamp.com/", "T", "", "q")
        self.assertEqual(c[0]["platform"], "bandcamp")
        self.assertEqual(c[0]["handle"], "tienas")
        self.assertEqual(disc._extract_from_url("https://daily.bandcamp.com/x", "T", "", "q"), [])

    def test_soundcloud_audiomack_reverbnation(self):
        for url, plat in (("https://soundcloud.com/artistx", "soundcloud"),
                          ("https://audiomack.com/artistx", "audiomack"),
                          ("https://www.reverbnation.com/artistx", "reverbnation")):
            c = disc._extract_from_url(url, "T", "", "q")
            self.assertEqual(c[0]["platform"], plat)
            self.assertEqual(c[0]["handle"], "artistx")
        self.assertEqual(disc._extract_from_url("https://soundcloud.com/discover", "T", "", "q"), [])

    def test_linkinbio_and_reserved(self):
        c = disc._extract_from_url("https://linktr.ee/artistx", "T", "", "q")
        self.assertEqual(c[0]["platform"], "linkinbio")
        self.assertEqual(c[0]["handle"], "linktr.ee/artistx")
        b = disc._extract_from_url("https://beacons.ai/artistx", "T", "", "q")
        self.assertEqual(b[0]["platform"], "linkinbio")
        self.assertEqual(disc._extract_from_url("https://beacons.ai/i/app-pages/link-in-bio", "T", "", "q"), [])

    def test_website_lead_only_for_relevant_category(self):
        url = "https://artistx.in/contact"
        self.assertEqual(disc._extract_from_url(url, "T", "", "q", category="websites")[0]["platform"], "website")
        self.assertEqual(disc._extract_from_url(url, "T", "", "q", category="epk")[0]["platform"], "website")
        self.assertEqual(disc._extract_from_url(url, "T", "", "q", category="bandcamp"), [])
        self.assertEqual(disc._extract_from_url(url, "T", "", "q"), [])

    def test_website_skip_hosts(self):
        self.assertEqual(disc._extract_from_url("https://en.wikipedia.org/wiki/X", "T", "", "q", category="websites"), [])
        self.assertEqual(disc._extract_from_url("https://epkbuilder.com/x", "T", "", "q", category="epk"), [])

    def test_curated_list_lead(self):
        c = disc._extract_from_url("https://homegrown.co.in/homegrown-creators/x", "T", "", "q", category="curated_lists")
        self.assertEqual(c[0]["platform"], "curated_list")

    def test_bandcamp_infrastructure_subdomains_reserved(self):
        for sub in ("artists", "home", "account"):
            self.assertEqual(disc._extract_from_url(f"https://{sub}.bandcamp.com", "T", "", "q"), [])

    def test_social_url_youtube_strips_at(self):
        self.assertEqual(disc._social_url("youtube", "@beingkarun"), "https://www.youtube.com/@beingkarun")
        self.assertEqual(disc._social_url("youtube", "beingkarun"), "https://www.youtube.com/@beingkarun")


# ---------------------------------------------------------------------------
# Search reliability
# ---------------------------------------------------------------------------

class TestSearchNoResults(unittest.TestCase):
    def test_no_results_retried_then_empty(self):
        from ddgs.exceptions import DDGSException
        fake = MagicMock()
        fake.text.side_effect = DDGSException("No results found.")
        with patch.object(disc.time, "sleep"):
            out = disc._search(fake, "q", 5)
        self.assertEqual(out, [])
        self.assertEqual(fake.text.call_count, disc._MAX_RETRIES + 1)

    def test_no_results_then_success(self):
        from ddgs.exceptions import DDGSException
        fake = MagicMock()
        fake.text.side_effect = [DDGSException("No results found."), [{"href": "x"}]]
        with patch.object(disc.time, "sleep"):
            out = disc._search(fake, "q", 5)
        self.assertEqual(out, [{"href": "x"}])


# ---------------------------------------------------------------------------
# Curated discovery orchestration
# ---------------------------------------------------------------------------

class TestCuratedDiscover(unittest.TestCase):
    def _ddgs(self, lists):
        inst = MagicMock()
        inst.text.side_effect = lists
        return MagicMock(return_value=inst)

    def test_curated_mode_via_location(self):
        results = [[{"title": "A | Spotify", "href": "https://open.spotify.com/artist/aaa111bbb222", "body": ""}],
                   [{"title": "B", "href": "https://open.spotify.com/artist/ccc333ddd444", "body": ""}]]
        with patch.object(disc, "DDGS", self._ddgs(results)), patch.object(disc.time, "sleep"):
            out = disc.discover_artists("", location="India", categories=("spotify",))
        self.assertEqual(out["mode"], "curated")
        self.assertEqual(out["counts"]["spotify"], 2)

    def test_off_platform_leads_are_dropped(self):
        """A Spotify-only run must not keep Instagram leads its queries surface."""
        results = [[{"title": "IG", "href": "https://www.instagram.com/someone/", "body": ""}],
                   [{"title": "S", "href": "https://open.spotify.com/artist/aaa111bbb222", "body": ""}]]
        with patch.object(disc, "DDGS", self._ddgs(results)), patch.object(disc.time, "sleep"):
            out = disc.discover_artists("", location="India", categories=("spotify",))
        self.assertEqual(list(out["counts"]), ["spotify"])
        self.assertTrue(any("outside the selected platforms" in n for n in out["notes"]))

    def test_website_leads_dedupe_by_url(self):
        results = [[{"title": "Site", "href": "https://artistx.in", "body": ""}],
                   [{"title": "Site dup", "href": "https://artistx.in", "body": ""}],
                   [{"title": "Other", "href": "https://artisty.in", "body": ""}]]
        with patch.object(disc, "DDGS", self._ddgs(results)), patch.object(disc.time, "sleep"):
            out = disc.discover_artists("", location="India", categories=("websites",))
        self.assertEqual(out["counts"]["website"], 2)


# ---------------------------------------------------------------------------
# Enrichment routing
# ---------------------------------------------------------------------------

class TestEnrichment(unittest.TestCase):
    def test_spotify_routes_to_waterfall(self):
        cand = {"platform": "spotify", "url": "https://open.spotify.com/artist/aaa111bbb222", "name": "A"}
        res = {"anchor": {"name": "Real Name"},
               "emails": [{"email": "booking@a.com", "role": "booking", "score": 40, "sources": [{"platform": "spotify_bio", "url": "u"}]}],
               "sources_checked": {"instagram": {"handle": "realhandle"}}}
        with patch.object(email_finder, "find_artist_emails", return_value=res):
            enr = disc._enrich_candidate(cand)
        self.assertEqual(enr["name"], "Real Name")
        self.assertEqual(enr["emails"][0]["email"], "booking@a.com")
        self.assertIn("https://www.instagram.com/realhandle/", enr["socials"])

    def test_twitter_routes_to_provider(self):
        cand = {"platform": "twitter", "handle": "artistx", "url": "https://x.com/artistx", "name": "A"}
        prof = _Obj(bio="booking@artistx.com", url="https://x.com/artistx",
                    external_links=["https://artistx.com"], stats={"location": "Mumbai"}, name="Artist X")
        with patch.object(twitter_provider, "fetch", return_value=prof):
            enr = disc._enrich_candidate(cand)
        self.assertIn("booking@artistx.com", [e["email"] for e in enr["emails"]])
        self.assertEqual(enr["location"], "Mumbai")
        self.assertIn("https://artistx.com", enr["socials"])

    def test_bandcamp_routes_to_crawler(self):
        cand = {"platform": "bandcamp", "handle": "artistx", "url": "https://artistx.bandcamp.com", "name": "A"}
        crawl = {"hits": [{"email": "hi@artistx.com", "role": "general", "score": 26, "source": "website", "url": "https://artistx.bandcamp.com", "context": None}],
                 "pages": [], "social_links": ["https://instagram.com/artistx"]}
        with patch.object(web_crawler, "crawl_for_emails", return_value=crawl):
            enr = disc._enrich_candidate(cand)
        self.assertIn("hi@artistx.com", [e["email"] for e in enr["emails"]])
        self.assertIn("https://instagram.com/artistx", enr["socials"])

    def test_curated_list_mines_social_links(self):
        cand = {"platform": "curated_list", "url": "https://homegrown.co.in/x", "name": "List"}
        resp = _Obj(status_code=200, text='<a href="https://instagram.com/artist1">a</a><a href="https://x.com/artist2">b</a>')
        with patch("curl_cffi.requests.get", return_value=resp):
            enr = disc._enrich_candidate(cand)
        self.assertIn("https://instagram.com/artist1", enr["socials"])
        self.assertEqual(enr["emails"], [])


# ---------------------------------------------------------------------------
# Snippet + bio capture (no partial truncation)
# ---------------------------------------------------------------------------

class TestSnippetAndBio(unittest.TestCase):
    def test_full_snippet_not_truncated(self):
        body = "x" * 800 + " tail@email.com"
        c = disc._extract_from_url("https://artistx.in/contact", "T", body, "q", category="websites")
        self.assertEqual(c[0]["snippet"], body.strip())
        self.assertGreater(len(c[0]["snippet"]), 300)

    def test_instagram_bio_captured(self):
        prof = _Obj(bio="singer-songwriter | booking@artistx.com | Mumbai", external_links=[],
                    url="https://www.instagram.com/artistx/", name="Artist X")
        cand = {"platform": "instagram", "handle": "artistx", "url": prof.url, "name": "A"}
        with patch.object(instagram_provider, "fetch", return_value=prof):
            enr = disc._enrich_candidate(cand)
        self.assertEqual(enr["bio"], prof.bio)

    def test_twitter_bio_captured(self):
        prof = _Obj(bio="indie artist, mgmt: hi@artistx.com", external_links=[],
                    url="https://x.com/artistx", name="Artist X", stats={"location": "Pune"})
        cand = {"platform": "twitter", "handle": "artistx", "url": prof.url, "name": "A"}
        with patch.object(twitter_provider, "fetch", return_value=prof):
            enr = disc._enrich_candidate(cand)
        self.assertEqual(enr["bio"], prof.bio)

    def test_youtube_bio_captured(self):
        prof = _Obj(bio="Official channel. Contact: booking@artistx.com", external_links=[],
                    url="https://www.youtube.com/@artistx", name="Artist X")
        cand = {"platform": "youtube", "handle": "artistx", "url": prof.url, "name": "A"}
        with patch.object(youtube_provider, "fetch", return_value=prof):
            enr = disc._enrich_candidate(cand)
        self.assertEqual(enr["bio"], prof.bio)

    def test_facebook_bio_falls_back_to_about(self):
        prof = _Obj(bio=None, external_links=[], url="https://www.facebook.com/artistx",
                    name="Artist X", raw={"page_about": "Indie band from Goa. gigs@artistx.com"})
        cand = {"platform": "facebook", "handle": "artistx", "url": prof.url, "name": "A"}
        with patch.object(facebook_provider, "fetch", return_value=prof):
            enr = disc._enrich_candidate(cand)
        self.assertEqual(enr["bio"], "Indie band from Goa. gigs@artistx.com")

    def test_spotify_bio_captured_from_anchor(self):
        res = {"anchor": {"name": "Real Name", "biography": "Full Spotify biography " * 30},
               "emails": [], "sources_checked": {}}
        cand = {"platform": "spotify", "url": "https://open.spotify.com/artist/aaa111bbb222", "name": "A"}
        with patch.object(email_finder, "find_artist_emails", return_value=res):
            enr = disc._enrich_candidate(cand)
        self.assertEqual(enr["bio"], res["anchor"]["biography"])

    def test_export_includes_full_bio_and_snippet(self):
        long_bio = "Biography line. " * 60
        long_snippet = "snippet " * 100
        result = {"candidates": [{
            "platform": "instagram", "url": "https://www.instagram.com/artistx/", "name": "A",
            "snippet": long_snippet, "matched_query": "q",
            "enrichment": {"name": "Artist X", "bio": long_bio, "socials": [], "emails": []},
        }]}
        rows = export_excel.build_export_rows(result)
        self.assertEqual(rows[0]["Bio"], long_bio)
        self.assertEqual(rows[0]["Snippet"], long_snippet)
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
            path = tmp.name
        export_excel.export_xlsx(result, path)
        wb = load_workbook(path)
        headers = [c.value for c in wb["Artists"][1]]
        self.assertIn("Bio", headers)
        bio_col = headers.index("Bio") + 1
        self.assertEqual(wb["Artists"].cell(row=2, column=bio_col).value, long_bio)


# ---------------------------------------------------------------------------
# Excel export
# ---------------------------------------------------------------------------

def _fake_result():
    return {"candidates": [{
        "platform": "spotify", "url": "https://open.spotify.com/artist/aaa111bbb222",
        "name": "A", "snippet": "indie folk", "matched_query": "site:open.spotify.com/artist India",
        "enrichment": {
            "name": "Real Name", "location": "Mumbai",
            "socials": ["https://instagram.com/real", "https://x.com/real"],
            "emails": [{"email": "booking@a.com", "role": "booking", "score": 40,
                        "sources": [{"platform": "spotify_bio", "url": "https://open.spotify.com/artist/aaa111bbb222"}]}],
        },
    }]}


class TestExportRows(unittest.TestCase):
    def test_build_export_rows(self):
        rows = export_excel.build_export_rows(_fake_result())
        self.assertEqual(rows[0]["Artist Name"], "Real Name")
        self.assertEqual(rows[0]["Source Platform"], "spotify")
        self.assertIn("booking@a.com", rows[0]["Emails"])
        self.assertEqual(rows[0]["Email Sources"], "spotify_bio")
        self.assertEqual(rows[0]["Top Role"], "booking")
        self.assertIn("https://instagram.com/real", rows[0]["Social Links"])

    def test_build_email_rows(self):
        rows = export_excel.build_email_rows(_fake_result())
        self.assertEqual(rows[0]["Email"], "booking@a.com")
        self.assertEqual(rows[0]["Found On"], "spotify_bio")
        self.assertEqual(rows[0]["Discovery Source"], "spotify")

    def test_unenriched_candidate_falls_back(self):
        res = {"candidates": [{"platform": "bandcamp", "url": "https://x.bandcamp.com", "name": "X"}]}
        rows = export_excel.build_export_rows(res)
        self.assertEqual(rows[0]["Emails"], "")
        self.assertEqual(rows[0]["Social Links"], "https://x.bandcamp.com")


class TestExportXlsx(unittest.TestCase):
    def test_writes_valid_workbook(self):
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
            path = tmp.name
        summary = export_excel.export_xlsx(_fake_result(), path)
        self.assertEqual(summary["artist_rows"], 1)
        self.assertEqual(summary["email_rows"], 1)
        wb = load_workbook(path)
        self.assertEqual(wb.sheetnames, ["Artists", "Emails"])
        ws = wb["Artists"]
        self.assertEqual(ws.cell(row=1, column=1).value, "Artist Name")
        self.assertEqual(ws.cell(row=2, column=1).value, "Real Name")
        self.assertEqual(wb["Emails"].cell(row=2, column=2).value, "booking@a.com")


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

class TestCuratedAPI(unittest.TestCase):
    def setUp(self):
        self.client = FastAPITestClient(app)

    def test_empty_niche_no_location_400(self):
        r = self.client.get("/api/discover/artists", params={"niche": " "})
        self.assertEqual(r.status_code, 400)

    def test_curated_params_parsed(self):
        fake = {"niche": "", "mode": "curated", "candidates": [], "counts": {}, "queries": [], "errors": [], "notes": []}
        with patch.object(disc, "discover_artists", return_value=fake) as mock_disc:
            r = self.client.get("/api/discover/artists", params={"location": "India", "cities": "Mumbai,Delhi", "genres": "indie folk", "categories": "bandcamp,spotify"})
        self.assertEqual(r.status_code, 200)
        kw = mock_disc.call_args.kwargs
        self.assertEqual(kw["cities"], ["Mumbai", "Delhi"])
        self.assertEqual(kw["categories"], ("bandcamp", "spotify"))
        self.assertTrue(kw["curated"] or kw["location"])

    def test_export_endpoint_returns_xlsx(self):
        with patch.object(disc, "discover_artists", return_value=_fake_result()):
            r = self.client.get("/api/discover/artists/export", params={"niche": "indie folk"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r.headers["content-type"])
        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ["Artists", "Emails"])
        self.assertEqual(wb["Artists"].cell(row=2, column=1).value, "Real Name")


if __name__ == "__main__":
    unittest.main()
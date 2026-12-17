"""Network-free tests for the MusicBrainz / Wikidata indie directory (Phase A)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend import artist_directory as ad
from backend import batch_runner as br
from backend import relevance as rel


def _mb_artist(mbid, name, tags, disamb=""):
    return {"id": mbid, "name": name, "disambiguation": disamb,
            "tags": [{"name": t} for t in tags], "country": "IN"}


class TestMusicBrainzSearch(unittest.TestCase):
    def test_parses_artists_and_tags(self):
        payload = {"count": 2, "artists": [
            _mb_artist("m1", "Peter Cat Recording Co.", ["indie pop", "indian jazz fusion"]),
            _mb_artist("m2", "Hardik Tongia", ["indie pop"], "Indian indie, pop and hip-hop artist"),
        ]}
        with patch.object(ad, "_mb_get", return_value=payload):
            out = ad.musicbrainz_search("indie pop", "IN", 10)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["name"], "Peter Cat Recording Co.")
        self.assertEqual(out[0]["mbid"], "m1")
        self.assertIn("indie pop", out[0]["tags"])
        self.assertEqual(out[1]["disambiguation"], "Indian indie, pop and hip-hop artist")

    def test_query_uses_country_and_tag(self):
        with patch.object(ad, "_mb_get", return_value={"artists": []}) as g:
            ad.musicbrainz_search("indie folk", "IN", 5)
        params = g.call_args.args[1] if len(g.call_args.args) > 1 else g.call_args.kwargs["params"]
        self.assertIn("country:IN", params["query"])
        self.assertIn('tag:"indie folk"', params["query"])


class TestPickBestUrl(unittest.TestCase):
    def test_spotify_preferred(self):
        rels = [("official homepage", "https://x.in"), ("spotify", "https://open.spotify.com/artist/abc"),
                ("instagram", "https://www.instagram.com/handle/")]
        self.assertEqual(ad._pick_best_url(rels), "https://open.spotify.com/artist/abc")

    def test_instagram_before_website(self):
        rels = [("official homepage", "https://x.in"), ("instagram", "https://www.instagram.com/handle/")]
        self.assertEqual(ad._pick_best_url(rels), "https://www.instagram.com/handle/")

    def test_website_fallback(self):
        rels = [("official homepage", "https://x.in"), ("wikidata", "https://www.wikidata.org/wiki/Q1")]
        self.assertEqual(ad._pick_best_url(rels), "https://x.in")

    def test_no_usable_url(self):
        self.assertIsNone(ad._pick_best_url([("wikidata", "https://www.wikidata.org/wiki/Q1")]))
        self.assertIsNone(ad._pick_best_url([]))


class TestBuildCandidates(unittest.TestCase):
    def test_platform_filter_drops_off_platform_artists(self):
        artists = [{"mbid": "m1", "name": "IG Only", "tags": ["indie pop"], "disambiguation": ""}]
        rels = [("instagram", "https://www.instagram.com/igonly/")]
        with patch.object(ad, "musicbrainz_search", return_value=artists), \
             patch.object(ad, "musicbrainz_urls", return_value=rels), \
             patch.object(ad, "_spotify_url", return_value=None):
            cands, errors = ad.build_candidates(tags=("indie pop",), platforms={"spotify"})
        self.assertEqual(cands, [])
        self.assertFalse(errors)

    def test_builds_spotify_candidate_with_genres(self):
        artists = [{"mbid": "m1", "name": "The Yellow Diary", "tags": ["indie pop"], "disambiguation": ""}]
        rels = [("spotify", "https://open.spotify.com/artist/spotifyid123"), ("instagram", "https://www.instagram.com/yellowdiary/")]
        with patch.object(ad, "musicbrainz_search", return_value=artists), \
             patch.object(ad, "musicbrainz_urls", return_value=rels), \
             patch.object(ad, "_spotify_url", return_value=None):
            cands, errors = ad.build_candidates(tags=("indie pop",), limit_per_tag=5)
        self.assertEqual(len(cands), 1)
        c = cands[0]
        self.assertEqual(c["platform"], "spotify")
        self.assertEqual(c["id"], "spotifyid123")
        self.assertEqual(c["name"], "The Yellow Diary")
        self.assertEqual(c["genres"], ["indie pop"])
        self.assertEqual(c["mbid"], "m1")
        self.assertFalse(errors)

    def test_spotify_anchor_preferred_over_mb_links(self):
        artists = [{"mbid": "m1", "name": "Some Indie Act", "tags": ["indie folk"], "disambiguation": ""}]
        rels = [("official homepage", "https://someindie.in")]
        with patch.object(ad, "musicbrainz_search", return_value=artists), \
             patch.object(ad, "musicbrainz_urls", return_value=rels), \
             patch.object(ad, "_spotify_url", return_value="https://open.spotify.com/artist/anchored123"):
            cands, _ = ad.build_candidates(tags=("indie folk",))
        self.assertEqual(cands[0]["platform"], "spotify")
        self.assertEqual(cands[0]["id"], "anchored123")

    def test_dedup_same_artist_across_tags(self):
        artists = [{"mbid": "m1", "name": "A", "tags": ["indie pop"], "disambiguation": ""}]
        rels = [("spotify", "https://open.spotify.com/artist/aaa111bbb222")]
        with patch.object(ad, "musicbrainz_search", return_value=artists), \
             patch.object(ad, "musicbrainz_urls", return_value=rels), \
             patch.object(ad, "_spotify_url", return_value=None):
            cands, _ = ad.build_candidates(tags=("indie pop", "indie folk"), limit_per_tag=5)
        self.assertEqual(len(cands), 1)

    def test_skips_artist_without_usable_link(self):
        artists = [{"mbid": "m1", "name": "A", "tags": [], "disambiguation": ""}]
        with patch.object(ad, "musicbrainz_search", return_value=artists), \
             patch.object(ad, "musicbrainz_urls", return_value=[("wikidata", "https://wikidata.org/Q1")]), \
             patch.object(ad, "_spotify_url", return_value=None):
            cands, _ = ad.build_candidates(tags=("indie pop",))
        self.assertEqual(cands, [])


class TestDiscoverGate(unittest.TestCase):
    def _cands(self):
        return [
            {"platform": "spotify", "id": "giant111aaa2", "handle": None,
             "url": "https://open.spotify.com/artist/giant111aaa2", "name": "Giant",
             "snippet": "", "matched_query": "mb", "genres": ["indie pop"], "mbid": "m1"},
            {"platform": "spotify", "id": "mid333ccc444", "handle": None,
             "url": "https://open.spotify.com/artist/mid333ccc444", "name": "Mid",
             "snippet": "", "matched_query": "mb", "genres": ["indie pop"], "mbid": "m2"},
        ]

    def test_enriches_and_gates(self):
        def enr(c, max_web_pages=4):
            ml = 45_000_000 if c["id"] == "giant111aaa2" else 200_000
            return {"name": c["name"], "socials": [], "emails": [], "monthly_listeners": ml,
                    "world_rank": None, "genres": c.get("genres"), "emails_result": None}
        with patch.object(ad, "build_candidates", return_value=(self._cands(), [])), \
             patch("backend.artist_discovery._enrich_candidate", side_effect=enr), \
             patch.object(ad.time, "sleep"):
            out = ad.discover(enrich=True, max_enrich=10, max_listeners=500_000)
        names = {c["enrichment"]["name"] for c in out["candidates"]}
        self.assertEqual(names, {"Mid"})
        self.assertEqual(out["filtered_out"], 1)
        self.assertEqual(out["counts"]["spotify"], 1)

    def test_genre_gate_drops_playback_even_if_small(self):
        cands = [{"platform": "spotify", "id": "x", "handle": None,
                  "url": "https://open.spotify.com/artist/x", "name": "Playback",
                  "snippet": "", "matched_query": "mb", "genres": ["playback singer"], "mbid": "m"}]
        def enr(c, max_web_pages=4):
            return {"name": c["name"], "socials": [], "emails": [], "monthly_listeners": 1000,
                    "world_rank": None, "genres": c.get("genres"), "emails_result": None}
        with patch.object(ad, "build_candidates", return_value=(cands, [])), \
             patch("backend.artist_discovery._enrich_candidate", side_effect=enr), \
             patch.object(ad.time, "sleep"):
            out = ad.discover(enrich=True, max_listeners=500_000)
        self.assertEqual(out["candidates"], [])
        self.assertEqual(out["filtered_out"], 1)


class TestBatchDirectoryStep(unittest.TestCase):
    _EMPTY = {"candidates": [], "counts": {}, "errors": [], "notes": [], "filtered_out": 0}

    def test_directory_step_merges_and_counts(self):
        dcand = {"platform": "spotify", "id": "dir111aaa222", "handle": None,
                 "url": "https://open.spotify.com/artist/dir111aaa222", "name": "Dir Indie",
                 "enrichment": {"name": "Dir Indie", "emails": [{"email": "d@x.com", "role": "personal", "score": 10, "sources": []}],
                                "tier": "emerging", "relevant": True}}
        dres = {"candidates": [dcand], "counts": {"spotify": 1}, "errors": [], "notes": [], "filtered_out": 0}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(br.artist_directory, "discover", return_value=dres) as dm, \
                 patch.object(br, "discover_artists", return_value=dict(self._EMPTY)):
                out = br.run_batch(categories=("spotify",), include_directory=True,
                                   excel_path=str(Path(d) / "o.xlsx"), history_path=str(Path(d) / "h.json"),
                                   progress=lambda s: None, max_total=50)
            dm.assert_called_once()
            self.assertEqual(out["total_artists"], 1)
            self.assertEqual(out["total_emails"], 1)
            self.assertEqual(out["categories"][0]["category"], "musicbrainz")

    def test_directory_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(br.artist_directory, "discover") as dm, \
                 patch.object(br, "discover_artists", return_value=dict(self._EMPTY)):
                br.run_batch(categories=("spotify",), excel_path=str(Path(d) / "o.xlsx"),
                             history_path=str(Path(d) / "h.json"), progress=lambda s: None)
            dm.assert_not_called()

    def test_directory_uses_user_genres_and_selected_platforms(self):
        """Opting in must not swap in the built-in tag list or other platforms."""
        empty = {"candidates": [], "errors": [], "filtered_out": 0}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(br.artist_directory, "discover", return_value=empty) as dm, \
                 patch.object(br, "discover_artists", return_value=dict(self._EMPTY)):
                br.run_batch(categories=("spotify",), genres=["indie pop", "rock", "devotional"],
                             include_directory=True, excel_path=str(Path(d) / "o.xlsx"),
                             history_path=str(Path(d) / "h.json"), progress=lambda s: None)
            kwargs = dm.call_args.kwargs
            self.assertEqual(kwargs["tags"], ("indie pop", "rock", "devotional"))
            self.assertEqual(kwargs["platforms"], {"spotify"})

    def test_directory_falls_back_to_builtin_tags_without_genres(self):
        empty = {"candidates": [], "errors": [], "filtered_out": 0}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(br.artist_directory, "discover", return_value=empty) as dm, \
                 patch.object(br, "discover_artists", return_value=dict(self._EMPTY)):
                br.run_batch(categories=("spotify",), include_directory=True,
                             excel_path=str(Path(d) / "o.xlsx"),
                             history_path=str(Path(d) / "h.json"), progress=lambda s: None)
            self.assertEqual(dm.call_args.kwargs["tags"], br.artist_directory.DEFAULT_TAGS)

    def test_directory_step_uses_shared_history(self):
        """The directory must obey the same skip-already-scraped dedup as search."""
        empty = {"candidates": [], "errors": [], "filtered_out": 0,
                 "history": {"skipped": 2, "recorded": 0, "total": 2}}
        with tempfile.TemporaryDirectory() as d:
            hp = str(Path(d) / "h.json")
            with patch.object(br.artist_directory, "discover", return_value=empty) as dm, \
                 patch.object(br, "discover_artists", return_value=dict(self._EMPTY)):
                out = br.run_batch(categories=("spotify",), include_directory=True,
                                   excel_path=str(Path(d) / "o.xlsx"),
                                   history_path=hp, progress=lambda s: None)
            kwargs = dm.call_args.kwargs
            self.assertTrue(kwargs["skip_scraped"])
            self.assertEqual(kwargs["history_path"], hp)
            self.assertEqual(out["categories"][0]["skipped"], 2)
            self.assertEqual(out["history"]["total"], 2)


class TestDiscoverHistory(unittest.TestCase):
    """Directory candidates must be recorded/filtered through scrape_history."""

    def _cands(self):
        return [
            {"platform": "spotify", "id": "aaa111bbb2", "handle": None,
             "url": "https://open.spotify.com/artist/aaa111bbb2", "name": "Fresh",
             "snippet": "", "matched_query": "mb", "genres": ["indie pop"], "mbid": "m1"},
            {"platform": "spotify", "id": "ccc333ddd4", "handle": None,
             "url": "https://open.spotify.com/artist/ccc333ddd4", "name": "Seen",
             "snippet": "", "matched_query": "mb", "genres": ["indie pop"], "mbid": "m2"},
        ]

    def _enr(self, c, max_web_pages=4):
        return {"name": c["name"], "socials": [], "emails": [], "monthly_listeners": 1000,
                "world_rank": None, "genres": c.get("genres"), "emails_result": None}

    def test_records_enriched_and_skips_seen_on_rerun(self):
        from backend import scrape_history as sh
        with tempfile.TemporaryDirectory() as d:
            hp = str(Path(d) / "h.json")
            # Pre-seed history with the "Seen" artist.
            h = sh.load(hp)
            sh.record(h, self._cands()[1], None)
            sh.save(hp, h)
            with patch.object(ad, "build_candidates", return_value=(self._cands(), [])), \
                 patch("backend.artist_discovery._enrich_candidate", side_effect=self._enr), \
                 patch.object(ad.time, "sleep"):
                out = ad.discover(enrich=True, max_enrich=10, max_listeners=None,
                                  skip_scraped=True, history_path=hp)
            names = {c["name"] for c in out["candidates"]}
            self.assertEqual(names, {"Fresh"})           # Seen filtered before enrichment
            self.assertEqual(out["history"]["skipped"], 1)
            self.assertEqual(out["history"]["recorded"], 1)
            # Fresh is now persisted, so a second run skips both.
            with patch.object(ad, "build_candidates", return_value=(self._cands(), [])), \
                 patch("backend.artist_discovery._enrich_candidate", side_effect=self._enr), \
                 patch.object(ad.time, "sleep"):
                out2 = ad.discover(enrich=True, max_enrich=10, max_listeners=None,
                                   skip_scraped=True, history_path=hp)
            self.assertEqual(out2["candidates"], [])
            self.assertEqual(out2["history"]["skipped"], 2)
            self.assertEqual(sh.count(sh.load(hp)), 2)

    def test_no_history_when_skip_disabled(self):
        with patch.object(ad, "build_candidates", return_value=(self._cands(), [])), \
             patch("backend.artist_discovery._enrich_candidate", side_effect=self._enr), \
             patch.object(ad.time, "sleep"):
            out = ad.discover(enrich=True, max_enrich=10, max_listeners=None)
        self.assertNotIn("history", out)
        self.assertEqual(len(out["candidates"]), 2)


if __name__ == "__main__":
    unittest.main()
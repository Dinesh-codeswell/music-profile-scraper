"""Network-free tests for Ko-fi / BeatStars creator surfaces folded into the
link-in-bio extractor (Phase B — social-seed sources, not direct-email providers)."""
import unittest

from backend import artist_discovery as disc


class TestCreatorExtraction(unittest.TestCase):
    def test_kofi_profile(self):
        out = disc._extract_from_url("https://ko-fi.com/someartist", "Some Artist", "", "q", "linkinbio")
        self.assertTrue(out)
        c = out[0]
        self.assertEqual(c["platform"], "linkinbio")
        self.assertEqual(c["url"], "https://ko-fi.com/someartist")

    def test_beatstars_profile(self):
        out = disc._extract_from_url("https://www.beatstars.com/prodbyindi", "Prod By Indi", "", "q", "linkinbio")
        self.assertTrue(out)
        self.assertEqual(out[0]["platform"], "linkinbio")
        self.assertEqual(out[0]["url"], "https://beatstars.com/prodbyindi")

    def test_kofi_shop_post_reserved(self):
        self.assertEqual(disc._extract_from_url("https://ko-fi.com/s/8773ddab55", "x", "", "q", "linkinbio"), [])

    def test_beatstars_marketplace_reserved(self):
        self.assertEqual(disc._extract_from_url("https://www.beatstars.com/marketplace", "x", "", "q", "linkinbio"), [])


class TestCreatorQueries(unittest.TestCase):
    def test_kofi_and_beatstars_queries_present(self):
        qs = disc.build_curated_queries(location="India", categories=("linkinbio",))
        joined = " ".join(q["query"] for q in qs)
        self.assertIn("site:ko-fi.com", joined)
        self.assertIn("site:beatstars.com", joined)


if __name__ == "__main__":
    unittest.main()
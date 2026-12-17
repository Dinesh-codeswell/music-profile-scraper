"""Network-free tests for the indie relevance gate (Phase 0)."""
import unittest
from unittest.mock import MagicMock, patch

from backend import relevance as rel


class TestClassify(unittest.TestCase):
    def test_giant_by_listeners(self):
        c = rel.classify(45_538_731)
        self.assertEqual(c["tier"], "giant")
        self.assertFalse(c["relevant"])

    def test_giant_by_world_rank_even_without_listeners(self):
        c = rel.classify(None, world_rank=84)
        self.assertEqual(c["tier"], "giant")
        self.assertFalse(c["relevant"])

    def test_established_above_default_ceiling(self):
        c = rel.classify(2_489_573)  # Prateek Kuhad
        self.assertEqual(c["tier"], "established")
        self.assertFalse(c["relevant"])

    def test_mid_tier_kept(self):
        c = rel.classify(229_677)  # When Chai Met Toast
        self.assertEqual(c["tier"], "mid")
        self.assertTrue(c["relevant"])

    def test_emerging_kept(self):
        c = rel.classify(12_000)
        self.assertEqual(c["tier"], "emerging")
        self.assertTrue(c["relevant"])

    def test_unknown_kept(self):
        c = rel.classify(None)
        self.assertEqual(c["tier"], "unknown")
        self.assertTrue(c["relevant"])

    def test_configurable_ceiling(self):
        # tighter ceiling drops a 229k mid act; looser keeps a 1.1M established act
        self.assertFalse(rel.classify(229_677, ceiling=200_000)["relevant"])
        self.assertTrue(rel.classify(1_135_379, ceiling=2_000_000)["relevant"])

    def test_mainstream_genre_gate(self):
        for g in ("playback singer", "Bollywood", "filmi", "film music"):
            c = rel.classify(10_000, genres=[g])
            self.assertEqual(c["tier"], "mainstream")
            self.assertFalse(c["relevant"])

    def test_indie_genre_not_gated(self):
        c = rel.classify(10_000, genres=["indie pop", "independent music"])
        self.assertTrue(c["relevant"])
        self.assertEqual(c["tier"], "emerging")

    def test_genre_gate_overrides_low_listeners(self):
        c = rel.classify(500, genres=["Indian playback"])
        self.assertFalse(c["relevant"])


class TestAssess(unittest.TestCase):
    def test_uses_injected_stats_no_network(self):
        with patch.object(rel, "fetch_popularity") as fp:
            c = rel.assess("X", monthly_listeners=100_000)
            fp.assert_not_called()
        self.assertEqual(c["tier"], "mid")

    def test_lookup_when_no_stats(self):
        with patch.object(rel, "fetch_popularity", return_value={"monthly_listeners": 30_000, "world_rank": None}) as fp:
            c = rel.assess("Some Indie Act")
            fp.assert_called_once_with("Some Indie Act")
        self.assertEqual(c["tier"], "emerging")
        self.assertTrue(c["relevant"])

    def test_lookup_disabled(self):
        with patch.object(rel, "fetch_popularity") as fp:
            c = rel.assess("X", lookup=False)
            fp.assert_not_called()
        self.assertEqual(c["tier"], "unknown")


class TestFetchPopularity(unittest.TestCase):
    def test_resolves_and_reads_stats(self):
        prof = MagicMock()
        prof.stats = {"monthly_listeners": 255_387, "followers": 168_861, "world_rank": None}
        resolve = MagicMock(id="abc", candidates=[])
        with patch("backend.spotify_provider.resolve", return_value=resolve), \
             patch("backend.spotify_provider.fetch_artist", return_value=prof):
            out = rel.fetch_popularity("Taba Chake")
        self.assertEqual(out["monthly_listeners"], 255_387)
        self.assertIsNone(out["world_rank"])

    def test_failure_returns_empty(self):
        with patch("backend.spotify_provider.resolve", side_effect=RuntimeError("boom")):
            self.assertEqual(rel.fetch_popularity("X"), {})

    def test_empty_name(self):
        self.assertEqual(rel.fetch_popularity(""), {})


if __name__ == "__main__":
    unittest.main()
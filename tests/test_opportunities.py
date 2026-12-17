"""Network-free tests for the opportunity-provider module (Phase 1).

Covers text normalization, record factories, the Songdew adapter (parse +
collect with injected fetchers), the provider history store, the pipeline
(grouping, direct-email extraction, shared-email dedupe, category filter,
history skip/record) and the three-sheet Excel export.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.opportunities import util, records, songdew, history, pipeline, export


def _detail(slug="melody-munchkin-2114", **over):
    d = {
        "id": 2114,
        "title": "Get featured on the Melody Munchkin IG Page",
        "opportunity_slug": slug,
        "opportunity_types_choice": "other",
        "partner": "Melody Munchkin",
        "partners_email": "ashishmor453@gmail.com",
        "about_partner": "<p>Melody Munchkin is an <strong>Instagram</strong> community.</p>",
        "genre_of_bands": "Acoustic,Alternative,Blues_n_RnB",
        "opportunity_city": "",
        "last_date_application": "2026-12-12",
        "mode_of_applying_google_form": "",
        "link_url_box": "",
        "badge": {"partner_name": "Melody Munchkin"},
    }
    d.update(over)
    return d


def _opp(name, email, category="other", source="songdew", title="T", url="https://x/o"):
    return records.make_opportunity(
        source=source, title=title, provider_name=name, provider_email=email,
        category=category, url=url,
    )


class TestUtil(unittest.TestCase):
    def test_strip_html(self):
        self.assertEqual(util.strip_html("<p>Hello <strong>world</strong></p>"), "Hello world")
        self.assertEqual(util.strip_html("a&amp;b<br>c"), "a&b c")
        self.assertEqual(util.strip_html(None), "")

    def test_normalize_name(self):
        self.assertEqual(util.normalize_name("  Melody   Munchkin "), "melody munchkin")
        self.assertEqual(util.normalize_name(None), "")

    def test_clean_genres(self):
        self.assertEqual(util.clean_genres("Acoustic,Blues_n_RnB, Pop"), ["Acoustic", "Blues n RnB", "Pop"])
        self.assertEqual(util.clean_genres(""), [])

    def test_normalize_category(self):
        self.assertEqual(util.normalize_category("Playlist"), "playlist")
        self.assertEqual(util.normalize_category("radio_play"), "radio_play")
        self.assertEqual(util.normalize_category("BTS"), "bts")
        self.assertEqual(util.normalize_category("Video Broadcast"), "video_broadcast")
        self.assertEqual(util.normalize_category("weird-unknown"), "other")
        self.assertEqual(util.normalize_category(None), "other")


class TestRecords(unittest.TestCase):
    def test_make_opportunity_normalizes(self):
        o = records.make_opportunity(source="songdew", title="T", provider_name="X",
                                     provider_email="  Foo@Bar.com ", category="Playlist")
        self.assertEqual(o["provider_email"], "foo@bar.com")
        self.assertEqual(o["category"], "playlist")

    def test_provider_key(self):
        self.assertEqual(records.provider_key("Melody Munchkin"), "provider:melody munchkin")
        p = records.make_provider("Glacer FM", category="radio_play", source="songdew")
        self.assertEqual(p["key"], "provider:glacer fm")
        self.assertEqual(p["sources"], ["songdew"])


class TestSongdewParse(unittest.TestCase):
    def test_parse_full(self):
        o = songdew.parse_opportunity(_detail())
        self.assertEqual(o["source"], "songdew")
        self.assertEqual(o["provider_name"], "Melody Munchkin")
        self.assertEqual(o["provider_email"], "ashishmor453@gmail.com")
        self.assertEqual(o["category"], "other")
        self.assertEqual(o["about"], "Melody Munchkin is an Instagram community.")
        self.assertEqual(o["genres"], ["Acoustic", "Alternative", "Blues n RnB"])
        self.assertEqual(o["deadline"], "2026-12-12")
        self.assertEqual(o["url"], "https://songdew.com/opportunities/melody-munchkin-2114")
        self.assertEqual(o["source_id"], "2114")

    def test_parse_partner_fallback_to_badge(self):
        o = songdew.parse_opportunity(_detail(partner="", partners_name=None))
        self.assertEqual(o["provider_name"], "Melody Munchkin")

    def test_parse_apply_url(self):
        o = songdew.parse_opportunity(_detail(mode_of_applying_google_form="https://forms.gle/x"))
        self.assertEqual(o["apply_url"], "https://forms.gle/x")


class TestSongdewCollect(unittest.TestCase):
    def test_collect_paginates_and_dedupes(self):
        pages = {
            0: {"records": [{"oppor_slug": "a-1"}, {"oppor_slug": "b-2"}]},
            2: {"records": [{"oppor_slug": "c-3"}]},
        }

        def listing_fetcher(*, offset, limit, **kw):
            return pages.get(offset, {"records": []})

        def detail_fetcher(slug):
            return _detail(slug=slug, id=slug, partner=slug, partners_email=f"{slug}@x.com")

        res = songdew.collect(max_opportunities=10, page_limit=2, delay=0,
                              listing_fetcher=listing_fetcher, detail_fetcher=detail_fetcher)
        self.assertEqual(len(res["opportunities"]), 3)
        self.assertEqual(res["notes"], [])

    def test_collect_respects_max(self):
        def listing_fetcher(**kw):
            return {"records": [{"oppor_slug": f"s-{i}"} for i in range(10)]}

        def detail_fetcher(slug):
            return _detail(slug=slug, id=slug)

        res = songdew.collect(max_opportunities=2, page_limit=10, delay=0,
                              listing_fetcher=listing_fetcher, detail_fetcher=detail_fetcher)
        self.assertEqual(len(res["opportunities"]), 2)

    def test_collect_detail_error_isolated(self):
        def listing_fetcher(**kw):
            return {"records": [{"oppor_slug": "good-1"}, {"oppor_slug": "bad-2"}]}

        def detail_fetcher(slug):
            if slug.startswith("bad"):
                raise RuntimeError("boom")
            return _detail(slug=slug, id=slug)

        res = songdew.collect(max_opportunities=10, page_limit=10, delay=0,
                              listing_fetcher=listing_fetcher, detail_fetcher=detail_fetcher)
        self.assertEqual(len(res["opportunities"]), 1)
        self.assertTrue(any("bad-2" in n for n in res["notes"]))


class TestHistory(unittest.TestCase):
    def test_roundtrip_and_seen(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "opp_hist.json"
            hist = history.load(path)
            self.assertEqual(history.count(hist), 0)
            prov = records.make_provider("Glacer FM", source="songdew")
            prov["emails"] = [{"email": "administrator@glacerfm.com"}]
            self.assertFalse(history.is_seen(hist, prov))
            history.record(hist, prov)
            history.save(path, hist)
            reloaded = history.load(path)
            self.assertTrue(history.is_seen(reloaded, prov))
            self.assertEqual(history.count(reloaded), 1)
            history.reset(path)
            self.assertEqual(history.count(history.load(path)), 0)


class TestPipeline(unittest.TestCase):
    def _run(self, opps, **kw):
        adapter = lambda **k: {"opportunities": opps, "notes": []}
        return pipeline.find_opportunity_contacts(adapters={"songdew": adapter}, delay=0, **kw)

    def test_grouping_and_direct_email(self):
        opps = [_opp("Melody Munchkin", "a@gmail.com", title="O1"),
                _opp("Melody Munchkin", "a@gmail.com", title="O2")]
        res = self._run(opps)
        self.assertEqual(res["counts"]["providers"], 1)
        self.assertEqual(res["counts"]["opportunities"], 2)
        self.assertEqual(res["counts"]["emails"], 1)
        prov = res["providers"][0]
        self.assertEqual(len(prov["opportunities"]), 2)
        self.assertEqual(prov["emails"][0]["email"], "a@gmail.com")
        self.assertEqual(prov["emails"][0]["sources"][0]["platform"], "songdew_api")

    def test_shared_email_deduped_across_providers(self):
        opps = [_opp("Melody Munchkin", "shared@gmail.com"),
                _opp("Unfiltered Folks", "shared@gmail.com")]
        res = self._run(opps)
        self.assertEqual(res["counts"]["providers"], 2)
        self.assertEqual(res["counts"]["emails"], 1)
        self.assertEqual(len(res["emails"][0]["providers"]), 2)
        self.assertTrue(any("shared" in n for n in res["notes"]))

    def test_category_filter(self):
        opps = [_opp("Glacer FM", "g@glacerfm.com", category="radio_play"),
                _opp("Melody", "m@gmail.com", category="other")]
        res = self._run(opps, category="radio_play")
        self.assertEqual(res["counts"]["opportunities"], 1)
        self.assertEqual(res["providers"][0]["name"], "Glacer FM")

    def test_junk_direct_email_dropped(self):
        res = self._run([_opp("Spam", "noreply@x.com")])
        self.assertEqual(res["counts"]["emails"], 0)

    def test_no_direct_email_note(self):
        res = self._run([_opp("NoEmail", None)])
        self.assertEqual(res["counts"]["emails"], 0)
        self.assertTrue(any("no direct email" in n for n in res["providers"][0]["notes"]))

    def test_skip_scraped_history(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "h.json")
            opps = [_opp("Glacer FM", "g@x.com")]
            r1 = self._run(opps, skip_scraped=True, history_path=path)
            self.assertEqual(r1["history"]["recorded"], 1)
            self.assertEqual(r1["counts"]["providers"], 1)
            r2 = self._run(opps, skip_scraped=True, history_path=path)
            self.assertEqual(r2["history"]["skipped"], 1)
            self.assertEqual(r2["counts"]["providers"], 0)
            self.assertEqual(r2["history"]["total"], 1)

    def test_source_error_isolated(self):
        def bad_adapter(**k):
            raise RuntimeError("api down")
        res = pipeline.find_opportunity_contacts(adapters={"songdew": bad_adapter}, delay=0)
        self.assertEqual(res["sources_checked"]["songdew"]["status"], "error")
        self.assertEqual(res["counts"]["providers"], 0)


class TestExport(unittest.TestCase):
    def test_three_sheets_and_rows(self):
        opps = [_opp("Glacer FM", "administrator@glacerfm.com", category="radio_play", title="Airplay"),
                _opp("Melody Munchkin", "a@gmail.com", title="Feature")]
        adapter = lambda **k: {"opportunities": opps, "notes": []}
        res = pipeline.find_opportunity_contacts(adapters={"songdew": adapter}, delay=0)
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "opps.xlsx")
            summary = export.export_opportunities_xlsx(res, path)
            self.assertEqual(summary["sheets"], ["Opportunities", "Providers", "Emails"])
            self.assertEqual(summary["opportunity_rows"], 2)
            self.assertEqual(summary["provider_rows"], 2)
            self.assertEqual(summary["email_rows"], 2)
            import openpyxl
            wb = openpyxl.load_workbook(path)
            self.assertEqual(wb.sheetnames, ["Opportunities", "Providers", "Emails"])
            self.assertEqual(wb["Opportunities"].max_row, 3)
            self.assertEqual(wb["Emails"].max_row, 3)

    def test_build_email_rows_shared_providers(self):
        opps = [_opp("A", "shared@gmail.com"), _opp("B", "shared@gmail.com")]
        adapter = lambda **k: {"opportunities": opps, "notes": []}
        res = pipeline.find_opportunity_contacts(adapters={"songdew": adapter}, delay=0)
        rows = export.build_email_rows(res)
        self.assertEqual(len(rows), 1)
        self.assertIn("A", rows[0]["Provider(s)"])
        self.assertIn("B", rows[0]["Provider(s)"])


if __name__ == "__main__":
    unittest.main()
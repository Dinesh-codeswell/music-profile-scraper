"""Network-free tests for the live scrape API (start / snapshot / SSE / export / stop)."""
import io
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend import live_api
from backend import live_events as le
from backend.app import app

_ARTIST_EV = {"type": "artist", "row": {"Artist Name": "A", "Source Platform": "spotify",
                                        "Emails": "a@b.com", "Tier": "emerging",
                                        "Monthly Listeners": 10000, "Profile URL": "https://open.spotify.com/artist/x"},
              "emails": ["a@b.com"], "tier": "emerging",
              "candidate": {"platform": "spotify", "url": "https://open.spotify.com/artist/x", "name": "A",
                            "enrichment": {"name": "A", "emails": [{"email": "a@b.com", "role": "booking",
                                                                    "score": 9, "sources": []}],
                                           "monthly_listeners": 10000, "tier": "emerging"}}}


def _wait_status(client, sid, want, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        snap = client.get(f"/api/live/{sid}").json()
        if snap["status"] == want:
            return snap
        time.sleep(0.02)
    raise AssertionError(f"session {sid} never reached {want}: {snap}")


class TestLiveAPI(unittest.TestCase):
    def setUp(self):
        le.reset()
        self.client = TestClient(app)

    def test_start_runs_batch_and_populates_rows(self):
        def fake(**kw):
            kw["event"](_ARTIST_EV)
            kw["progress"]("fake batch line")
            return {"total_artists": 1, "total_emails": 1, "excel": kw["excel_path"]}
        with patch.object(live_api.batch_runner, "run_batch", side_effect=fake):
            with self.client as c:
                sid = c.post("/api/live/start", json={"location": "India", "max_artists": 5,
                                                      "include_directory": False}).json()["session_id"]
                snap = _wait_status(c, sid, "completed")
        self.assertEqual(snap["counts"]["artists"], 1)
        self.assertEqual(snap["rows"][0]["Artist Name"], "A")

    def test_snapshot_exposes_resolved_config(self):
        """A resumed page must be able to show what actually ran."""
        def fake(**kw):
            return {"total_artists": 0}
        with patch.object(live_api.batch_runner, "run_batch", side_effect=fake):
            with self.client as c:
                sid = c.post("/api/live/start", json={
                    "categories": ["bandcamp"], "genres": ["indie pop", "devotional"],
                    "include_directory": False,
                }).json()["session_id"]
                snap = _wait_status(c, sid, "completed")
        self.assertEqual(snap["config"]["categories"], ["bandcamp"])
        self.assertEqual(snap["config"]["genres"], ["indie pop", "devotional"])
        self.assertFalse(snap["config"]["include_directory"])

    def test_export_xlsx_is_live_and_loadable(self):
        def fake(**kw):
            kw["event"](_ARTIST_EV)
            return {"total_artists": 1}
        with patch.object(live_api.batch_runner, "run_batch", side_effect=fake):
            with self.client as c:
                sid = c.post("/api/live/start", json={"include_directory": False}).json()["session_id"]
                _wait_status(c, sid, "completed")
                r = c.get(f"/api/live/{sid}/export.xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r.headers["content-type"])
        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb["Artists"].max_row, 2)
        self.assertEqual(wb["Emails"].max_row, 2)

    def test_export_includes_unenriched_leads_like_cli(self):
        """The live workbook must mirror the CLI's full lead set, not just contacts.

        run_batch accumulates enriched + unenriched candidates; the live download
        must contain every one of them so the two views never diverge.
        """
        enriched = {"platform": "spotify", "id": "x", "url": "https://open.spotify.com/artist/x",
                    "name": "A", "enrichment": {"name": "A", "emails": [
                        {"email": "a@b.com", "role": "booking", "score": 9, "sources": []}]}}
        lead = {"platform": "bandcamp", "handle": "ylead", "url": "https://bandcamp.com/ylead",
                "name": "Y Lead"}  # unenriched: no emails, still a sheet row

        def fake(**kw):
            kw["event"](_ARTIST_EV)  # only the enriched contact streams to the grid
            return {"total_artists": 2, "total_emails": 1, "candidates": [enriched, lead]}

        with patch.object(live_api.batch_runner, "run_batch", side_effect=fake):
            with self.client as c:
                sid = c.post("/api/live/start", json={"include_directory": False}).json()["session_id"]
                snap = _wait_status(c, sid, "completed")
                r = c.get(f"/api/live/{sid}/export.xlsx")
        # Grid is the enriched-contact feed (1 row); workbook is the full lead set (2).
        self.assertEqual(snap["counts"]["artists"], 1)
        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb["Artists"].max_row, 3)  # header + enriched + unenriched lead
        self.assertEqual(wb["Emails"].max_row, 2)   # header + the one contact email
        names = {wb["Artists"].cell(row=i, column=1).value for i in (2, 3)}
        self.assertEqual(names, {"A", "Y Lead"})

    def test_sse_stream_replays_completed(self):
        def fake(**kw):
            kw["event"](_ARTIST_EV)
            return {"total_artists": 1}
        with patch.object(live_api.batch_runner, "run_batch", side_effect=fake):
            with self.client as c:
                sid = c.post("/api/live/start", json={"include_directory": False}).json()["session_id"]
                _wait_status(c, sid, "completed")
                with c.stream("GET", f"/api/live/{sid}/events") as r:
                    self.assertEqual(r.headers["content-type"].split(";")[0], "text/event-stream")
                    body = "".join(r.iter_text())
        self.assertIn('"stage": "scraped"', body)
        self.assertIn('"stage": "completed"', body)

    def test_stop_sets_stopped_status(self):
        def fake(**kw):
            stop = kw["stop_check"]
            end = time.time() + 5
            while not stop() and time.time() < end:
                time.sleep(0.02)
            return {"total_artists": 0}
        with patch.object(live_api.batch_runner, "run_batch", side_effect=fake):
            with self.client as c:
                sid = c.post("/api/live/start", json={"include_directory": False}).json()["session_id"]
                time.sleep(0.05)
                c.post(f"/api/live/{sid}/stop")
                snap = _wait_status(c, sid, "stopped")
        self.assertEqual(snap["status"], "stopped")

    def test_unknown_session_404(self):
        with self.client as c:
            self.assertEqual(c.get("/api/live/nope").status_code, 404)

    def test_directory_is_opt_in_by_default(self):
        """The API must not quietly add the MusicBrainz source to a category run."""
        self.assertFalse(live_api.LiveStartRequest().include_directory)

    def test_second_start_is_rejected_while_running(self):
        """A double-click must not launch parallel scrapes."""
        release = threading.Event()

        def slow(**kw):
            release.wait(5)
            return {"total_artists": 0}

        with patch.object(live_api.batch_runner, "run_batch", side_effect=slow):
            with self.client as c:
                first = c.post("/api/live/start", json={"include_directory": False})
                self.assertEqual(first.status_code, 200)
                sid = first.json()["session_id"]

                second = c.post("/api/live/start", json={"include_directory": False})
                self.assertEqual(second.status_code, 409)
                detail = second.json()["detail"]
                self.assertEqual(detail["code"], "RUN_IN_PROGRESS")
                self.assertEqual(detail["session_id"], sid)

                release.set()
                _wait_status(c, sid, "completed")


if __name__ == "__main__":
    unittest.main()
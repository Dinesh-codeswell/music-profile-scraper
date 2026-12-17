"""Network-free tests for the live opportunity module: the opportunity sink,
the bytes export helper, the router (start/snapshot/SSE/export/stop/sessions),
and the shared global one-run guard across both modules.
"""
import io
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend import live_api, opportunity_live_api as ola
from backend import live_events as le
from backend.app import app
from backend.opportunities import export as opp_export

_PROV = {
    "name": "Curator X", "key": "provider:curator x", "category": "playlist",
    "sources": ["songdew"], "profiles": [{"platform": "instagram", "url": "https://instagram.com/curatorx"}],
    "opportunities": [{"title": "Indie Playlist", "url": "https://songdew.com/o/x"}],
    "emails": [{"email": "x@curator.com", "role": "booking", "score": 50,
                "sources": [{"platform": "songdew", "url": "https://songdew.com/o/x"}]}],
}
_PROV_EV = {
    "type": "provider",
    "row": {"Provider": "Curator X", "Category": "playlist", "Sources": "songdew",
            "Emails": "x@curator.com", "Top Role": "booking", "Opportunities": 1,
            "Profiles": "https://instagram.com/curatorx"},
    "emails": ["x@curator.com"],
    "email_details": _PROV["emails"],
    "provider": _PROV,
}
_OPP_EV = {
    "type": "opportunity",
    "row": {"Title": "Indie Playlist", "Provider": "Curator X", "Category": "playlist",
            "Source": "songdew", "Opportunity URL": "https://songdew.com/o/x",
            "Provider Email": "x@curator.com"},
}
_PAYLOAD = {
    "opportunities": [{"title": "Indie Playlist", "provider_name": "Curator X",
                       "category": "playlist", "source": "songdew",
                       "url": "https://songdew.com/o/x", "provider_email": "x@curator.com",
                       "genres": [], "city": "", "deadline": "", "apply_url": ""}],
    "providers": [_PROV],
    "emails": [{"email": "x@curator.com", "role": "booking", "score": 50,
                "sources": [{"platform": "songdew", "url": "https://songdew.com/o/x"}],
                "providers": ["Curator X"]}],
}


def _fake_batch(**kw):
    kw["event"](_OPP_EV)
    kw["event"](_PROV_EV)
    kw["progress"]("fake opportunity batch line")
    return {"total_providers": 1, "total_emails": 1, "total_opportunities": 1,
            "excel": kw["excel_path"], "export_payload": _PAYLOAD, "errors": []}


def _wait_status(client, sid, want, timeout=5.0):
    end = time.time() + timeout
    snap = {}
    while time.time() < end:
        snap = client.get(f"/api/opportunities/live/{sid}").json()
        if snap.get("status") == want:
            return snap
        time.sleep(0.02)
    raise AssertionError(f"session {sid} never reached {want}: {snap}")


class TestOpportunitySink(unittest.TestCase):
    def setUp(self):
        le.reset()

    def test_provider_and_opportunity_rows_and_counts(self):
        sid = le.create_session(kind="opportunity")
        sink = le.make_opportunity_sink(sid)
        sink(_OPP_EV)
        sink(_PROV_EV)
        snap = le.snapshot(sid)
        self.assertEqual(snap["kind"], "opportunity")
        self.assertEqual(snap["counts"]["providers"], 1)
        self.assertEqual(snap["counts"]["opportunities"], 1)
        self.assertEqual(snap["counts"]["emails"], 1)
        self.assertEqual(snap["rows"][0]["Provider"], "Curator X")
        self.assertEqual(snap["opportunities"][0]["Title"], "Indie Playlist")

    def test_duplicate_events_do_not_duplicate_rows(self):
        sid = le.create_session(kind="opportunity")
        sink = le.make_opportunity_sink(sid)
        sink(_PROV_EV)
        sink(_PROV_EV)
        sink(_OPP_EV)
        sink(_OPP_EV)
        snap = le.snapshot(sid)
        self.assertEqual(len(snap["rows"]), 1)
        self.assertEqual(len(snap["opportunities"]), 1)

    def test_fetch_reuses_preview_state(self):
        sid = le.create_session(kind="opportunity")
        sink = le.make_opportunity_sink(sid)
        sink({"type": "fetch", "url": "https://curator.com/contact", "status": "ok",
              "title": "Contact", "code": 200, "emails": 1})
        snap = le.snapshot(sid)
        self.assertEqual(snap["preview"]["url"], "https://curator.com/contact")
        self.assertEqual(snap["page_count"], 1)

    def test_export_payload_roundtrip(self):
        sid = le.create_session(kind="opportunity")
        le.set_export_payload(sid, _PAYLOAD)
        self.assertEqual(le.export_payload(sid)["providers"][0]["name"], "Curator X")


class TestBytesExport(unittest.TestCase):
    def test_three_sheets_loadable(self):
        data = opp_export.export_opportunities_xlsx_bytes(_PAYLOAD)
        wb = load_workbook(io.BytesIO(data))
        self.assertEqual(wb.sheetnames, ["Opportunities", "Providers", "Emails"])
        self.assertEqual(wb["Opportunities"].max_row, 2)
        self.assertEqual(wb["Providers"].max_row, 2)
        self.assertEqual(wb["Emails"].max_row, 2)


class TestOpportunityLiveAPI(unittest.TestCase):
    def setUp(self):
        le.reset()
        self.client = TestClient(app)

    def test_start_populates_provider_and_opportunity_rows(self):
        with patch.object(ola.opp_batch, "run_batch", side_effect=_fake_batch):
            with self.client as c:
                sid = c.post("/api/opportunities/live/start", json={"sources": ["songdew"]}).json()["session_id"]
                snap = _wait_status(c, sid, "completed")
        self.assertEqual(snap["kind"], "opportunity")
        self.assertEqual(snap["counts"]["providers"], 1)
        self.assertEqual(snap["counts"]["opportunities"], 1)
        self.assertEqual(snap["rows"][0]["Provider"], "Curator X")

    def test_snapshot_exposes_resolved_config(self):
        with patch.object(ola.opp_batch, "run_batch", side_effect=_fake_batch):
            with self.client as c:
                sid = c.post("/api/opportunities/live/start", json={
                    "sources": ["songdew"], "categories": ["playlist"], "keyword": "indie",
                }).json()["session_id"]
                snap = _wait_status(c, sid, "completed")
        self.assertEqual(snap["config"]["categories"], ["playlist"])
        self.assertEqual(snap["config"]["keyword"], "indie")

    def test_export_xlsx_three_sheets(self):
        with patch.object(ola.opp_batch, "run_batch", side_effect=_fake_batch):
            with self.client as c:
                sid = c.post("/api/opportunities/live/start", json={}).json()["session_id"]
                _wait_status(c, sid, "completed")
                r = c.get(f"/api/opportunities/live/{sid}/export.xlsx")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheetml", r.headers["content-type"])
        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ["Opportunities", "Providers", "Emails"])
        self.assertEqual(wb["Providers"].max_row, 2)

    def test_sse_stream_replays_provider_and_completed(self):
        with patch.object(ola.opp_batch, "run_batch", side_effect=_fake_batch):
            with self.client as c:
                sid = c.post("/api/opportunities/live/start", json={}).json()["session_id"]
                _wait_status(c, sid, "completed")
                with c.stream("GET", f"/api/opportunities/live/{sid}/events") as r:
                    self.assertEqual(r.headers["content-type"].split(";")[0], "text/event-stream")
                    body = "".join(r.iter_text())
        self.assertIn('"stage": "provider"', body)
        self.assertIn('"stage": "opportunity"', body)
        self.assertIn('"stage": "completed"', body)

    def test_stop_sets_stopped_status(self):
        def slow(**kw):
            stop = kw["stop_check"]
            end = time.time() + 5
            while not stop() and time.time() < end:
                time.sleep(0.02)
            return {"total_providers": 0, "export_payload": {"opportunities": [], "providers": [], "emails": []}}
        with patch.object(ola.opp_batch, "run_batch", side_effect=slow):
            with self.client as c:
                sid = c.post("/api/opportunities/live/start", json={}).json()["session_id"]
                time.sleep(0.05)
                c.post(f"/api/opportunities/live/{sid}/stop")
                snap = _wait_status(c, sid, "stopped")
        self.assertEqual(snap["status"], "stopped")

    def test_unknown_session_404(self):
        with self.client as c:
            self.assertEqual(c.get("/api/opportunities/live/nope").status_code, 404)

    def test_sessions_filtered_to_opportunity_kind(self):
        with patch.object(ola.opp_batch, "run_batch", side_effect=_fake_batch):
            with self.client as c:
                sid = c.post("/api/opportunities/live/start", json={}).json()["session_id"]
                _wait_status(c, sid, "completed")
                listing = c.get("/api/opportunities/live/sessions").json()["sessions"]
        self.assertTrue(all(s["kind"] == "opportunity" for s in listing))
        self.assertTrue(any(s["id"] == sid for s in listing))

    def test_second_start_rejected_while_running(self):
        release = threading.Event()

        def slow(**kw):
            release.wait(5)
            return {"total_providers": 0, "export_payload": {"opportunities": [], "providers": [], "emails": []}}
        with patch.object(ola.opp_batch, "run_batch", side_effect=slow):
            with self.client as c:
                first = c.post("/api/opportunities/live/start", json={})
                sid = first.json()["session_id"]
                second = c.post("/api/opportunities/live/start", json={})
                self.assertEqual(second.status_code, 409)
                self.assertEqual(second.json()["detail"]["session_id"], sid)
                release.set()
                _wait_status(c, sid, "completed")


class TestGlobalRunGuard(unittest.TestCase):
    """One global run at a time across BOTH modules (shared event bus)."""

    def setUp(self):
        le.reset()
        self.client = TestClient(app)

    def test_artist_run_blocks_opportunity_start(self):
        release = threading.Event()

        def slow_artist(**kw):
            release.wait(5)
            return {"total_artists": 0}
        with patch.object(live_api.batch_runner, "run_batch", side_effect=slow_artist):
            with self.client as c:
                artist_sid = c.post("/api/live/start", json={"include_directory": False}).json()["session_id"]
                r = c.post("/api/opportunities/live/start", json={})
                self.assertEqual(r.status_code, 409)
                detail = r.json()["detail"]
                self.assertEqual(detail["session_id"], artist_sid)
                self.assertEqual(detail["kind"], "artist")
                release.set()
                end = time.time() + 5
                while time.time() < end and c.get(f"/api/live/{artist_sid}").json()["status"] == "running":
                    time.sleep(0.02)

    def test_opportunity_run_blocks_artist_start(self):
        release = threading.Event()

        def slow_opps(**kw):
            release.wait(5)
            return {"total_providers": 0, "export_payload": {"opportunities": [], "providers": [], "emails": []}}
        with patch.object(ola.opp_batch, "run_batch", side_effect=slow_opps):
            with self.client as c:
                opp_sid = c.post("/api/opportunities/live/start", json={}).json()["session_id"]
                r = c.post("/api/live/start", json={"include_directory": False})
                self.assertEqual(r.status_code, 409)
                detail = r.json()["detail"]
                self.assertEqual(detail["session_id"], opp_sid)
                self.assertEqual(detail["kind"], "opportunity")
                release.set()
                _wait_status(c, opp_sid, "completed")


if __name__ == "__main__":
    unittest.main()
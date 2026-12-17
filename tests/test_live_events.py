"""Network-free tests for the live SSE event bus (PulseRadar-pattern port)."""
import asyncio
import json
import threading
import unittest
from unittest.mock import patch

from backend import live_events as le


class TestSessionState(unittest.TestCase):
    def setUp(self):
        le.reset()

    def test_create_snapshot_defaults(self):
        sid = le.create_session(excel_path="data/x.xlsx")
        snap = le.snapshot(sid)
        self.assertEqual(snap["status"], "running")
        self.assertEqual(snap["counts"], {"artists": 0, "emails": 0, "filtered": 0})
        self.assertEqual(snap["rows"], [])
        self.assertEqual(snap["excel_path"], "data/x.xlsx")

    def test_publish_updates_history_and_snapshot(self):
        sid = le.create_session()
        le.publish(sid, "search", message="indie pop India")
        snap = le.snapshot(sid)
        self.assertEqual(snap["stage"], "search")
        self.assertEqual(snap["message"], "indie pop India")
        self.assertEqual(snap["events"], 1)

    def test_publish_unknown_session_is_noop(self):
        le.publish("nope", "search", message="x")  # must not raise
        self.assertIsNone(le.snapshot("nope"))

    def test_sink_artist_updates_rows_counts_and_strips_candidate(self):
        sid = le.create_session()
        sink = le.make_sink(sid)
        sink({"type": "artist", "row": {"Artist Name": "A", "Emails": "a@b.com"},
              "emails": ["a@b.com"], "tier": "mid", "candidate": {"platform": "spotify", "id": "x"}})
        snap = le.snapshot(sid)
        self.assertEqual(snap["counts"]["artists"], 1)
        self.assertEqual(snap["counts"]["emails"], 1)
        self.assertEqual(len(snap["rows"]), 1)
        sess = le.get_session(sid)
        self.assertEqual(len(sess.candidates), 1)
        # the published SSE payload must NOT leak the bulky candidate dict
        last = json.loads(sess.history[-1])
        self.assertEqual(last["stage"], "scraped")
        self.assertIn("row", last["data"])
        self.assertNotIn("candidate", last["data"])

    def test_sink_gate_increments_filtered(self):
        sid = le.create_session()
        le.make_sink(sid)({"type": "gate", "name": "Giant", "tier": "giant"})
        self.assertEqual(le.snapshot(sid)["counts"]["filtered"], 1)

    def test_finish_sets_terminal_status(self):
        sid = le.create_session()
        le.finish(sid, "completed", message="done", data={"total_artists": 3})
        snap = le.snapshot(sid)
        self.assertEqual(snap["status"], "completed")
        self.assertEqual(snap["percent"], 100)
        self.assertEqual(json.loads(le.get_session(sid).history[-1])["stage"], "completed")


class TestStream(unittest.IsolatedAsyncioTestCase):
    async def test_thread_safe_publish_from_worker(self):
        le.reset()
        loop = asyncio.get_running_loop()
        sid = le.create_session(loop=loop)
        t = threading.Thread(target=lambda: le.publish(sid, "search", message="from-thread"))
        t.start()
        t.join()
        await asyncio.sleep(0.02)  # let call_soon_threadsafe fanout run
        self.assertEqual(le.snapshot(sid)["events"], 1)

    async def test_stream_replays_history_and_terminates(self):
        le.reset()
        sid = le.create_session(loop=asyncio.get_running_loop())
        le.publish(sid, "search", message="q1")
        le.publish(sid, "scraped", message="a1", data={"row": {"Artist Name": "A"}})
        le.finish(sid, "completed", message="done")
        got = []
        async for chunk in le.stream(sid):
            got.append(chunk)
        stages = [json.loads(c[len("data: "):])["stage"] for c in got if c.startswith("data: ")]
        self.assertEqual(stages, ["search", "scraped", "completed"])

    async def test_stream_heartbeat_on_idle(self):
        le.reset()
        sid = le.create_session(loop=asyncio.get_running_loop())
        with patch.object(le, "_HEARTBEAT_TIMEOUT", 0.05):
            gen = le.stream(sid)
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=1.0)
            self.assertEqual(chunk, ": ping\n\n")
            await gen.aclose()

    async def test_stream_live_fanout(self):
        le.reset()
        sid = le.create_session(loop=asyncio.get_running_loop())
        gen = le.stream(sid)
        # prime the generator so it subscribes (replay empty, then waits on queue)
        await asyncio.sleep(0)
        task = asyncio.create_task(gen.__anext__())
        await asyncio.sleep(0.02)
        le.publish(sid, "scraped", message="live", data={"row": {"Artist Name": "Z"}})
        chunk = await asyncio.wait_for(task, timeout=1.0)
        self.assertEqual(json.loads(chunk[len("data: "):])["message"], "live")
        await gen.aclose()


if __name__ == "__main__":
    unittest.main()
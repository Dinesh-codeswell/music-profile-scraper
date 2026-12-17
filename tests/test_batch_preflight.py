"""Network-free tests for the batch CLI preflight (fail fast on missing ddgs)."""
import unittest
from unittest.mock import patch

from backend import batch_runner as br


class TestPreflight(unittest.TestCase):
    def test_ok_when_ddgs_present(self):
        with patch.object(br.importlib.util, "find_spec", return_value=object()):
            self.assertIsNone(br._preflight())

    def test_message_when_ddgs_missing_wrong_interpreter(self):
        # Pretend we are a global Python (not the venv) so the venv-command branch fires.
        with patch.object(br.importlib.util, "find_spec", return_value=None), \
             patch.object(br.sys, "executable", r"C:\Python314\python.exe"):
            msg = br._preflight()
        self.assertIsNotNone(msg)
        self.assertIn("ddgs", msg)
        self.assertIn("run_batch.py", msg)
        self.assertIn(".venv", msg)

    def test_message_when_ddgs_missing_same_interpreter(self):
        with patch.object(br.importlib.util, "find_spec", return_value=None):
            msg = br._preflight()
        self.assertIsNotNone(msg)
        self.assertIn("ddgs", msg)
        self.assertIn("pip install", msg)

    def test_main_aborts_before_running(self):
        with patch.object(br, "_preflight", return_value="missing ddgs"), \
             patch.object(br, "run_batch") as run:
            code = br.main(["--no-directory"])
        self.assertEqual(code, 2)
        run.assert_not_called()

    def test_main_runs_when_preflight_ok(self):
        with patch.object(br, "_preflight", return_value=None), \
             patch.object(br, "run_batch", return_value={}) as run:
            code = br.main(["--no-directory"])
        self.assertEqual(code, 0)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
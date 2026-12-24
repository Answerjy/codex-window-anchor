import importlib.util
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "codex_window_anchor", ROOT / "codex_window_anchor.py"
)
anchor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(anchor)


class FakeServer:
    snapshots = []

    def __init__(self):
        self.snapshot = self.snapshots.pop(0)

    def rate_limits(self):
        return self.snapshot

    def close(self):
        pass


def snapshot(primary_used, reset_in, weekly_used=82, secondary=True):
    now = int(time.time())
    data = {
        "primary": {
            "usedPercent": primary_used,
            "windowDurationMins": 300,
            "resetsAt": now + reset_in,
        }
    }
    if secondary:
        data["secondary"] = {
            "usedPercent": weekly_used,
            "windowDurationMins": 10080,
            "resetsAt": now + 999999,
        }
    return data


class CheckOnceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        anchor.STATE_PATH = self.tmp / "state.json"
        anchor.LOG_PATH = self.tmp / "window_ping.log"
        anchor.AppServer = FakeServer
        FakeServer.snapshots = []

    def test_active_window_sleeps_15_minutes(self):
        FakeServer.snapshots = [snapshot(97, 11000)]
        message, sleep = anchor.check_once(False)
        self.assertIn("skip active", message)
        self.assertEqual(sleep, 900)

    def test_fresh_window_dry_run_would_ping(self):
        FakeServer.snapshots = [snapshot(0, 18000, weekly_used=99)]
        message, sleep = anchor.check_once(False)
        self.assertIn("dry-run would ping", message)
        self.assertEqual(sleep, 60)

    def test_weekly_exhausted_blocks_ping(self):
        FakeServer.snapshots = [snapshot(0, 18000, weekly_used=100)]
        message, _ = anchor.check_once(True)
        self.assertIn("weekly allowance exhausted", message)

    def test_already_anchored_window_is_skipped(self):
        FakeServer.snapshots = [snapshot(0, 17000)]
        message, _ = anchor.check_once(True)
        self.assertIn("already anchored", message)

    def test_missing_weekly_window_does_not_crash(self):
        FakeServer.snapshots = [snapshot(97, 11000, secondary=False)]
        message, _ = anchor.check_once(False)
        self.assertIn("weekly unknown", message)

    def test_ping_verifies_anchor_and_blocks_duplicate(self):
        anchor.time.sleep = lambda _: None
        anchor.send_ping = lambda: subprocess.CompletedProcess([], 0, stdout="OK")
        FakeServer.snapshots = [
            snapshot(0, 18000, weekly_used=99),
            snapshot(0, 17930, weekly_used=99),
        ]
        message, _ = anchor.check_once(True)
        self.assertIn("ping succeeded (verified)", message)

        FakeServer.snapshots = [snapshot(0, 18000)]
        message, _ = anchor.check_once(True)
        self.assertIn("ping interval guard", message)


if __name__ == "__main__":
    unittest.main()

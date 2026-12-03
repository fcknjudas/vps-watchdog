import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import watchdog


class TestChecks(unittest.TestCase):
    def test_disk_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertTrue(watchdog.check_disk([directory], 100)[0].ok)
            self.assertFalse(watchdog.check_disk([directory], 0)[0].ok)

    def test_memory_threshold(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write("MemTotal: 1000 kB\nMemAvailable: 400 kB\n")
            path = handle.name
        try:
            result = watchdog.check_memory(90, path)
            self.assertTrue(result.ok)
            self.assertAlmostEqual(result.value, 60.0, places=1)

            result = watchdog.check_memory(50, path)
            self.assertFalse(result.ok)
        finally:
            os.unlink(path)

    def test_load_per_cpu(self):
        result = watchdog.check_load(1.5, load1=4.0, cpu_count=2)
        self.assertFalse(result.ok)
        self.assertAlmostEqual(result.value, 2.0, places=2)

        result = watchdog.check_load(3.0, load1=4.0, cpu_count=2)
        self.assertTrue(result.ok)

    def test_missing_systemctl_is_skipped(self):
        with mock.patch("watchdog.subprocess.run", side_effect=FileNotFoundError):
            result = watchdog.check_services(["nginx"])[0]
        self.assertTrue(result.skipped)


class TestState(unittest.TestCase):
    def test_alert_recovery_and_cooldown(self):
        now = 1000.0
        alert = watchdog.CheckResult("disk:/", False, 95.0, 85.0, "disk full")
        ok = watchdog.CheckResult("disk:/", True, 40.0, 85.0, "disk ok")

        actions, state = watchdog.decide_actions([alert], {}, now, 60)
        self.assertEqual([kind for kind, _ in actions], ["alert"])
        self.assertEqual(state["disk:/"]["status"], "alert")

        actions, state = watchdog.decide_actions([alert], state, now + 10, 60)
        self.assertEqual(actions, [])

        actions, state = watchdog.decide_actions([alert], state, now + 120, 60)
        self.assertEqual([kind for kind, _ in actions], ["alert"])

        actions, state = watchdog.decide_actions([ok], state, now + 130, 60)
        self.assertEqual([kind for kind, _ in actions], ["recovery"])
        self.assertEqual(state["disk:/"]["status"], "ok")

    def test_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            watchdog.save_state(path, {"disk:/": {"status": "ok"}})
            self.assertEqual(watchdog.load_state(path)["disk:/"]["status"], "ok")

    def test_corrupt_state_is_ignored(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write("{not json")
            path = handle.name
        try:
            self.assertEqual(watchdog.load_state(path), {})
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()

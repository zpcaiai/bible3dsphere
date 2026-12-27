"""Actual POSIX child observations for the two BTPS host admission commands."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import audit_btps_checkout as checkout
from scripts import qualify_btps_locality as locality


class PinnedObserverTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.log = self.root / "observation.log"

    def observe(self, source, *, seconds=5, limit=4096):
        started = []
        observer = checkout.load_owned_observer()
        row = observer(
            [sys.executable, "-I", "-B", "-c", source],
            self.log, cwd=self.root, env={"PATH": "/usr/bin:/bin"},
            phase_seconds=seconds, cleanup_seconds=2, log_bytes=limit,
            on_started=lambda item: started.append(item["pid"]),
        )
        self.assertGreater(row["pid"], 0)
        self.assertEqual(started, [row["pid"]])
        self.assertEqual(row["cleanup"], "CONFIRMED_ABSENT")
        self.assertEqual(row["cleanupErrors"], [])
        with self.assertRaises(ProcessLookupError):
            os.killpg(row["pid"], 0)
        return row

    def test_both_commands_bind_the_same_reviewed_bytes_and_process_state(self):
        self.assertEqual(checkout.OBSERVER_BYTES, checkout.OBSERVER.stat().st_size)
        self.assertEqual(checkout.OBSERVER_SHA256, hashlib.sha256(checkout.OBSERVER.read_bytes()).hexdigest())
        self.assertIs(locality.load_owned_observer, checkout.load_owned_observer)
        self.assertIs(locality.load_owned_observer(), checkout.load_owned_observer())
        row = self.observe("import os; print(os.getpid())")
        self.assertEqual(int(self.log.read_text()), row["pid"])
        self.assertEqual((row["exitCode"], row["status"]), (0, "PASS"))

    def test_nonzero_child_status_is_not_lost(self):
        row = self.observe("raise SystemExit(19)")
        self.assertEqual((row["exitCode"], row["status"]), (19, "FAILED"))
        self.assertFalse(row["timedOut"] or row["logBudgetExceeded"])

    def test_git_failure_receipt_carries_the_pin_and_no_acceptance(self):
        empty = self.root / "empty"
        empty.mkdir()
        result = checkout.inspect_checkout(empty, "0" * 40, self.root / "observation")
        self.assertEqual(result["observer_sha256"], checkout.OBSERVER_SHA256)
        self.assertEqual(result["status"], "BLOCK")
        self.assertEqual(result["native_execution"], "NOT_RUN")
        self.assertNotEqual(result["phases"][-1]["exitCode"], 0)
        self.assertTrue(all(p["pid"] > 0 and p["cleanup"] == "CONFIRMED_ABSENT" for p in result["phases"]))

    def test_locality_refuses_oversized_observer_before_docker(self):
        # Exercise the size fence without allocating a file beyond the worker's write limit.
        source = Path(__file__).resolve().parents[2] / "bible" / "cuv_bible.csv"
        self.assertGreater(source.stat().st_size, 1024 * 1024)
        destination = self.root / "inspection"
        with patch.object(checkout, "OBSERVER", source):
            with self.assertRaisesRegex(ValueError, "HOST_OBSERVER_DRIFT"):
                locality.inventory(destination)
        self.assertFalse(any(destination.iterdir()))

    def test_timeout_terminates_owned_group(self):
        row = self.observe("import time; time.sleep(20)", seconds=0.3)
        self.assertTrue(row["timedOut"])
        self.assertEqual(row["status"], "FAILED")

    def test_output_budget_cannot_report_success(self):
        row = self.observe("print('x' * 5000)", limit=256)
        self.assertTrue(row["logBudgetExceeded"])
        self.assertLessEqual(self.log.stat().st_size, 256)
        self.assertEqual(row["status"], "FAILED")

    def test_untrusted_file_or_symlink_is_refused_even_after_success(self):
        checkout.load_owned_observer()
        raw = checkout.OBSERVER.read_bytes()
        copy = self.root / "observer.py"
        copy.write_bytes(raw + b"\nraise AssertionError('unverified bytes ran')\n")
        changed = self.root / "same-size.py"
        changed.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        truncated = self.root / "truncated.py"
        truncated.write_bytes(raw[:-1])
        link = self.root / "observer-link.py"
        link.symlink_to(checkout.OBSERVER)
        for path in (copy, changed, truncated, link):
            with self.subTest(path=path), patch.object(checkout, "OBSERVER", path):
                with self.assertRaisesRegex(ValueError, "HOST_OBSERVER_DRIFT"):
                    checkout.load_owned_observer()

    def test_invalid_module_cache_cannot_substitute_an_observer(self):
        with patch.dict(sys.modules, {"bytecode_owned_process": None}):
            row = self.observe("import json; print(json.dumps([42]))")
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(json.loads(self.log.read_bytes()), [42])

"""Verify the fixed router blob using real disposable Git object stores."""
import hashlib
import subprocess
import unittest
import zlib

import test_btps_r1_baseline as baseline


class R1StoredRouterIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.scenario = baseline.FixedR1BaselineTests()
        self.addCleanup(self.scenario.doCleanups)
        self.scenario.setUp()
        self.scenario.copy_baseline_objects(include_router_blob=True)
        repo = self.scenario.fixture.repo
        self.git = ["/usr/bin/git", "--no-replace-objects", "-C", str(repo)]
        self.payload = subprocess.check_output([*self.git, "cat-file", "blob", baseline.BLOB], timeout=5)
        self.object_path = repo / ".git" / "objects" / baseline.BLOB[:2] / baseline.BLOB[2:]
        self.assertTrue(self.object_path.is_file())

    def replace_disposable_object_contents(self, changed):
        raw = f"blob {len(changed)}\0".encode("ascii") + changed
        observed = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        self.assertNotEqual(observed, baseline.BLOB)
        self.object_path.chmod(0o600)
        self.object_path.write_bytes(zlib.compress(raw))
        self.assertEqual(self.scenario.fixture.git("cat-file", "-t", baseline.BLOB).stdout, "blob\n")
        self.assertEqual(
            subprocess.check_output([*self.git, "cat-file", "blob", baseline.BLOB], timeout=5),
            changed,
        )
        return observed

    def test_same_size_corruption_cannot_satisfy_the_fixed_blob_pin(self):
        changed = bytes([self.payload[0] ^ 1]) + self.payload[1:]
        observed = self.replace_disposable_object_contents(changed)
        result = self.scenario.observe(problem="R1_BASELINE_ROUTER_CONTENT_MISMATCH")
        self.assertEqual(result["observed_router_blob"], baseline.BLOB)
        self.assertEqual(result["observed_router_object_type"], "blob")
        self.assertEqual(result["observed_router_content_blob"], observed)

    def test_truncated_readable_object_cannot_satisfy_the_fixed_blob_pin(self):
        observed = self.replace_disposable_object_contents(self.payload[:-1])
        result = self.scenario.observe(problem="R1_BASELINE_ROUTER_CONTENT_MISMATCH")
        self.assertEqual(result["observed_router_content_blob"], observed)

    def test_valid_object_bytes_are_observed_through_the_checkout_cli(self):
        result = self.scenario.observe()
        self.assertEqual(result["observed_router_content_blob"], baseline.BLOB)

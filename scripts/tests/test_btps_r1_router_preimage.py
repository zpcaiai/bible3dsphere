"""Exercise the original R1 router preimage check with real Git and files."""
import json
import os
import subprocess
import sys
import unittest

import test_btps_checkout as fixtures
import test_btps_r1_baseline as baseline


class R1RouterPreimageTests(unittest.TestCase):
    def setUp(self):
        original = baseline.FixedR1BaselineTests()
        self.addCleanup(original.doCleanups)
        original.setUp()
        original.copy_baseline_objects(include_router_blob=True)
        self.fixture = original.fixture
        self.content = subprocess.check_output(
            ["/usr/bin/git", "--no-replace-objects", "-C", str(fixtures.ROOT),
             "cat-file", "blob", baseline.BLOB], timeout=5,
        )
        self.path = self.fixture.repo / baseline.ROUTER

    def publish_fixture(self, pathname):
        self.fixture.git("add", "--", str(pathname))
        self.fixture.git("commit", "-m", "give the disposable repository a clean router state")

    def put_router(self, content):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(content)
        self.publish_fixture(self.path)

    def observe(self, *, option="--require-r1-router-preimage", problem=None):
        f = self.fixture
        program = fixtures.ROOT / "scripts/audit_btps_checkout.py"
        script = os.environ.get("BTPS_R1_PREIMAGE_PROGRAM", str(program))
        command = [sys.executable, "-B"]
        if os.environ.get("BTPS_R1_PREIMAGE_COVERAGE"):
            command += ["-m", "coverage", "run", "--parallel-mode",
                        "--data-file", os.environ["BTPS_R1_PREIMAGE_COVERAGE"],
                        "--include", str(program)]
        head = f.git("rev-parse", "HEAD").stdout.strip()
        output = f.base / "preimage-observation"
        command += [script, str(f.repo), "--expected-commit", head,
                    "--output", str(output), option]
        run = subprocess.run(command, check=False, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 2 if problem else 0, run.stderr)
        receipt = json.loads(run.stdout)
        self.assertEqual(receipt, json.loads((output / "receipt.json").read_text()))
        self.assertEqual(receipt["r1_baseline"]["status"], "LOCAL_OBJECTS_MATCH")
        self.assertEqual(receipt["problems"], [problem] if problem else [])
        self.assertEqual(receipt["r1_01_acceptance"], "NOT_RUN")
        self.assertEqual(receipt["release_gate"], "BLOCK")
        self.assertEqual(f.git("status", "--porcelain").stdout, "")
        self.assertEqual(f.git("rev-parse", "HEAD").stdout.strip(), head)
        return receipt

    def test_exact_committed_preimage_matches(self):
        self.put_router(self.content)
        result = self.observe()["r1_router_preimage"]
        self.assertEqual(result["status"], "LOCAL_WORKTREE_BLOB_MATCH")
        self.assertEqual(result["observed_blob"], baseline.BLOB)
        self.assertEqual(result["size_bytes"], len(self.content))
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_equal_size_changed_router_blocks(self):
        changed = bytes([self.content[0] ^ 1]) + self.content[1:]
        self.put_router(changed)
        result = self.observe(problem="R1_ROUTER_PREIMAGE_BLOB_MISMATCH")["r1_router_preimage"]
        self.assertEqual(result["status"], "BLOCK")
        self.assertEqual(result["size_bytes"], len(changed))
        self.assertEqual(result["observed_blob"],
                         self.fixture.git("hash-object", "--no-filters", "--", baseline.ROUTER).stdout.strip())
        self.assertEqual(self.path.read_bytes(), changed)

    def test_wrong_size_blocks_before_hashing(self):
        self.put_router(self.content[:-1])
        result = self.observe(problem="R1_ROUTER_PREIMAGE_SIZE_MISMATCH")["r1_router_preimage"]
        self.assertEqual(result["size_bytes"], len(self.content) - 1)
        self.assertIsNone(result["observed_blob"])

    def test_missing_router_blocks(self):
        result = self.observe(problem="R1_ROUTER_PREIMAGE_UNSAFE_OR_UNAVAILABLE")["r1_router_preimage"]
        self.assertIsNone(result["observed_blob"])
        self.assertFalse(self.path.exists())

    def test_terminal_symlink_cannot_supply_matching_bytes(self):
        outside = self.fixture.base / "outside-router"
        outside.write_bytes(self.content)
        self.path.parent.mkdir(parents=True)
        self.path.symlink_to(outside)
        self.publish_fixture(self.path)
        self.observe(problem="R1_ROUTER_PREIMAGE_UNSAFE_OR_UNAVAILABLE")
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(outside.read_bytes(), self.content)

    def test_parent_symlink_cannot_supply_matching_bytes(self):
        outside = self.fixture.base / "outside-backend"
        router = outside / "routers" / "ai_formation.py"
        router.parent.mkdir(parents=True)
        router.write_bytes(self.content)
        backend = self.fixture.repo / "backend"
        backend.symlink_to(outside, target_is_directory=True)
        self.publish_fixture(backend)
        self.observe(problem="R1_ROUTER_PREIMAGE_UNSAFE_OR_UNAVAILABLE")
        self.assertTrue(backend.is_symlink())
        self.assertEqual(router.read_bytes(), self.content)

    def test_baseline_only_mode_does_not_require_current_router(self):
        receipt = self.observe(option="--require-r1-baseline")
        self.assertNotIn("r1_router_preimage", receipt)

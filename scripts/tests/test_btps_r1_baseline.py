"""Exercise the fixed R1 baseline on disposable, genuine Git object stores."""
import json
import os
import subprocess
import sys
import unittest

import test_btps_checkout as fixtures


BASE = "1c85c2d02cc23d50815d7e09f04a81a78d1fe41f"
BLOB = "49cdd37b59d4d986d07dffe34ccdab1002e18783"
ROUTER = "backend/routers/ai_formation.py"


class FixedR1BaselineTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CheckoutAdmissionTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def copy_baseline_objects(self, *, include_router_blob):
        f = self.fixture
        source = ["/usr/bin/git", "--no-replace-objects", "-C", str(fixtures.ROOT)]
        importer = ["/usr/bin/git", "--no-replace-objects", "-C", str(f.repo)]
        objects = [(BASE + ":.gitattributes", "blob"), (BASE, "commit"), (BASE + "^{tree}", "tree"),
                   (BASE + ":backend", "tree"), (BASE + ":backend/routers", "tree")]
        if include_router_blob:
            objects.append((BLOB, "blob"))
        for expression, kind in objects:
            identity = subprocess.check_output(
                [*source, "rev-parse", "--verify", expression], timeout=5,
            ).strip()
            content = subprocess.check_output(
                [*source, "cat-file", kind, identity.decode("ascii")], timeout=5,
            )
            written = subprocess.check_output(
                [*importer, "hash-object", "-w", "-t", kind, "--stdin"],
                input=content, timeout=5,
            ).strip()
            self.assertEqual(written, identity)

    def observe(self, *, strict=True, problem=None):
        f = self.fixture
        default = fixtures.ROOT / "scripts/audit_btps_checkout.py"
        program = os.environ.get("BTPS_R1_BASELINE_PROGRAM", str(default))
        command = [sys.executable, "-B"]
        if os.environ.get("BTPS_R1_BASELINE_COVERAGE"):
            command += ["-m", "coverage", "run", "--parallel-mode",
                        "--data-file", os.environ["BTPS_R1_BASELINE_COVERAGE"],
                        "--include", str(default)]
        output = f.base / "r1-observation"
        command += [program, str(f.repo), "--expected-commit", f.head, "--output", str(output)]
        if strict:
            command.append("--require-r1-baseline")
        run = subprocess.run(command, check=False, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 2 if problem else 0, run.stderr)
        receipt = json.loads(run.stdout)
        self.assertEqual(receipt, json.loads((output / "receipt.json").read_text()))
        self.assertEqual(receipt["problems"], [problem] if problem else [])
        self.assertEqual(receipt["r1_01_acceptance"], "NOT_RUN")
        self.assertEqual(receipt["release_gate"], "BLOCK")
        self.assertEqual(receipt["certification"], "NOT_CERTIFIED")
        self.assertTrue(receipt["phases"])
        self.assertTrue(all(p["pid"] > 0 and p["cleanup"] == "CONFIRMED_ABSENT"
                            for p in receipt["phases"]))
        if not strict:
            self.assertNotIn("r1_baseline", receipt)
            return receipt
        baseline = receipt["r1_baseline"]
        self.assertEqual(baseline["expected_commit"], BASE)
        self.assertEqual(baseline["router_path"], ROUTER)
        self.assertEqual(baseline["expected_router_blob"], BLOB)
        self.assertEqual(baseline["status"], "BLOCK" if problem else "LOCAL_OBJECTS_MATCH")
        return baseline

    def test_exact_baseline_and_blob_pass_through_cli(self):
        self.copy_baseline_objects(include_router_blob=True)
        baseline = self.observe()
        self.assertEqual(baseline["observed_commit"], BASE)
        self.assertEqual(baseline["observed_router_blob"], BLOB)
        self.assertEqual(baseline["observed_router_object_type"], "blob")
        self.assertNotEqual(self.fixture.head, BASE)

    def test_missing_fixed_commit_blocks(self):
        baseline = self.observe(problem="R1_BASELINE_COMMIT_UNAVAILABLE_OR_MISMATCHED")
        self.assertIsNone(baseline["observed_commit"])

    def test_missing_router_object_blocks_even_when_tree_names_exact_blob(self):
        self.copy_baseline_objects(include_router_blob=False)
        baseline = self.observe(problem="R1_BASELINE_ROUTER_OBJECT_UNAVAILABLE_OR_WRONG_TYPE")
        self.assertEqual(baseline["observed_router_blob"], BLOB)
        self.assertIsNone(baseline["observed_router_object_type"])

    def test_replacement_commit_cannot_substitute_for_original(self):
        self.copy_baseline_objects(include_router_blob=True)
        f = self.fixture
        f.git("replace", BASE, f.head)
        self.assertNotEqual(f.git("rev-parse", BASE + ":" + ROUTER, check=False).returncode, 0)
        self.assertEqual(self.observe()["observed_router_blob"], BLOB)
        self.assertEqual(f.git("rev-parse", "refs/replace/" + BASE).stdout.strip(), f.head)

    def test_generic_cli_remains_usable_without_r1_objects(self):
        self.assertEqual(self.observe(strict=False)["status"], "LOCAL_GIT_METADATA_CANDIDATE")

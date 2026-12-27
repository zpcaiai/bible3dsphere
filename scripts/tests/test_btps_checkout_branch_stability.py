"""Observe real branch changes without changing the disposable Git index."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_btps_checkout as fixtures


WORKER = r'''
import json, os, pathlib, runpy, subprocess, sys

program, directory, head, output, mode = sys.argv[1:]
root = pathlib.Path(directory)
git = ["/usr/bin/git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-C", directory]
env = {"PATH": "/usr/bin:/bin", "HOME": str(root.parent), "LC_ALL": "C",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
triggered = False

def change_branch(event, args):
    global triggered
    if event != "subprocess.Popen" or "status" not in args[1] or "--git-dir" not in args[1] or triggered:
        return
    triggered = True
    if mode == "switch":
        command = ["symbolic-ref", "HEAD", "refs/heads/other"]
    elif mode == "detach":
        command = ["update-ref", "--no-deref", "HEAD", head]
    else:
        assert mode == "stable"
        return
    subprocess.run(git + command, check=True, capture_output=True, timeout=5, env=env)

collector = None
if os.environ.get("BTPS_CHECKOUT_BRANCH_COVERAGE"):
    import coverage
    collector = coverage.Coverage(data_file=os.environ["BTPS_CHECKOUT_BRANCH_COVERAGE"],
                                  data_suffix=True, include=[program])
    collector.start()
sys.addaudithook(change_branch)
sys.argv = [program, directory, "--expected-commit", head, "--output", output]
try:
    runpy.run_path(program, run_name="__main__")
finally:
    if collector is not None:
        collector.stop()
        collector.save()
    print(json.dumps({"pid": os.getpid(), "triggered": triggered}), file=sys.stderr)
'''


class CheckoutBranchStabilityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CheckoutAdmissionTests("test_clean_checkout_actual_cli_is_only_metadata_candidate")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.git("branch", "other", self.fixture.head)

    def assert_cli(self, mode, expected_ref, problems):
        f = self.fixture
        index = f.repo / ".git/index"
        original = index.stat()
        original_digest = hashlib.sha256(index.read_bytes()).hexdigest()
        output = f.base / "observation"
        default = fixtures.ROOT / "scripts/audit_btps_checkout.py"
        program = os.environ.get("BTPS_CHECKOUT_BRANCH_TEST_PROGRAM", str(default))
        run = subprocess.run(
            [sys.executable, "-B", "-c", WORKER, program, str(f.repo), f.head, str(output), mode],
            capture_output=True, text=True, timeout=30,
        )

        report = json.loads(run.stdout)
        observed = json.loads(run.stderr)
        self.assertTrue(observed["triggered"])
        self.assertGreater(observed["pid"], 0)
        self.assertEqual(f.git("rev-parse", "HEAD").stdout.strip(), f.head)
        self.assertEqual((f.repo / ".git/HEAD").read_text().strip(), expected_ref or f.head)
        self.assertEqual(hashlib.sha256(index.read_bytes()).hexdigest(), original_digest)
        self.assertTrue(os.path.samestat(original, index.stat()))
        self.assertEqual(report["branch"], "refs/heads/candidate")
        self.assertEqual(report["actual_commit"], f.head)
        self.assertEqual(report["dirty_paths"], [])
        self.assertTrue(report["source_index_stable"])
        self.assertEqual(report["release_gate"], "BLOCK")
        self.assertEqual(report["r1_01_acceptance"], "NOT_RUN")
        self.assertTrue(all(p["cleanup"] == "CONFIRMED_ABSENT" and not p["cleanupErrors"]
                            for p in report["phases"]))
        self.assertEqual(run.returncode, 2 if problems else 0)
        self.assertEqual(report["problems"], problems)
        self.assertEqual(report["status"], "BLOCK" if problems else "LOCAL_GIT_METADATA_CANDIDATE")

    def test_same_commit_branch_switch_blocks(self):
        self.assert_cli("switch", "ref: refs/heads/other", ["BRANCH_CHANGED_DURING_INSPECTION"])

    def test_same_commit_detachment_blocks(self):
        self.assert_cli("detach", None, ["BRANCH_CHANGED_DURING_INSPECTION"])

    def test_unchanged_branch_retains_local_metadata_outcome(self):
        self.assert_cli("stable", "ref: refs/heads/candidate", [])

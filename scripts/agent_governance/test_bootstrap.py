"""Native Git fixtures exercise both fail-closed and installed baseline paths."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import check_governance as gate
from test_project_scope import commit, git


class BootstrapTest(unittest.TestCase):
    def test_installed_fixture_rejects_tampering_and_invalid_source(self):
        project = Path(__file__).resolve().parents[2]
        profile = json.loads((project / gate.PROFILE).read_text())
        paths = gate.REQUIRED | (gate.JSX_REQUIRED if profile["jsx"] else set())
        with tempfile.TemporaryDirectory(prefix="governance-fixture-") as tmp:
            workspace = Path(tmp).resolve()
            base, head = workspace / "base", workspace / "head"
            git(workspace, "init", "-q", str(base))
            for path in paths - {gate.human.ANCHOR}:
                target = base / path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(project / path, target)
            (base / "AGENTS.md").write_text("Read docs/agent-governance-bootstrap.md\n")
            commit(base)
            git(workspace, "clone", "-q", str(base), str(head))
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            env.pop("GITHUB_REPOSITORY", None)
            cmd = [sys.executable, str(base / gate.POLICY_DIR / "check_governance.py"),
                   "all", "--candidate", str(head), "--trusted", str(base)]

            def verify(code, expected):
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=40, env=env)
                self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
                self.assertIn(expected, proc.stdout + proc.stderr)

            verify(1, "governance-manifest.json")
            key = workspace / "fixture-only"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                           check=True, capture_output=True, timeout=15)
            kind, payload, *_ = Path(str(key) + ".pub").read_text().split()
            (base / gate.human.ANCHOR).write_text(f"fixture {kind} {payload}\n")
            manifest = {"schema": 1, "pinned": {
                path: "sha256:" + hashlib.sha256((base / path).read_bytes()).hexdigest()
                for path in sorted(paths)
            }}
            (base / gate.human.MANIFEST).write_text(json.dumps(manifest))
            commit(base)
            git(head, "pull", "-q", "--ff-only")
            name = "screen.jsx" if profile["jsx"] else "feature.py"
            valid = "const screen = <Page title='Hello' />;\n" if profile["jsx"] else "answer = 40 + 2\n"
            invalid = "const screen = <Page>;\n" if profile["jsx"] else "answer = (\n"
            (head / name).write_text(valid)
            commit(head)
            verify(0, name)
            (head / name).write_text(invalid)
            commit(head)
            verify(1, "JAVASCRIPT_PARSE_FAILED" if profile["jsx"] else "GOVERNANCE-FAIL")
            (head / name).write_text(valid)
            (head / gate.POLICY_DIR / "unexpected.py").write_text("x = 1\n")
            commit(head)
            verify(1, "UNPINNED_GOVERNANCE_FILES")
            (head / gate.POLICY_DIR / "unexpected.py").unlink()
            (head / gate.PROFILE).write_text('{"jsx": false, "repository": "other"}')
            commit(head)
            verify(1, "PROTECTED_BLOB_CHANGED")


if __name__ == "__main__":
    unittest.main()

"""Actual pinned-source audits and export-tampering rejection, stdlib only.

Set BTPS_V110_ARCHIVE, BTPS_RECOVERED_EXPORT and BTPS_MANIFEST_EXPORT to explicit
source/evidence files. Missing fixtures fail; tests never fetch data or skip.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "audit_btps_sources.py"
spec = importlib.util.spec_from_file_location("btps_source_audit", SCRIPT)
audit_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit_module)


class BTPSSourceAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Path(os.environ["BTPS_V110_ARCHIVE"])
        cls.recovered = Path(os.environ["BTPS_RECOVERED_EXPORT"])
        cls.manifest = Path(os.environ["BTPS_MANIFEST_EXPORT"])
        cls.payloads = Path(os.environ["BTPS_DATABASE_PAYLOADS"])
        cls.recovery_data = json.loads(cls.recovered.read_bytes())
        cls.manifest_data = json.loads(cls.manifest.read_bytes())

    def rejected_recovery(self, change):
        data = copy.deepcopy(self.recovery_data)
        change(data)
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "export.json"
            altered.write_text(json.dumps(data, ensure_ascii=False))
            with self.assertRaises(audit_module.SourceAuditError):
                audit_module.audit(self.archive, altered, self.manifest)

    def test_actual_857_payloads_and_database_digest_fields_match(self):
        result = audit_module.audit(self.archive, self.recovered, self.manifest)
        self.assertEqual(result["matched_payloads"], 857)
        self.assertEqual(result["supplied_payloads"], 650)
        self.assertEqual(result["recovered_payloads"], 207)
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["historical_missing_publication_flags"], 107)
        self.assertTrue(result["database_manifest_matched"])
        self.assertFalse(result["publication_authorized"])
        self.assertFalse(result["database_connection_performed"])
        self.assertEqual(result["certification"], "NOT_CERTIFIED")

    def test_archive_only_retains_exact_missing_denominator(self):
        result = audit_module.audit(self.archive)
        self.assertEqual(result["matched_payloads"], 650)
        self.assertEqual(len(result["missing"]), 207)
        self.assertEqual(sum(row["kind"] == "cases" for row in result["missing"]), 30)
        self.assertEqual(result["release_gate"], "BLOCK")

    def test_all_database_payloads_are_recomputed_not_just_digest_fields(self):
        result = audit_module.audit(self.archive, self.recovered, self.manifest, self.payloads)
        self.assertEqual(result["database_payloads_recomputed"], 857)
        self.assertTrue(all(pid > 0 for pid in result["submitted_readback_pids"]))
        self.assertFalse(result["publication_authorized"])

    def test_full_readback_payload_tampering_is_rejected(self):
        data = json.loads(self.payloads.read_bytes())
        data["rows"][0]["payload"]["title"] = "tampered after readback"
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "payloads.json"
            altered.write_text(json.dumps(data, ensure_ascii=False))
            with self.assertRaises(audit_module.SourceAuditError):
                audit_module.audit(self.archive, self.recovered, self.manifest, altered)

    def test_boolean_readback_pid_is_rejected(self):
        data = json.loads(self.payloads.read_bytes())
        data["rows"][0]["readback_pid"] = True
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "payloads.json"
            altered.write_text(json.dumps(data, ensure_ascii=False))
            with self.assertRaises(audit_module.SourceAuditError):
                audit_module.audit(self.archive, self.recovered, self.manifest, altered)

    def test_modified_content_is_rejected(self):
        self.rejected_recovery(lambda data: data["rows"][0]["payload"].update(title="altered content"))

    def test_truncated_export_is_rejected(self):
        self.rejected_recovery(lambda data: data.update(truncated=True))

    def test_missing_row_is_rejected(self):
        self.rejected_recovery(lambda data: data["rows"].pop())

    def test_duplicate_recovery_identity_is_rejected(self):
        self.rejected_recovery(lambda data: data["rows"].__setitem__(1, data["rows"][0]))

    def test_boolean_version_is_rejected(self):
        self.rejected_recovery(lambda data: data["rows"][0].update(version=True))

    def test_payload_identity_does_not_echo_export_identity(self):
        self.rejected_recovery(lambda data: data["rows"][0]["payload"].update(id="wrong-asset"))

    def test_changed_source_package_binding_is_rejected(self):
        self.rejected_recovery(lambda data: data["rows"][0].update(source_package_sha256="0" * 64))

    def test_boolean_row_count_is_rejected(self):
        self.rejected_recovery(lambda data: data.update(totalRowCount=True))

    def test_database_manifest_cannot_drop_an_old_version(self):
        data = copy.deepcopy(self.manifest_data)
        data["rows"][0] = data["rows"][1]
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "manifest.json"
            altered.write_text(json.dumps(data))
            with self.assertRaises(audit_module.SourceAuditError):
                audit_module.audit(self.archive, self.recovered, altered)

    def test_symlink_export_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            link = Path(directory) / "export.json"
            link.symlink_to(self.recovered)
            with self.assertRaises(OSError):
                audit_module.audit(self.archive, link, self.manifest)

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(audit_module.SourceAuditError):
            audit_module.parse_json('{"truncated":true,"truncated":false}')

    def test_nonfinite_json_is_rejected(self):
        with self.assertRaises(audit_module.SourceAuditError):
            audit_module.parse_json('{"value":NaN}')

    def test_fifo_is_rejected_before_waiting_for_a_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            fifo = Path(directory) / "source.json"
            os.mkfifo(fifo)
            code = (
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from audit_btps_sources import read_bytes; read_bytes(sys.argv[2])"
            )
            try:
                result = subprocess.run(
                    [sys.executable, "-B", "-c", code, str(SCRIPT.parent), str(fifo)],
                    capture_output=True, text=True, timeout=2,
                )
            except subprocess.TimeoutExpired:
                self.fail("FIFO input blocked before its regular-file check")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Unsafe input size/type", result.stderr)

    def test_altered_archive_cannot_supply_new_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "altered.zip"
            original = self.archive.read_bytes()
            archive.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.assertRaises(audit_module.SourceAuditError):
                audit_module.audit(archive)

    def test_real_cli_blocks_incomplete_but_reports_complete_source_identity(self):
        partial = subprocess.run([
            sys.executable, "-B", str(SCRIPT), "--archive", str(self.archive), "--require-complete",
        ], capture_output=True, text=True, timeout=10)
        self.assertEqual(partial.returncode, 2, partial.stderr)
        self.assertEqual(len(json.loads(partial.stdout)["missing"]), 207)
        complete = subprocess.run([
            sys.executable, "-B", str(SCRIPT), "--archive", str(self.archive),
            "--recovered-export", str(self.recovered), "--database-manifest", str(self.manifest),
            "--require-complete",
        ], capture_output=True, text=True, timeout=10)
        self.assertEqual(complete.returncode, 0, complete.stderr)
        result = json.loads(complete.stdout)
        self.assertEqual(result["matched_payloads"], 857)
        self.assertFalse(result["publication_authorized"])
        self.assertEqual(result["release_gate"], "BLOCK")


if __name__ == "__main__":
    unittest.main()

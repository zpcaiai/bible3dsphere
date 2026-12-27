"""Real exported-row provenance joins; no database or authentication claims."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit_btps_sources as source


class ReadbackProvenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Path(os.environ['BTPS_V110_ARCHIVE'])
        cls.recovered = Path(os.environ['BTPS_RECOVERED_EXPORT'])
        cls.manifest = Path(os.environ['BTPS_MANIFEST_EXPORT'])
        cls.payloads = Path(os.environ['BTPS_DATABASE_PAYLOADS'])
        cls.recovery_rows = json.loads(cls.recovered.read_bytes())['rows']
        cls.full_export = json.loads(cls.payloads.read_bytes())
        cls.manifest_export = json.loads(cls.manifest.read_bytes())
        cls.recovered_keys = {(r['asset_kind'], r['asset_id'], r['version']) for r in cls.recovery_rows}

    def changed_origin(self, exported, *, recovered):
        data = copy.deepcopy(exported)
        row = next(row for row in data['rows']
                   if ((row['asset_kind'], row['asset_id'], row['version']) in self.recovered_keys) == recovered)
        row['source_package_sha256'] = '0' * 64 if row['source_package_sha256'] != '0' * 64 else '1' * 64
        return data

    def reject_full_origin(self, *, recovered, manifest):
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / 'payloads.json'
            altered.write_text(json.dumps(self.changed_origin(self.full_export, recovered=recovered)))
            with self.assertRaisesRegex(source.SourceAuditError, 'Full-payload source-package binding mismatch'):
                source.audit(self.archive, self.recovered, self.manifest if manifest else None, altered)

    def test_recovered_payload_wrong_origin_is_rejected_with_manifest(self):
        self.reject_full_origin(recovered=True, manifest=True)

    def test_recovered_payload_wrong_origin_is_rejected_without_manifest(self):
        self.reject_full_origin(recovered=True, manifest=False)

    def test_supplied_payload_wrong_origin_is_rejected_with_manifest(self):
        self.reject_full_origin(recovered=False, manifest=True)

    def test_changed_manifest_origin_cannot_agree_only_with_itself(self):
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / 'manifest.json'
            altered.write_text(json.dumps(self.changed_origin(self.manifest_export, recovered=False)))
            with self.assertRaisesRegex(source.SourceAuditError, 'Full-payload source-package binding mismatch'):
                source.audit(self.archive, self.recovered, altered, self.payloads)

    def assert_counts(self, result, matched, unanchored):
        self.assertEqual(result['database_payload_provenance_matched'], matched)
        self.assertEqual(result['database_payload_provenance_unanchored'], unanchored)
        self.assertFalse(result['database_connection_performed'])
        self.assertFalse(result['publication_authorized'])
        self.assertEqual(result['release_gate'], 'BLOCK')
        self.assertEqual(result['certification'], 'NOT_CERTIFIED')

    def test_all_857_rows_match_supplied_reference_metadata(self):
        result = source.audit(self.archive, self.recovered, self.manifest, self.payloads)
        self.assert_counts(result, 857, 0)
        self.assertEqual(result['matched_payloads'], 857)
        self.assertEqual(result['database_payloads_recomputed'], 857)

    def test_recovery_only_anchors_exact_207_rows(self):
        result = source.audit(self.archive, self.recovered, None, self.payloads)
        self.assert_counts(result, 207, 650)

    def test_no_optional_reference_keeps_all_857_origins_unanchored(self):
        result = source.audit(self.archive, database_payloads=self.payloads)
        self.assert_counts(result, 0, 857)
        self.assertEqual(len(result['missing']), 207)
        self.assert_counts(source.audit(self.archive), 0, 0)

    def test_actual_cli_rejects_wrong_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / 'payloads.json'
            altered.write_text(json.dumps(self.changed_origin(self.full_export, recovered=False)))
            run = subprocess.run([sys.executable, '-B', source.__file__, '--archive', str(self.archive),
                                  '--recovered-export', str(self.recovered), '--database-manifest', str(self.manifest),
                                  '--database-payloads', str(altered)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 1, run.stderr)
            report = json.loads(run.stderr)
            self.assertEqual(report['status'], 'REJECTED')
            self.assertEqual(report['release_gate'], 'BLOCK')
            self.assertIn('Full-payload source-package binding mismatch', report['error'])


if __name__ == '__main__':
    unittest.main()

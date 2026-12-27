"""Recovered inert source recipe: corpus bytes, not snapshot authentication."""
import copy
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import test_btps_bindings as baseline

SOURCE_ARCHIVE = Path('/Users/stephen/Downloads/btps-kae-nic-v1.2.0.zip')


class FingerprintRecipeTests(unittest.TestCase):
    def test_source_enabled_cli_recomputes_all_550_and_preserves_boundaries(self):
        command = baseline.command() + ['--fingerprint-source-archive', str(SOURCE_ARCHIVE)]
        run = subprocess.run(command, capture_output=True, text=True, timeout=40)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = baseline.json.loads(run.stdout)
        self.assertEqual(result['text_hash_recomputation'], 'LOCAL_PINNED_CORPUS_MATCH')
        self.assertEqual(result['text_hashes_recomputed'], 550)
        self.assertEqual(result['range_text_serialization'], 'PINNED_V1_2_COORDINATE_TEXT_JSON_UTF8_SHA256')
        self.assertEqual(result['fingerprint_source']['archive_sha256'],
                         '048a9fc65c2a48a062be95172cd86a96b186fab999d22c4c7c0ae8bf62f06dcc')
        self.assertEqual(result['bindings_matched'], 3580)
        self.assertEqual(result['asset_versions_bound'], 857)
        self.assertEqual(result['snapshot_authentication'], 'NOT_ESTABLISHED')
        self.assertEqual(result['theological_support'], 'NOT_ESTABLISHED')
        self.assertEqual(result['independent_verification'], 'NOT_RUN')
        self.assertFalse(result['source_programs_executed'])
        self.assertFalse(result['database_connection_performed'])
        self.assertFalse(result['publication_authority'])
        self.assertEqual(result['release_gate'], 'BLOCK')
        self.assertEqual(result['certification'], 'NOT_CERTIFIED')

    def test_exact_rule_matches_550_independently_of_snapshot_row_order(self):
        module = baseline.module()
        data = baseline.inputs()
        for envelope in data:
            envelope['rows'].reverse()
        result = module.validate_snapshot(baseline.context(module), *data,
                                          fingerprint_source_archive=SOURCE_ARCHIVE)
        self.assertEqual(result['text_hashes_recomputed'], 550)
        self.assertEqual(result['fingerprints_matched'], 550)

    def test_real_text_changes_in_either_translation_are_rejected(self):
        module = baseline.module()
        for translation in ['ESV', 'CUV']:
            context = copy.deepcopy(baseline.context(module))
            context['corpora'][translation]['verses'][(46, 10, 13)] += ' '
            with self.assertRaisesRegex(ValueError, 'Recomputed text hash mismatch'):
                module.validate_snapshot(context, *baseline.inputs(),
                                         fingerprint_source_archive=SOURCE_ARCHIVE)

    def test_order_of_actual_verses_is_bound(self):
        module = baseline.module()
        context = copy.deepcopy(baseline.context(module))
        context['index']['1 Corinthians 12:4-7'].reverse()
        fingerprints = {(row['reference'], row['translation']): row
                        for row in baseline.inputs()[1]['rows']}
        with self.assertRaisesRegex(ValueError, 'Recomputed text hash mismatch'):
            module.recompute_text_hashes(context, fingerprints, SOURCE_ARCHIVE)

    def test_cuv_uses_canonical_english_coordinate_names(self):
        module = baseline.module()
        context = copy.deepcopy(baseline.context(module))
        context['corpora']['CUV']['book_names'] = {'非规范坐标名称': 46}
        fingerprints = {(row['reference'], row['translation']): row
                        for row in baseline.inputs()[1]['rows']}
        result = module.recompute_text_hashes(context, fingerprints, SOURCE_ARCHIVE)
        self.assertEqual(result['text_hashes_recomputed'], 550)

    def test_modified_archive_is_rejected_without_importing_its_code(self):
        module = baseline.module()
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'changed.zip'
            original = SOURCE_ARCHIVE.read_bytes()
            archive.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, 'Pinned fingerprint source archive mismatch'):
                module.validate_snapshot(baseline.context(module), *baseline.inputs(),
                                         fingerprint_source_archive=archive)

    def test_source_symlink_is_rejected(self):
        module = baseline.module()
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'linked.zip'
            archive.symlink_to(SOURCE_ARCHIVE)
            with self.assertRaises(OSError):
                module.validate_snapshot(baseline.context(module), *baseline.inputs(),
                                         fingerprint_source_archive=archive)

    def test_source_fifo_is_rejected_without_waiting_for_writer(self):
        module = baseline.module()
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'fifo.zip'
            os.mkfifo(archive)
            with self.assertRaisesRegex(ValueError, 'Unsafe input size/type'):
                module.validate_snapshot(baseline.context(module), *baseline.inputs(),
                                         fingerprint_source_archive=archive)

    def test_missing_explicit_source_does_not_fall_back_to_metadata_success(self):
        with tempfile.TemporaryDirectory() as directory:
            command = baseline.command() + ['--fingerprint-source-archive', str(Path(directory) / 'missing.zip')]
            run = subprocess.run(command, capture_output=True, text=True, timeout=40)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(run.stdout, '')
        result = baseline.json.loads(run.stderr)
        self.assertEqual(result['status'], 'REJECTED')
        self.assertEqual(result['release_gate'], 'BLOCK')


if __name__ == '__main__':
    unittest.main()

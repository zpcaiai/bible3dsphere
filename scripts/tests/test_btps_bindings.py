"""SOURCE03 supplied snapshot metadata join: no database execution or authority."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110')
ARCHIVE = Path('/Users/stephen/Downloads/BTPS-Complete-Codex-Skills-v1.1.0.zip')
EXPORT = EVIDENCE/'db-all-payloads-857.json'
NAMES = ['db-scripture-bindings-3580.json', 'db-scripture-fingerprints-550.json', 'db-scripture-corpora-2.json']
CONTEXT = None


def module():
    sys.path.insert(0, str(ROOT/'scripts'))
    spec = importlib.util.spec_from_file_location('audit_btps_bindings', ROOT/'scripts/audit_btps_bindings.py')
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def inputs():
    return [json.loads((EVIDENCE/name).read_bytes()) for name in NAMES]


def context(m):
    global CONTEXT
    if CONTEXT is None:
        CONTEXT = m.build_context(ARCHIVE, EXPORT, ROOT/'bible')
    return CONTEXT


def command():
    return [sys.executable, str(ROOT/'scripts/audit_btps_bindings.py'), '--archive', str(ARCHIVE),
            '--payload-export', str(EXPORT), '--corpus-root', str(ROOT/'bible'),
            '--bindings-export', str(EVIDENCE/NAMES[0]), '--fingerprints-export', str(EVIDENCE/NAMES[1]),
            '--corpora-export', str(EVIDENCE/NAMES[2])]


class BindingAuditTests(unittest.TestCase):
    def reject(self, edit):
        m = module()
        data = inputs()
        edit(data)
        with self.assertRaises(ValueError):
            m.validate_snapshot(context(m), *data)

    def test_full_cli_and_scope_boundaries(self):
        run = subprocess.run(command(), capture_output=True, text=True, timeout=40)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['status'], 'LOCAL_SUPPLIED_SNAPSHOT_METADATA_JOIN_PASS')
        self.assertEqual(result['bindings_matched'], 3580)
        self.assertEqual(result['fingerprints_matched'], 550)
        self.assertEqual(result['corpora_matched'], 2)
        self.assertEqual(result['asset_versions_bound'], 857)
        self.assertEqual(result['binding_set_sha256'], '6424635fb16884372a6e5afbdcfb88a40c07b0377d9c9e916b25ef4975cfdfc2')
        self.assertEqual(result['fingerprint_set_sha256']['CUV'], 'a60175e9d6d75132fe07872bfc9cc4ccc64d5b2705072c54d9ce84b4b28d79d1')
        self.assertEqual(result['fingerprint_set_sha256']['ESV'], '58b487106b4968cef5428ab72482707b430e4a06a01ef15515f3623ace57a9b0')
        self.assertEqual(result['text_hash_recomputation'], 'NOT_RUN')
        self.assertEqual(result['snapshot_authentication'], 'NOT_ESTABLISHED')
        self.assertEqual(result['theological_support'], 'NOT_ESTABLISHED')
        self.assertFalse(result['database_connection_performed'])
        self.assertFalse(result['publication_authority'])
        self.assertEqual(result['release_gate'], 'BLOCK')
        self.assertEqual(result['certification'], 'NOT_CERTIFIED')

    def test_exact_snapshot_is_order_independent(self):
        m = module()
        data = inputs()
        for envelope in data:
            envelope['rows'].reverse()
        result = m.validate_snapshot(context(m), *data)
        self.assertEqual(result['bindings_matched'], 3580)

    def test_duplicate_binding_rejected(self):
        self.reject(lambda d:d[0]['rows'].__setitem__(-1,copy.deepcopy(d[0]['rows'][0])))

    def test_missing_binding_rejected(self):
        self.reject(lambda d:d[0]['rows'].pop())

    def test_extra_binding_rejected(self):
        self.reject(lambda d:d[0]['rows'].append(copy.deepcopy(d[0]['rows'][0])))

    def test_binding_versions_require_exact_integer(self):
        for value in [True,1.0,'1',0]:
            self.reject(lambda d,v=value:d[0]['rows'][0].__setitem__('version',v))

    def test_asset_hash_tamper_rejected(self):
        self.reject(lambda d:d[0]['rows'][0].__setitem__('asset_sha256','0'*64))

    def test_binding_kind_via_topic_and_unknown_identity(self):
        for key,value in [('binding_kind','direct'),('via_topic',None),('via_topic','UNEXPECTED'),('asset_id','UNKNOWN')]:
            self.reject(lambda d,k=key,v=value:d[0]['rows'][0].__setitem__(k,v))

    def test_binding_fingerprint_join_tamper(self):
        for key in ['text_sha256','git_blob_sha1']:
            self.reject(lambda d,k=key:d[0]['rows'][0].__setitem__(k,'0'*(40 if k=='git_blob_sha1' else 64)))

    def test_duplicate_fingerprint_rejected(self):
        self.reject(lambda d:d[1]['rows'].__setitem__(-1,copy.deepcopy(d[1]['rows'][0])))

    def test_missing_fingerprint_rejected(self):
        self.reject(lambda d:d[1]['rows'].pop())

    def test_fingerprint_endpoints_and_count_rejected(self):
        for key,value in [('first_coordinate','1 Corinthians 10:13'),('last_coordinate','1 Corinthians:10:14'),('verse_count',True),('verse_count',2)]:
            self.reject(lambda d,k=key,v=value:d[1]['rows'][0].__setitem__(k,v))

    def test_synchronized_text_hash_tamper_fails_historical_digest(self):
        def edit(data):
            ref = data[1]['rows'][0]
            ref['text_sha256'] = '0'*64
            for row in data[0]['rows']:
                if (row['reference'],row['translation']) == (ref['reference'],ref['translation']):
                    row['text_sha256'] = ref['text_sha256']
        self.reject(edit)

    def test_corpus_metadata_and_duplicate_translation(self):
        for key,value in [('source_commit','0'*40),('source_path','elsewhere.csv'),('git_blob_sha1','0'*40),('corpus_sha256','0'*64),('verse_rows',31102.0),('blank_coordinates',[])]:
            self.reject(lambda d,k=key,v=value:d[2]['rows'][0].__setitem__(k,v))
        self.reject(lambda d:d[2]['rows'].__setitem__(-1,copy.deepcopy(d[2]['rows'][0])))

    def test_corpus_byte_count_ascii_decimal_only(self):
        for value in [True,5139123.0,5139123,'５１３９１２３','5139123.0','+5139123','5139124']:
            self.reject(lambda d,v=value:d[2]['rows'][0].__setitem__('byte_count',v))

    def test_cross_scope_and_unknown_scope_rejected(self):
        self.reject(lambda d:d[0]['scope'].__setitem__('project_id','other'))
        def edit(data):
            for envelope in data:envelope['scope']['branch_id']='other'
        self.reject(edit)

    def test_observation_snapshot_and_read_only_constraints(self):
        for key,value in [('observed_at','2026-12-03T15:46:21.024Z'),('backend_pid',688),('transaction_read_only','off'),('transaction_isolation','read committed'),('database_name','other')]:
            self.reject(lambda d,k=key,v=value:d[1]['observation'].__setitem__(k,v))

    def test_row_pid_and_theology_claims_rejected(self):
        for value in [True,687.0,688]:
            self.reject(lambda d,v=value:d[0]['rows'][0].__setitem__('readback_pid',v))
        self.reject(lambda d:d[0]['rows'][0].__setitem__('theological_support','APPROVED'))

    def test_closed_schemas_envelope_scalar_types(self):
        for edit in [lambda d:d[0].__setitem__('unexpected',True),lambda d:d[1]['rows'][0].__setitem__('unexpected',True),lambda d:d[2].__setitem__('truncated',0),lambda d:d[0].__setitem__('totalRowCount',3580.0),lambda d:d[1]['observation'].__setitem__('backend_pid',True),lambda d:d[2]['scope'].__setitem__('extra','x')]:
            self.reject(edit)

    def test_cli_duplicate_json_key_rejected(self):
        m = module()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'duplicate.json'
            raw = json.dumps(inputs()[0])
            mutated = raw.replace('"truncated": false','"truncated": false, "truncated": false',1)
            self.assertNotEqual(mutated, raw)
            self.assertIn('"truncated": false, "truncated": false', mutated)
            path.write_text(mutated)
            cmd = command();cmd[cmd.index('--bindings-export')+1]=str(path)
            run = subprocess.run(cmd,capture_output=True,text=True,timeout=40)
            self.assertNotEqual(run.returncode,0)
            self.assertEqual(json.loads(run.stderr)['status'],'REJECTED')
            self.assertIn('Duplicate JSON key',run.stderr)


if __name__ == '__main__':
    unittest.main()

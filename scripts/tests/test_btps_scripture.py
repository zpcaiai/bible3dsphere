"""Bounded SOURCE02 IO, coordinate and linkage audit contracts."""
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = Path('/Users/stephen/Downloads/BTPS-Complete-Codex-Skills-v1.1.0.zip')
EXPORT = Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110/db-all-payloads-857.json')
HEADER = ['testament', 'verse id', 'book number', 'book', 'chapter', 'verse', 'text']
INDEX_HEADER = ['reference','occurrences','coordinate_status','first','last','verse_count','ESV','CUV','theological_support']


def module():
    sys.path.insert(0, str(ROOT / 'scripts'))
    spec = importlib.util.spec_from_file_location('audit_btps_scripture', ROOT / 'scripts/audit_btps_scripture.py')
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def csv_bytes(header, rows):
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue().encode()


class ScriptureAuditTests(unittest.TestCase):
    def test_full_cli_actual_pins_and_boundaries(self):
        command = [sys.executable, str(ROOT/'scripts/audit_btps_scripture.py'), '--archive', str(ARCHIVE), '--payload-export', str(EXPORT), '--corpus-root', str(ROOT/'bible')]
        run = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['status'], 'LOCAL_CORPUS_COORDINATE_LINK_AUDIT_PASS')
        self.assertEqual(result['payloads_checked'], 857)
        self.assertEqual(result['references_checked'], 275)
        self.assertEqual(result['direct_references'], 1590)
        self.assertEqual(result['derived_references'], 200)
        self.assertEqual(result['expected_translation_links'], 3580)
        self.assertEqual(result['source_occurrences'], 1492)
        self.assertEqual(result['persisted_bindings'], 'NOT_RUN')
        self.assertEqual(result['text_hash_recomputation'], 'NOT_RUN')
        self.assertEqual(result['theological_support'], 'NOT_ESTABLISHED')
        self.assertFalse(result['publication_authority'])
        self.assertEqual(result['certification'], 'NOT_CERTIFIED')
        for value in result['corpora'].values():
            self.assertEqual(value['coordinates'], 31102)
            self.assertEqual(value['books'], 66)
            self.assertEqual(value['chapters'], 1189)

    def test_corpus_original_bytes_and_git_blob(self):
        m = module()
        result = m.validate_corpus(ROOT/'bible/esv_bible.csv', 'ESV')
        self.assertEqual(result['metadata']['git_blob_sha1'], 'ec80d89093dbf893bcdd08a0286567067662a56b')
        self.assertEqual(result['verses'][(49,2,8)].strip()[:3], 'For')

    def test_tampered_corpus_rejected(self):
        m = module()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'esv.csv'
            path.write_bytes((ROOT/'bible/esv_bible.csv').read_bytes()+b'\n')
            with self.assertRaisesRegex(ValueError, 'pin'):
                m.validate_corpus(path, 'ESV')

    def test_symlink_corpus_rejected(self):
        m = module()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'link'
            path.symlink_to(ROOT/'bible/esv_bible.csv')
            with self.assertRaises(OSError):
                m.validate_corpus(path, 'ESV')

    def test_duplicate_coordinate_rejected(self):
        m = module()
        row = ['OT',1,1,'Genesis',1,1,'text']
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            m.parse_corpus(csv_bytes(HEADER,[row,row]))

    def test_bad_corpus_header_and_integer_rejected(self):
        m = module()
        for raw in [csv_bytes(HEADER[:-1],[]), csv_bytes(HEADER,[['OT',1,1,'Genesis','1.0',1,'text']])]:
            with self.assertRaises(ValueError):
                m.parse_corpus(raw)

    def test_expanded_range_authority(self):
        m = module()
        corpora = {name:m.validate_corpus(ROOT/f'bible/{name.lower()}_bible.csv',name) for name in ['ESV','CUV']}
        index = m.load_reference_index(ARCHIVE,corpora)
        self.assertEqual(len(index['Psalm 10']),18)
        self.assertEqual(len(index['Philemon 8-21']),14)
        self.assertEqual(len(index['1 Corinthians 8-10']),73)

    def test_range_errors_and_blanks_rejected(self):
        m = module()
        for first,last,count,verses in [('Genesis 1:1','Genesis 1:3',3,{(1,1,1):'a',(1,1,3):'c'}),('Genesis 1:1','Genesis 1:2',1,{(1,1,1):'a',(1,1,2):'b'}),('Genesis 1:1','Genesis 1:2',2,{(1,1,1):'a',(1,1,2):' '}),('Genesis 1:2','Genesis 1:1',2,{(1,1,1):'a',(1,1,2):'b'})]:
            corpora={name:{'verses':verses,'book_names':{'Genesis':1}} for name in ['ESV','CUV']}
            raw=csv_bytes(INDEX_HEADER,[['range',1,'COORDINATE_PASS',first,last,count,'PASS','PASS','NOT_REVIEWED']])
            with self.assertRaises(ValueError):
                m.parse_reference_index(raw,corpora)

    def test_duplicate_reference_rejected(self):
        m=module()
        corpora={name:{'verses':{(1,1,1):'a'},'book_names':{'Genesis':1}} for name in ['ESV','CUV']}
        row=['r',1,'PASS','Genesis 1:1','Genesis 1:1',1,'PASS','PASS','NOT_REVIEWED']
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            m.parse_reference_index(csv_bytes(INDEX_HEADER,[row,row]),corpora)

    def test_payload_tamper_rejected(self):
        m=module()
        data=json.loads(EXPORT.read_bytes())
        data['rows'][0]['payload']['title']='changed'
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'export.json'
            path.write_text(json.dumps(data,ensure_ascii=False))
            with self.assertRaisesRegex(ValueError,'hash'):
                m.load_payloads(ARCHIVE,path)

    def test_unknown_and_ambiguous_topic_rejected(self):
        m=module()
        course={('courses','C',1):{'modules':[{'topic_id':'T'}]}}
        with self.assertRaisesRegex(ValueError,'topic'):
            m.expected_links(course,{'r':[(1,1,1)]})
        course.update({('topics','T',1):{'evidence_refs':['r']},('topics','T',2):{'evidence_refs':['r']}})
        with self.assertRaisesRegex(ValueError,'topic'):
            m.expected_links(course,{'r':[(1,1,1)]})

    def test_duplicate_and_unknown_reference_rejected(self):
        m=module()
        for refs in [['r','r'],['unknown']]:
            with self.assertRaises(ValueError):
                m.expected_links({('cases','C',1):{'evidence_refs':refs}}, {'r':[(1,1,1)]})

    def test_link_identity_exactness(self):
        m=module()
        links=m.expected_links({('cases','C',1):{'evidence_refs':['r']}},{'r':[(1,1,1)]})
        self.assertEqual(len(links),2)
        m.validate_links(list(links),links)
        with self.assertRaises(ValueError):m.validate_links(list(links)+list(links),links)
        for position in [0,1,2,3,4,5,6]:
            rows=list(links)
            changed=list(rows[0]);changed[position]='unexpected';rows[0]=tuple(changed)
            with self.assertRaises(ValueError):m.validate_links(rows,links)


    def test_fifo_corpus_rejects_without_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'corpus-fifo'
            os.mkfifo(path)
            code = "import sys;sys.path.insert(0,sys.argv[1]);import audit_btps_scripture as m;m.validate_corpus(sys.argv[2],'ESV')"
            try:
                run = subprocess.run([sys.executable, '-c', code, str(ROOT/'scripts'), str(path)],
                                     capture_output=True, text=True, timeout=2)
            except subprocess.TimeoutExpired:
                self.fail('Corpus FIFO blocked before regular-file validation')
            self.assertNotEqual(run.returncode, 0)
            self.assertIn('Unsafe corpus size/type', run.stderr)

    def test_link_version_bool_and_float_are_rejected(self):
        m = module()
        links = m.expected_links({('cases','C',1):{'evidence_refs':['r']}}, {'r':[(1,1,1)]})
        for version in [True, 1.0]:
            rows = [tuple(version if i == 2 else value for i, value in enumerate(row)) for row in links]
            with self.assertRaises(ValueError):
                m.validate_links(rows, links)

    def test_cli_supplied_expected_link_identities(self):
        m = module()
        payloads = m.load_payloads(ARCHIVE, EXPORT)
        corpora = {name:m.validate_corpus(ROOT/f'bible/{name.lower()}_bible.csv',name) for name in ['ESV','CUV']}
        links = list(m.expected_links(payloads, m.load_reference_index(ARCHIVE, corpora)))
        command = [sys.executable, str(ROOT/'scripts/audit_btps_scripture.py'), '--archive', str(ARCHIVE),
                   '--payload-export', str(EXPORT), '--corpus-root', str(ROOT/'bible')]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'expected.json'
            path.write_text(json.dumps(links), encoding='utf-8')
            run = subprocess.run(command+['--expected-link-identities',str(path)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
            result = json.loads(run.stdout)
            self.assertEqual(result['supplied_expected_link_identities'], 'MATCHED')
            self.assertEqual(result['persisted_bindings'], 'NOT_RUN')
            self.assertEqual(result['text_hash_recomputation'], 'NOT_RUN')
            changed = [list(row) for row in links]
            changed[0][6] = 'UNEXPECTED_TOPIC'
            path.write_text(json.dumps(changed), encoding='utf-8')
            run = subprocess.run(command+['--expected-link-identities',str(path)], capture_output=True, text=True, timeout=30)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(json.loads(run.stderr)['status'], 'REJECTED')


if __name__=='__main__':
    unittest.main()

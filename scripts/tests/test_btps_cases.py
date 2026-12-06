"""SOURCE04 teaching metadata checks; these are not the 300 teaching cases."""
import copy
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

ROOT=Path(__file__).resolve().parents[2]
BASE=Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110')
ARCHIVE=Path('/Users/stephen/Downloads/BTPS-Complete-Codex-Skills-v1.1.0.zip')
RECOVERED=BASE/'db-original-207.json'
CONTEXT=None


def module():
    sys.path.insert(0,str(ROOT/'scripts'))
    spec=importlib.util.spec_from_file_location('audit_btps_cases',ROOT/'scripts/audit_btps_cases.py')
    loaded=importlib.util.module_from_spec(spec);spec.loader.exec_module(loaded)
    return loaded


def context(m):
    global CONTEXT
    if CONTEXT is None:CONTEXT=m.load_case_sources(ARCHIVE,RECOVERED)
    return copy.deepcopy(CONTEXT)


def csv_bytes(header,rows):
    stream=io.StringIO(newline='');writer=csv.writer(stream);writer.writerow(header);writer.writerows(rows)
    return stream.getvalue().encode()


class CaseContractTests(unittest.TestCase):
    def test_case_contracts_metadata_match(self):
        if os.environ.get('BTPS_CASE_BASELINE')=='1':
            sys.path.insert(0,str(ROOT/'scripts'))
            import audit_btps_sources as m
        else:m=module()
        result=m.audit(ARCHIVE,RECOVERED)
        self.assertEqual(result.get('case_contracts',{}).get('status'),'METADATA_MATCHED')
        self.assertEqual(result['case_contracts']['teaching_cases'],300)
        self.assertEqual(result['case_contracts']['pending_case_review_slots'],1500)
        self.assertEqual(result['matched_payloads'],857)

    def test_actual_cli_keeps_authority_limits(self):
        run=subprocess.run([sys.executable,str(ROOT/'scripts/audit_btps_cases.py'),'--archive',str(ARCHIVE),
                            '--recovered-export',str(RECOVERED)],capture_output=True,text=True,timeout=30)
        self.assertEqual(run.returncode,0,run.stderr)
        result=json.loads(run.stdout);details=result['case_contracts']
        self.assertEqual(details['status'],'METADATA_MATCHED')
        self.assertEqual(details['topics'],100)
        self.assertEqual(details['index_rows'],300)
        self.assertEqual(details['full_source_review_slots']['declared_denominator'],4135)
        self.assertEqual(details['full_source_review_slots']['status'],'NOT_AUDITED')
        self.assertEqual(details['executable_acceptance_tests'],0)
        self.assertEqual(details['human_review'],'NOT_RUN')
        self.assertEqual(details['native_execution'],'NOT_RUN')
        self.assertEqual(details['learning_readiness'],'NOT_ESTABLISHED')
        self.assertFalse(details['publication_allowed'])
        self.assertFalse(result['publication_authorized'])
        self.assertEqual(result['release_gate'],'BLOCK')
        self.assertEqual(result['certification'],'NOT_CERTIFIED')
        self.assertNotIn('scenario',details)

    def reject(self,edit):
        m=module();data=context(m);edit(data)
        with self.assertRaises(ValueError):m.validate_contracts(data['cases'],data['topics'],data['index'],data['work_orders'])

    def test_exact_projection_and_latest_versions(self):
        m=module();data=context(m)
        result=m.validate_contracts(data['cases'],data['topics'],data['index'],data['work_orders'])
        self.assertEqual(result['teaching_cases'],300)
        self.assertEqual(data['cases']['CASE-001']['version'],2)
        self.assertEqual(data['cases']['CASE-030']['version'],2)
        self.assertEqual(data['cases']['CASE-031']['version'],1)

    def test_duplicate_and_unknown_index_identity(self):
        self.reject(lambda d:d['index'].__setitem__(-1,copy.deepcopy(d['index'][0])))
        self.reject(lambda d:d['index'][0].__setitem__('case_id','CASE-999'))

    def test_missing_and_extra_index_rows(self):
        self.reject(lambda d:d['index'].pop())
        self.reject(lambda d:d['index'].append(copy.deepcopy(d['index'][0])))

    def test_noncanonical_and_stale_versions(self):
        for value in ['1','02','2.0','+2','２']:
            self.reject(lambda d,v=value:d['index'][0].__setitem__('version',v))

    def test_every_index_projection_field(self):
        for field in ['domain','topic_id','topic_name','variant','title','scenario','risk_review','review_status','publication_allowed']:
            self.reject(lambda d,f=field:d['index'][0].__setitem__(f,'TAMPERED'))

    def test_index_schema_and_scalar_types(self):
        self.reject(lambda d:d['index'][0].__setitem__('unexpected','value'))
        self.reject(lambda d:d['index'][0].__setitem__('version',2))
        self.reject(lambda d:d['index'][0].__setitem__('publication_allowed',False))

    def test_topic_reverse_link_mismatch(self):
        def edit(data):
            topic=data['cases']['CASE-001']['topic_id']
            data['topics'][topic]['case_ids'][0]='CASE-300'
        self.reject(edit)

    def test_topic_duplicate_and_missing_identity(self):
        def duplicate(data):
            topic=data['cases']['CASE-001']['topic_id'];ids=data['topics'][topic]['case_ids'];ids[1]=ids[0]
        self.reject(duplicate)
        self.reject(lambda d:d['topics'].pop(d['cases']['CASE-001']['topic_id']))

    def test_case_payload_flags_and_facts_are_not_permission(self):
        for value in [True,0,'False']:
            self.reject(lambda d,v=value:d['cases']['CASE-001'].__setitem__('publication_allowed',v))
        self.reject(lambda d:d['cases']['CASE-001'].__setitem__('facts',[]))
        self.reject(lambda d:d['cases']['CASE-001'].__setitem__('scenario_variant','unknown'))

    def test_duplicate_work_order_and_role(self):
        self.reject(lambda d:d['work_orders'].__setitem__(-1,copy.deepcopy(d['work_orders'][0])))
        self.reject(lambda d:d['work_orders'][0].__setitem__('required_role','release_reviewer'))

    def test_missing_and_extra_work_orders(self):
        self.reject(lambda d:d['work_orders'].pop())
        self.reject(lambda d:d['work_orders'].append(copy.deepcopy(d['work_orders'][0])))

    def test_work_order_hash_version_title_risk(self):
        for field in ['content_sha256','version','title','risk_review','case_id']:
            self.reject(lambda d,f=field:d['work_orders'][0].__setitem__(f,'TAMPERED'))

    def test_forged_reviewer_or_receipt_assignment(self):
        for field in ['reviewer_id','evidence_receipt_id']:
            for value in ['forged',' ']:self.reject(lambda d,f=field,v=value:d['work_orders'][0].__setitem__(f,v))

    def test_nonpending_or_wrong_work_order_shape(self):
        for value in ['APPROVED','PENDING','pending_unassigned','']:
            self.reject(lambda d,v=value:d['work_orders'][0].__setitem__('decision',v))
        self.reject(lambda d:d['work_orders'][0].__setitem__('unexpected','value'))

    def test_csv_duplicate_headers_and_extra_cells(self):
        m=module();header=m.INDEX_HEADER
        for raw in [csv_bytes(header+[header[0]],[]),csv_bytes(header,[['x']*(len(header)+1)]),csv_bytes(header,[['x']*(len(header)-1)])]:
            with self.assertRaises(ValueError):m.parse_csv(raw,header,300)

    def test_csv_malformed_encoding_quoting_and_denominator(self):
        m=module()
        for raw in [b'\xff',(','.join(m.INDEX_HEADER)+'\n"unfinished').encode(),csv_bytes(m.INDEX_HEADER,[])]:
            with self.assertRaises(ValueError):m.parse_csv(raw,m.INDEX_HEADER,300)

    def test_recovered_payload_tampering_rejected(self):
        m=module();data=json.loads(RECOVERED.read_bytes());data['rows'][0]['payload']['name']='tampered'
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'recovered.json';path.write_text(json.dumps(data,ensure_ascii=False))
            with self.assertRaises(ValueError):m.audit(ARCHIVE,path)

    def test_pinned_archive_tampering_rejected(self):
        m=module()
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'source.zip';path.write_bytes(ARCHIVE.read_bytes()+b'x')
            with self.assertRaises(ValueError):m.audit(path,RECOVERED)


if __name__=='__main__':unittest.main()

"""SOURCE05 metadata oracles; work orders never count as human acceptance."""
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
KEYS=('manifest','topics','case_orders','asset_orders','holdout_orders')


def module():
    sys.path.insert(0,str(ROOT/'scripts'))
    spec=importlib.util.spec_from_file_location('audit_btps_review_orders',ROOT/'scripts/audit_btps_review_orders.py')
    loaded=importlib.util.module_from_spec(spec);spec.loader.exec_module(loaded)
    return loaded


def context(m):
    global CONTEXT
    if CONTEXT is None:
        source=m.load_work_order_sources(ARCHIVE,RECOVERED)
        CONTEXT={key:source[key] for key in KEYS}
    return copy.deepcopy(CONTEXT)


def csv_bytes(header,rows):
    stream=io.StringIO(newline='');writer=csv.writer(stream);writer.writerow(header);writer.writerows(rows)
    return stream.getvalue().encode()


class ReviewWorkOrderTests(unittest.TestCase):
    def reject(self,edit):
        m=module();data=context(m);edit(data)
        with self.assertRaises(ValueError):m.validate_work_orders(**data)

    def test_review_work_order_contracts_metadata_match(self):
        if os.environ.get('BTPS_REVIEW_ORDERS_BASELINE')=='1':
            sys.path.insert(0,str(ROOT/'scripts'))
            import audit_btps_cases as m
        else:m=module()
        result=m.audit(ARCHIVE,RECOVERED)
        self.assertEqual(result.get('review_work_order_contracts',{}).get('status'),'TEMPLATE_METADATA_MATCHED')
        details=result['review_work_order_contracts']
        self.assertEqual(details['source_versions'],857)
        self.assertEqual(details['latest_assets'],827)
        self.assertEqual(details['pending_review_slots'],4135)
        self.assertEqual(details['case_subset_slots'],1500)
        self.assertEqual(details['holdout_templates'],200)

    def test_real_cli_preserves_authority_boundaries(self):
        run=subprocess.run([sys.executable,str(ROOT/'scripts/audit_btps_review_orders.py'),'--archive',str(ARCHIVE),
                            '--recovered-export',str(RECOVERED)],capture_output=True,text=True,timeout=30)
        self.assertEqual(run.returncode,0,run.stderr)
        result=json.loads(run.stdout);details=result['review_work_order_contracts']
        self.assertEqual(details['status'],'TEMPLATE_METADATA_MATCHED')
        self.assertEqual(result['case_contracts']['status'],'METADATA_MATCHED')
        self.assertEqual(details['human_review'],'NOT_RUN')
        self.assertEqual(details['independent_holdout'],'NOT_RUN')
        self.assertEqual(details['native_execution'],'NOT_RUN')
        self.assertEqual(details['learning_readiness'],'NOT_ESTABLISHED')
        self.assertEqual(details['executable_acceptance_tests'],0)
        self.assertFalse(details['publication_allowed'])
        self.assertFalse(result['publication_authorized'])
        self.assertEqual(result['release_gate'],'BLOCK')
        self.assertEqual(result['certification'],'NOT_CERTIFIED')

    def test_real_identity_sets_order_independent(self):
        m=module();data=context(m)
        for key in ['case_orders','asset_orders','holdout_orders']:data[key].reverse()
        details=m.validate_work_orders(**data)
        self.assertEqual(details['latest_assets_by_kind']['cases'],300)
        self.assertEqual(details['latest_assets_by_kind']['topics'],100)
        self.assertEqual(sum(details['review_slots_by_role'].values()),4135)
        self.assertEqual(set(details['holdouts_by_focus']),{'NOVEL_TRANSFER','ADVERSARIAL_BOUNDARY'})
        self.assertEqual(set(details['holdouts_by_focus'].values()),{100})

    def test_valid_old_version_and_its_real_hash_are_rejected(self):
        def edit(data):
            row=data['asset_orders'][0]
            self.assertEqual((row['asset_kind'],row['asset_id']),('cases','CASE-001'))
            row['version']='1';row['content_sha256']=data['manifest'][('cases','CASE-001',1)]
        self.reject(edit)

    def test_noncanonical_versions_rejected(self):
        for value in ['02','2.0','+2','２',' 2']:
            self.reject(lambda d,v=value:d['asset_orders'][0].__setitem__('version',v))

    def test_asset_digest_tampering_rejected(self):
        self.reject(lambda d:d['asset_orders'][0].__setitem__('content_sha256','0'*64))

    def test_unknown_asset_kind_or_id_rejected(self):
        for key,value in [('asset_kind','unknown'),('asset_id','CASE-999')]:
            self.reject(lambda d,k=key,v=value:d['asset_orders'][0].__setitem__(k,v))

    def test_duplicate_asset_slot_rejected(self):
        self.reject(lambda d:d['asset_orders'].__setitem__(-1,copy.deepcopy(d['asset_orders'][0])))

    def test_missing_asset_slot_rejected(self):
        self.reject(lambda d:d['asset_orders'].pop())

    def test_extra_asset_slot_rejected(self):
        self.reject(lambda d:d['asset_orders'].append(copy.deepcopy(d['asset_orders'][0])))

    def test_missing_role_cannot_be_replaced_with_duplicate_role(self):
        self.reject(lambda d:d['asset_orders'][1].__setitem__('required_role',d['asset_orders'][0]['required_role']))

    def test_unknown_or_additive_role_rejected(self):
        for role in ['release_reviewer','accessibility_reviewer','unknown']:
            self.reject(lambda d,v=role:d['asset_orders'][0].__setitem__('required_role',v))

    def test_assigned_reviewer_rejected(self):
        for value in ['reviewer-1',' ']:
            self.reject(lambda d,v=value:d['asset_orders'][0].__setitem__('reviewer_id',v))

    def test_evidence_receipt_forgery_rejected(self):
        for value in ['receipt-1',' ']:
            self.reject(lambda d,v=value:d['asset_orders'][0].__setitem__('evidence_receipt_id',v))

    def test_approved_or_nonpending_decision_rejected(self):
        for value in ['APPROVED','approve','NOT_RUN','pending_unassigned']:
            self.reject(lambda d,v=value:d['asset_orders'][0].__setitem__('decision',v))

    def test_wrong_source_marker_rejected(self):
        for value in ['MANIFEST_DERIVED_APPROVAL','MANIFEST_DERIVED_TASK_NOT_APPROVAL ','']:
            self.reject(lambda d,v=value:d['asset_orders'][0].__setitem__('source',v))

    def test_asset_order_exact_schema_and_scalar_types(self):
        self.reject(lambda d:d['asset_orders'][0].__setitem__('unexpected','x'))
        self.reject(lambda d:d['asset_orders'][0].__setitem__('version',2))
        self.reject(lambda d:d['asset_orders'][0].__setitem__('reviewer_id',None))

    def test_case_subset_identity_hash_mismatch_rejected(self):
        self.reject(lambda d:d['case_orders'][0].__setitem__('content_sha256','0'*64))
        self.reject(lambda d:d['case_orders'][0].__setitem__('version','1'))

    def test_case_subset_incomplete_or_assigned_rejected(self):
        self.reject(lambda d:d['case_orders'].pop())
        self.reject(lambda d:d['case_orders'][0].__setitem__('decision','APPROVED'))

    def test_duplicate_holdout_identity_rejected(self):
        self.reject(lambda d:d['holdout_orders'].__setitem__(-1,copy.deepcopy(d['holdout_orders'][0])))

    def test_missing_and_extra_holdout_rows_rejected(self):
        self.reject(lambda d:d['holdout_orders'].pop())
        self.reject(lambda d:d['holdout_orders'].append(copy.deepcopy(d['holdout_orders'][0])))

    def test_unknown_holdout_topic_rejected(self):
        self.reject(lambda d:d['holdout_orders'][0].__setitem__('topic_id','UNKNOWN'))

    def test_holdout_id_topic_bijection_forgery_rejected(self):
        self.reject(lambda d:d['holdout_orders'][0].__setitem__('holdout_id','HOLD-PL02-1'))
        self.reject(lambda d:d['holdout_orders'][0].__setitem__('holdout_id','HOLD-PL01-01'))

    def test_holdout_focus_pairing_rejected(self):
        self.reject(lambda d:d['holdout_orders'][0].__setitem__('focus','ADVERSARIAL_BOUNDARY'))
        self.reject(lambda d:d['holdout_orders'][0].__setitem__('focus','NOVEL_TRANSFER '))

    def test_blind_author_or_reviewer_assignment_rejected(self):
        for field in ['independent_author','reviewer']:
            self.reject(lambda d,f=field:d['holdout_orders'][0].__setitem__(f,'assigned'))

    def test_authored_scenario_or_sealed_oracle_rejected(self):
        for field,value in [('scenario','invented scenario'),('sealed_oracle_sha256','0'*64)]:
            self.reject(lambda d,f=field,v=value:d['holdout_orders'][0].__setitem__(f,v))

    def test_holdout_execution_or_authorship_claim_rejected(self):
        for field,value in [('status','AUTHORED'),('result','PASS'),('result','not_run')]:
            self.reject(lambda d,f=field,v=value:d['holdout_orders'][0].__setitem__(f,v))

    def test_holdout_exact_schema_and_scalar_types(self):
        self.reject(lambda d:d['holdout_orders'][0].__setitem__('unexpected','x'))
        self.reject(lambda d:d['holdout_orders'][0].__setitem__('result',False))

    def test_actual_csv_shapes_reject_duplicate_headers_and_extra_cells(self):
        m=module()
        for header,count in [(m.ASSET_HEADER,4135),(m.HOLDOUT_HEADER,200)]:
            for raw in [csv_bytes(header+[header[0]],[]),csv_bytes(header,[['x']*(len(header)+1)]),csv_bytes(header,[['x']*(len(header)-1)])]:
                with self.assertRaises(ValueError):m.parse_csv(raw,header,count)

    def test_actual_input_byte_tampering_rejected(self):
        m=module()
        with tempfile.TemporaryDirectory() as directory:
            archive=Path(directory)/'source.zip';archive.write_bytes(ARCHIVE.read_bytes()+b'x')
            with self.assertRaises(ValueError):m.audit(archive,RECOVERED)
            recovered=Path(directory)/'recovery.json';data=json.loads(RECOVERED.read_bytes())
            data['rows'][0]['payload']['name']='changed';recovered.write_text(json.dumps(data,ensure_ascii=False))
            with self.assertRaises(ValueError):m.audit(ARCHIVE,recovered)


if __name__=='__main__':unittest.main()

"""Local projection controls, distinct from learner or product acceptance."""
import copy
import importlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
BASE = Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110')
ARCHIVE = Path('/Users/stephen/Downloads/BTPS-Complete-Codex-Skills-v1.1.0.zip')
RECOVERED = BASE / 'db-original-207.json'
sys.path.insert(0, str(ROOT / 'scripts'))


class EntrypointTests(unittest.TestCase):
    def test_cli_projects_original_300_cases(self):
        run = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/audit_btps_scenario_projection.py'),
                              '--archive', str(ARCHIVE), '--recovered-export', str(RECOVERED)],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)['runtime_projection']['projected_cases'], 300)


class ProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.subject = importlib.import_module('audit_btps_scenario_projection')
        cls.sources = cls.subject.cases_audit.load_case_sources(ARCHIVE, RECOVERED)

    def test_all_latest_cases_and_authority_boundaries(self):
        result = self.subject.audit(ARCHIVE, RECOVERED)
        projection = result['runtime_projection']
        self.assertEqual(projection['projected_cases'], 300)
        self.assertEqual(projection['drafts_rejected_for_learners'], 300)
        self.assertEqual(projection['latest_versions'], {'1': 270, '2': 30})
        self.assertEqual(len(projection['mappings']), 300)
        self.assertEqual({r['case_id'] for r in projection['mappings']},
                         {f'CASE-{i:03d}' for i in range(1, 301)})
        self.assertEqual(projection['sessions_executed'], 0)
        self.assertEqual(projection['native_execution'], 'NOT_RUN')
        self.assertFalse(projection['publication_allowed'])
        self.assertEqual(result['release_gate'], 'BLOCK')
        self.assertEqual(result['certification'], 'NOT_CERTIFIED')

    def test_canonical_projection_keeps_all_fields_and_options(self):
        case = copy.deepcopy(self.sources['cases']['CASE-001'])
        case['facts'].append('additional retained fact')
        case['unknowns'].append('additional retained unknown')
        actual = self.subject.project_case(case)
        self.subject.validate_projection(case, actual)
        self.assertEqual(actual['caseContract']['facts'], case['facts'])
        self.assertEqual(actual['caseContract']['options'], case['options'])

    def test_each_projection_identity_is_checked(self):
        case = self.sources['cases']['CASE-001']
        actual = self.subject.project_case(case)
        for field in ['id', 'contentId', 'contentVersion', 'contentSha256', 'trigger', 'formationTension']:
            with self.subTest(field=field):
                altered = copy.deepcopy(actual)
                altered[field] = 'altered'
                with self.assertRaises(ValueError):
                    self.subject.validate_projection(case, altered)

    def test_nested_and_option_loss_or_invention_rejected(self):
        case = self.sources['cases']['CASE-001']
        actual = self.subject.project_case(case)
        for field in actual['caseContract']:
            with self.subTest(field=field):
                altered = copy.deepcopy(actual)
                altered['caseContract'].pop(field)
                with self.assertRaises(ValueError):
                    self.subject.validate_projection(case, altered)
        for values in [[], ['invented outcome']]:
            altered = copy.deepcopy(actual)
            altered['safeOutcomes'] = values
            with self.assertRaises(ValueError):
                self.subject.validate_projection(case, altered)

    def test_malformed_runtime_input_is_not_skipped(self):
        for field, value in [('options', []), ('facts', []), ('scenario_variant', 'D'),
                             ('learning_levels', ['UNKNOWN'])]:
            with self.subTest(field=field):
                case = copy.deepcopy(self.sources['cases']['CASE-001'])
                case[field] = value
                with self.assertRaises(self.subject.HTTPException) as caught:
                    self.subject.project_case(case)
                self.assertEqual(caught.exception.status_code, 409)

    def test_original_draft_default_projection_is_rejected(self):
        case = self.sources['cases']['CASE-001']
        with self.assertRaises(self.subject.HTTPException) as caught:
            self.subject.project_case(case, allow_draft_source=False)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertFalse(case['publication_allowed'])

    def test_mapping_extra_fields_rejected(self):
        case = self.sources['cases']['CASE-031']
        actual = self.subject.project_case(case)
        actual['unexpected'] = True
        with self.assertRaises(ValueError):
            self.subject.validate_projection(case, actual)

    def test_real_cli_and_missing_input(self):
        args = [sys.executable, '-B', str(ROOT / 'scripts/audit_btps_scenario_projection.py'),
                '--archive', str(ARCHIVE), '--recovered-export', str(RECOVERED)]
        run = subprocess.run(args, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['runtime_projection']['projected_cases'], 300)
        self.assertEqual(result['runtime_projection']['source_product_acceptance'], 'NOT_RUN')
        run = subprocess.run(args[:-1] + [str(BASE / 'absent-source06-export.json')],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(json.loads(run.stderr)['status'], 'REJECTED')


if __name__ == '__main__':
    unittest.main()

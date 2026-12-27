"""Superseded source versions are draft inspection, never learner acceptance."""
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
    def test_explicit_legacy_cli_reports30_separate_from_latest300(self):
        run = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/audit_btps_scenario_projection.py'),
                              '--archive', str(ARCHIVE), '--recovered-export', str(RECOVERED),
                              '--include-legacy'], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['runtime_projection']['projected_cases'], 300)
        history = result['runtime_projection']['historical_projection']
        self.assertEqual(history['superseded_versions'], 30)
        self.assertEqual(history['total_source_versions_mapped'], 330)
        self.assertEqual(history['draft_versions_rejected_for_learners'], 30)
        self.assertFalse(result['publication_authorized'])
        self.assertEqual(result['certification'], 'NOT_CERTIFIED')


class LegacyProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.subject = importlib.import_module('audit_btps_scenario_projection')
        cls.source = cls.subject.cases_audit.load_case_sources(ARCHIVE, RECOVERED)

    def test_all_original_versions_retained_in_checked_intake(self):
        self.assertEqual(len(self.source['case_versions']), 330)
        self.assertEqual(len(self.source['cases']), 300)
        self.assertEqual(self.source['case_versions'][('CASE-001', 1)]['version'], 1)
        self.assertEqual(self.source['cases']['CASE-001']['version'], 2)

    def test_default_interface_remains_latest_only(self):
        default = self.subject.audit(ARCHIVE, RECOVERED)
        explicit = self.subject.audit(ARCHIVE, RECOVERED, include_legacy=False)
        self.assertEqual(default, explicit)
        self.assertNotIn('historical_projection', default['runtime_projection'])
        self.assertEqual(len(default['runtime_projection']['mappings']), 300)

    def test_exact30_legacy_contracts_and_rejection(self):
        result = self.subject.audit(ARCHIVE, RECOVERED, include_legacy=True)
        history = result['runtime_projection']['historical_projection']
        rows = history['mappings']
        self.assertEqual({(r['case_id'], r['version']) for r in rows},
                         {(f'CASE-{n:03d}', 1) for n in range(1, 31)})
        self.assertEqual(history['native_execution'], 'NOT_RUN')
        self.assertEqual(history['sessions_executed'], 0)
        self.assertFalse(history['publication_allowed'])
        for row in rows:
            case = self.source['case_versions'][(row['case_id'], row['version'])]
            projected = self.subject.project_case(case)
            self.subject.validate_projection(case, projected, legacy=True)
            self.assertTrue(projected['caseContract']['legacySchema'])
            self.assertIsNone(projected['caseContract']['topicId'])
            self.assertEqual(projected['caseContract']['safetyDisposition'], 'LEGACY_SUPERSEDED_NO_LEARNER_RELEASE')
            self.assertEqual(row['content_sha256'], case['content_sha256'])
            with self.assertRaises(self.subject.HTTPException) as caught:
                self.subject.project_case(case, allow_draft_source=False)
            self.assertEqual(caught.exception.status_code, 409)

    def test_missing_extra_or_unknown_version_rejected(self):
        source = copy.deepcopy(self.source)
        source['case_versions'].pop(('CASE-001', 1))
        with self.assertRaises(ValueError): self.subject.audit_legacy_versions(source)
        source = copy.deepcopy(self.source)
        source['case_versions'][('CASE-999', 1)] = source['case_versions'].pop(('CASE-001', 1))
        with self.assertRaises(ValueError): self.subject.audit_legacy_versions(source)
        source = copy.deepcopy(self.source)
        source['case_versions'][('CASE-001', 3)] = source['case_versions'][('CASE-001', 1)]
        with self.assertRaises(ValueError): self.subject.audit_legacy_versions(source)

    def test_legacy_tag_cannot_hide_projection_field_changes(self):
        case = self.source['case_versions'][('CASE-001', 1)]
        projected = self.subject.project_case(case)
        for field, value in [('legacySchema', False), ('topicId', 'invented'),
                             ('scenarioVariant', 'A'), ('learningLevels', ['L1']),
                             ('safetyDisposition', 'APPROVED')]:
            with self.subTest(field=field):
                altered = copy.deepcopy(projected)
                altered['caseContract'][field] = value
                with self.assertRaises(ValueError):
                    self.subject.validate_projection(case, altered, legacy=True)

    def test_enriched_or_nonhistorical_case_cannot_claim_legacy(self):
        case = copy.deepcopy(self.source['case_versions'][('CASE-001', 1)])
        projected = self.subject.project_case(case)
        case['topic_id'] = 'invented'
        with self.assertRaises(ValueError): self.subject.validate_projection(case, projected, legacy=True)
        case = self.source['cases']['CASE-001']
        with self.assertRaises(ValueError):
            self.subject.validate_projection(case, self.subject.project_case(case), legacy=True)

    def test_option_flags_require_exact_booleans(self):
        for value in [1, 0, 'true', None, []]:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.subject.audit(ARCHIVE, RECOVERED, include_legacy=value)


if __name__ == '__main__':
    unittest.main()

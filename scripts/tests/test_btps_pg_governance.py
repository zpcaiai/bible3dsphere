"""Regression for exact archived governance identities and review denominators."""
from pathlib import Path
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

from audit_btps_pg_governance import validate_governance
from audit_btps_review_orders import ROLES, latest_manifest
from audit_btps_sources import SourceAuditError, load_source


class GovernanceReadbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, _ = load_source(Path(os.environ['BTPS_V110_ARCHIVE']))

    def rows(self):
        return [
            {'id': f'btps-kae.{kind}.{asset_id}', 'version': str(key[2]),
             'content_sha256': self.manifest[key], 'provenance_sha256': self.manifest[key],
             'qualification_only': True, 'publication_flag_safe': True,
             'review_status': 'theology_review', 'published_at': None, 'retired_at': None,
             'required_reviews_json': sorted(ROLES), 'batch_id': '10' if kind == 'cases' else '09'}
            for (kind, asset_id), key in latest_manifest(self.manifest).items()
        ]

    def test_exact_latest_governance_baseline_retains_all_denominators(self):
        result = validate_governance(self.manifest, self.rows(), 0)
        self.assertEqual(result, {
            'governance_rows_verified': 827, 'legacy_case_version_pairs': 30,
            'governance_batches': {'09': 527, '10': 300}, 'required_review_slots': 4135,
            'published_rows': 0, 'human_reviews': 0,
        })

    def test_case_normalization_and_duplicate_aliases_cannot_replace_exact_identity(self):
        rows = self.rows()
        rows[0]['id'] = rows[0]['id'].lower()
        with self.assertRaisesRegex(SourceAuditError, 'exact governance identity/version'):
            validate_governance(self.manifest, rows, 0)
        rows = self.rows()
        rows[0] = rows[1].copy()
        with self.assertRaisesRegex(SourceAuditError, 'exact governance identity/version'):
            validate_governance(self.manifest, rows, 0)

    def test_null_qualification_and_duplicate_roles_are_not_a_positive_baseline(self):
        rows = self.rows()
        rows[0]['qualification_only'] = None
        with self.assertRaisesRegex(SourceAuditError, 'qualification or publication flag'):
            validate_governance(self.manifest, rows, 0)
        rows = self.rows()
        rows[0]['required_reviews_json'] = [sorted(ROLES)[0]] * 5
        with self.assertRaisesRegex(SourceAuditError, 'exact five-role contract'):
            validate_governance(self.manifest, rows, 0)
        with self.assertRaisesRegex(SourceAuditError, 'Unexpected BTPS human review'):
            validate_governance(self.manifest, self.rows(), 1)

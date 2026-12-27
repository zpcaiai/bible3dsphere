"""Exact governance body identity and byte checks for the integrated R1-02 reader."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import audit_btps_pg_r1_02 as integrated
from audit_btps_sources import SourceAuditError


def body_digest(body: dict) -> str:
    data = json.dumps(body, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


class GovernanceBodyTest(unittest.TestCase):
    def setUp(self):
        self.metadata, self.bodies = [], []
        for i in range(827):
            key = {'id': f'btps-kae.cases.P-{i:03}', 'version': '2' if i < 30 else '1'}
            body = {'title': f'原文 {i}', 'detail': {'values': [False, 1], 'text': '行\n二'}}
            self.metadata.append(dict(key, content_sha256=body_digest(body)))
            self.bodies.append(dict(key, content_json=body, readback_pid=17))

    def check_bodies(self):
        return integrated.validate_governance_bodies(self.metadata, self.bodies)

    def test_all_bodies_and_independent_object_order(self):
        self.bodies[0]['content_json'] = {'detail': {'text': '行\n二', 'values': [False, 1]}, 'title': '原文 0'}
        self.assertEqual(self.check_bodies(), 827)

    def test_first_changed_without_digest_update(self):
        self.bodies[0]['content_json']['title'] += ' '
        with self.assertRaisesRegex(SourceAuditError, 'body digest'):
            self.check_bodies()

    def test_last_changed_without_digest_update(self):
        self.bodies[-1]['content_json']['detail']['text'] = '行二'
        with self.assertRaisesRegex(SourceAuditError, 'body digest'):
            self.check_bodies()

    def test_false_and_zero_are_not_interchangeable(self):
        self.bodies[413]['content_json']['detail']['values'][0] = 0
        with self.assertRaisesRegex(SourceAuditError, 'body digest'):
            self.check_bodies()

    def test_embedded_self_digest_cannot_be_removed_from_governance_body(self):
        self.bodies[0]['content_json']['content_sha256'] = self.metadata[0]['content_sha256']
        with self.assertRaisesRegex(SourceAuditError, 'body digest'):
            self.check_bodies()

    def test_non_object_or_size_guard_rejection(self):
        for value in (None, ['not an object'], 'text', False, 2):
            with self.subTest(kind=type(value).__name__):
                self.bodies[0]['content_json'] = value
                with self.assertRaisesRegex(SourceAuditError, 'body object'):
                    self.check_bodies()

    def test_exact_identity(self):
        self.bodies[0]['id'] = self.bodies[0]['id'].lower()
        with self.assertRaisesRegex(SourceAuditError, 'identity/version'):
            self.check_bodies()

    def test_legacy_version_is_not_the_selected_version(self):
        self.bodies[0]['version'] = '1'
        with self.assertRaisesRegex(SourceAuditError, 'identity/version'):
            self.check_bodies()

    def test_body_reordering_cannot_be_hidden_by_set_equality(self):
        self.bodies[0], self.bodies[1] = self.bodies[1], self.bodies[0]
        with self.assertRaisesRegex(SourceAuditError, 'identity/version'):
            self.check_bodies()

    def test_duplicate_body_id_does_not_replace_a_missing_row(self):
        self.bodies[1] = self.bodies[0].copy()
        with self.assertRaisesRegex(SourceAuditError, 'identity/version'):
            self.check_bodies()

    def test_empty_body_is_not_a_verified_metadata_fixture(self):
        self.bodies[0]['content_json'] = {}
        with self.assertRaisesRegex(SourceAuditError, 'body digest'):
            self.check_bodies()

    def test_shortened_metadata_and_bodies_still_fail(self):
        self.metadata.pop()
        self.bodies.pop()
        with self.assertRaisesRegex(SourceAuditError, 'body denominator'):
            self.check_bodies()

    def test_missing_last_body(self):
        self.bodies.pop()
        with self.assertRaisesRegex(SourceAuditError, 'body denominator'):
            self.check_bodies()

    def test_extra_body(self):
        self.bodies.append(self.bodies[-1].copy())
        with self.assertRaisesRegex(SourceAuditError, 'body denominator'):
            self.check_bodies()


if __name__ == '__main__':
    unittest.main()

"""Canonical schema-name context creation uses the same exclusive lease."""
import uuid

from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import prepared, context, save, image
from test_context_transaction_lock import BUSY, external_lease


def test_canonical_context_creation_is_exclusive_and_retryable(prepared):
    client, database, email, headers, _, _ = prepared
    save(client, headers, context('7_12'))
    body = {'record_type': 'profile_snapshot', 'schema_name': 'learner-context',
            'payload': {'role': 'learner', 'ageBand': '7_12', 'locale': 'zh-CN',
                        'goals': ['ai_discernment'],
                        'consent': {'dataMinimizationAccepted': True, 'guardianConfirmed': True}},
            'idempotency_key': 'context-alias-'+uuid.uuid4().hex, 'retention_days': 1}
    before = image(database, email)
    with external_lease(database, email, shared=True):
        denied = client.post(BASE+'/records', headers=headers, json=body)
        after = image(database, email)
    assert denied.status_code == 409 and denied.json()['detail'] == BUSY
    assert after == before
    created = client.post(BASE+'/records', headers=headers, json=body)
    assert created.status_code == 201
    assert created.json()['record']['schema_name'] == 'learner-context'
    final = image(database, email)
    assert len(final[0]) == len(before[0])+1 and len(final[1]) == len(before[1])+1

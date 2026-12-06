"""Actual multi-owner purge rollback, lease release and successful retry."""
from contextlib import closing

from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import prepared, context, save, image
from test_context_transaction_lock import BUSY, external_lease


def test_busy_later_owner_rolls_back_the_whole_purge_and_releases_prior_leases(prepared):
    client, database, email, headers, _, _ = prepared
    first_id = save(client, headers, context('7_12'))
    client.cookies.clear()
    registered, account = register(client, 'bearer')
    assert registered.status_code == 200
    other_headers = {'Authorization': 'Bearer '+registered.json()['token']}
    client.cookies.clear()
    try:
        second_id = save(client, other_headers, context('7_12'))
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('UPDATE users SET is_admin=TRUE WHERE email=%s', (email,))
            cur.execute("UPDATE sunday_school_ai_formation_records SET retention_until=NOW()-INTERVAL '1 day' "
                        'WHERE id=ANY(%s::uuid[])', ([first_id, second_id],))
            assert cur.rowcount == 2
            conn.commit()
        owners = sorted([email, account['email']], key=lambda value: ('personal:'+value, value))
        before = [image(database, owner) for owner in owners]
        with external_lease(database, owners[1], shared=True):
            denied = client.post(BASE+'/admin/retention/purge', headers=headers)
            after_denial = [image(database, owner) for owner in owners]
            assert denied.status_code == 409
            assert denied.json()['detail'] == BUSY and after_denial == before
            # The purge acquired this earlier scope, then had to roll it back.
            with external_lease(database, owners[0], shared=False):
                pass_through = client.get(BASE+'/manifest', headers=headers)
                assert pass_through.status_code == 200
        purged = client.post(BASE+'/admin/retention/purge', headers=headers)
        assert purged.status_code == 200 and purged.json()['purgedRecords'] == 2
        after = [image(database, owner) for owner in owners]
        for state in after:
            assert len(state[0]) == 1 and state[0][0]['status'] == 'deleted'
            assert state[0][0]['payload_json'] == {} and state[0][0]['revision'] == 2
        assert after[owners.index(email)][1][-1]['action'] == 'retention.purged'
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE actor_email=%s', (account['email'],))
            cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE email=%s', (account['email'],))
            conn.commit()

"""Real fixture dependency controls; not full-backend or SESSION fault qualification."""
import ast
from contextlib import closing
import hashlib
import json
from pathlib import Path

from psycopg2.extras import RealDictCursor

from test_choice_boundary import BASE, actor, isolated_rate_limits, scenario_service, service


def authority_postimage(database, email):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        cur.execute('SELECT email,is_admin,is_banned FROM users WHERE email=%s', (email,))
        account = cur.fetchall()
        cur.execute('SELECT action,resource_id FROM sunday_school_ai_formation_audit WHERE actor_email=%s ORDER BY id', (email,))
        audit = cur.fetchall()
    assert pid > 0 and len(account) == 1
    digest = hashlib.sha256(json.dumps([account, audit], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    print('NATIVE_ADMIN_DEPENDENCY_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'sha256': digest}), flush=True)
    return account, audit


def test_fixture_extracts_exact_current_admin_dependency(service):
    _, _, namespace = service
    assert callable(namespace.get('_is_current_admin')), 'Native fixture omits canonical current-admin dependency'
    original = Path(__file__).resolve().parents[2] / 'main.py'
    nodes = [n for n in ast.parse(original.read_text()).body
             if isinstance(n, ast.FunctionDef) and n.name == '_is_current_admin']
    assert len(nodes) == 1
    canonical = dict(namespace)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(original), 'exec'), canonical)
    actual = namespace['_is_current_admin'].__code__
    expected = canonical['_is_current_admin'].__code__
    assert actual.co_code == expected.co_code
    assert actual.co_consts == expected.co_consts
    assert actual.co_names == expected.co_names


def test_current_admin_dependency_observes_actual_sql_authority(actor):
    _, database, email, _ = actor
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s', (email,))
        assert cur.rowcount == 1
        conn.commit()
    from routers import ai_formation as formation
    with closing(database()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        formation._require_current_admin(cur, email)
    account, _ = authority_postimage(database, email)
    assert account == [(email, True, False)]


def test_authorized_http_purge_reaches_current_admin_without_missing_symbol(actor, service):
    client, database, email, headers = actor
    _, _, namespace = service
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s', (email,))
        assert cur.rowcount == 1
        conn.commit()
    namespace['_invalidate_admin_cache'](email)
    response = client.post(BASE + '/admin/retention/purge', headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()['ok'] is True
    assert response.json()['purgedRecords'] == 0
    _, audit = authority_postimage(database, email)
    assert [row[0] for row in audit] == ['retention.purged']


def test_banned_admin_http_purge_rejects_without_mutation(actor, service):
    client, database, email, headers = actor
    _, _, namespace = service
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE users SET is_admin=TRUE,is_banned=TRUE WHERE email=%s', (email,))
        assert cur.rowcount == 1
        conn.commit()
    namespace['_invalidate_admin_cache'](email)
    before = authority_postimage(database, email)
    response = client.post(BASE + '/admin/retention/purge', headers=headers)
    # main._get_session_user excludes banned accounts before admin authorization.
    assert response.status_code == 401, response.text
    assert authority_postimage(database, email) == before


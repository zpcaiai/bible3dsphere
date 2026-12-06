import pytest
from scripts.purge_xiaodi_expired import purge
from jdt_memory import JdtMemoryStore
from jdt_speech import issue_receipt
from test_jdt_memory_schema import database

pytestmark = pytest.mark.no_db


@pytest.fixture(autouse=True)
def _hermetic_voice(monkeypatch):
    from dataclasses import replace
    import jdt_speech
    if not jdt_speech.voice_ready():
        monkeypatch.setattr(
            jdt_speech,
            'settings',
            replace(jdt_speech.settings, elevenlabs_api_key='hermetic-protocol-fixture', elevenlabs_voice_id='XrExE9yKIg1WjnnlVkGX'),
        )


def test_physical_expiry_for_inactive_owners_and_role_boundary(database):
    connect, admin = database
    store = JdtMemoryStore(connect, lambda c:c.close())
    for email in ['expired@example.test', 'active@example.test']:
        user = {'email':email}
        store.set_consent(user, True)
        store.remember(user, 'language', '中文')
        store.audit(user, 'calculator', {'expression':'2+2'}, 'STARTED')
        issue_receipt(store, user, '学习', '一起学习新的知识。')
    with admin.cursor() as cur:
        cur.execute("UPDATE jdt_memory_items SET created_at=now()-interval '8 days',expires_at=now()-interval '1 day' WHERE owner_email='expired@example.test'")
        cur.execute("UPDATE jdt_playback_receipts SET created_at=now()-interval '6 minutes',expires_at=now()-interval '1 minute' WHERE owner_email='expired@example.test'")
        cur.execute("UPDATE jdt_tool_audit SET created_at=now()-interval '8 days' WHERE owner_email='expired@example.test'")
    ordinary = connect()
    with pytest.raises(PermissionError):
        purge(ordinary)
    ordinary.close()
    assert purge(admin) == {'preferences':1, 'playbackReceipts':1, 'toolAudit':1}
    with admin.cursor() as cur:
        for table in ['jdt_memory_items','jdt_playback_receipts','jdt_tool_audit']:
            cur.execute(f'SELECT owner_email FROM {table}')
            assert cur.fetchall() == [('active@example.test',)]


def test_purge_cli_redacts_dsn_and_enforces_operator_role(database, capsys):
    import json
    import os
    from scripts import purge_xiaodi_expired as cli

    for bad in [{}, {'JDT_MAINTENANCE_DATABASE_URL': '   '}, {'JDT_MAINTENANCE_DATABASE_URL': 'your_maintenance_dsn_secret'}]:
        assert cli.run_cli(environ=bad) == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload == {'ok': False, 'state': 'MAINTENANCE_DSN_REQUIRED'}
        assert 'your_maintenance_dsn_secret' not in json.dumps(payload)

    assert cli.run_cli(environ={'JDT_MAINTENANCE_DATABASE_URL': 'postgresql://secret_user:secret_pass_canary@127.0.0.1:1/neondb'}) == 2
    failed = json.loads(capsys.readouterr().out)
    assert failed == {'ok': False, 'state': 'MAINTENANCE_CONNECTION_FAILED'}
    assert 'secret_pass_canary' not in json.dumps(failed)

    admin_dsn = os.environ['JDT_TEST_DATABASE_URL']
    _, admin = database
    with admin.cursor() as cur:
        cur.execute('SELECT current_schema()')
        schema = cur.fetchone()[0]
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname='xiaodi_ordinary_cli_role'")
        if not cur.fetchone():
            cur.execute("CREATE ROLE xiaodi_ordinary_cli_role LOGIN PASSWORD 'ordinary_pw_canary' NOSUPERUSER NOBYPASSRLS")
    ordinary_dsn = admin_dsn.replace('://postgres:', '://xiaodi_ordinary_cli_role:').rsplit('@', 1)
    ordinary_dsn = ordinary_dsn[0].split(':', 2)[0] + ':' + ordinary_dsn[0].split(':', 2)[1] + ':ordinary_pw_canary@' + ordinary_dsn[1]
    assert cli.run_cli(environ={'JDT_MAINTENANCE_DATABASE_URL': ordinary_dsn}) == 2
    denied = json.loads(capsys.readouterr().out)
    assert denied == {'ok': False, 'state': 'MAINTENANCE_ROLE_DENIED'}
    assert 'ordinary_pw_canary' not in json.dumps(denied)

    scoped_admin_dsn = f"{admin_dsn}?options=-csearch_path%3D{schema}"
    assert cli.run_cli(environ={'JDT_MAINTENANCE_DATABASE_URL': scoped_admin_dsn}) == 0
    ok_payload = json.loads(capsys.readouterr().out)
    assert set(ok_payload) == {'preferences', 'playbackReceipts', 'toolAudit'}


def test_hourly_expiry_cleanup_workflow_is_present_and_isolated():
    import json
    from pathlib import Path
    import yaml

    wf_path = Path(__file__).resolve().parents[2] / '.github/workflows/xiaodi-expiry-cleanup.yml'
    assert wf_path.is_file()
    doc = yaml.safe_load(wf_path.read_text())
    triggers = doc.get('on') or doc.get(True)
    assert triggers['schedule'] == [{'cron': '0 * * * *'}]
    assert 'workflow_dispatch' in triggers
    assert doc['permissions'] == {'contents': 'read'}
    steps_text = json.dumps(doc['jobs'])
    assert 'JDT_MAINTENANCE_DATABASE_URL' in steps_text
    assert 'DATABASE_URL:' not in steps_text
    assert 'scripts.purge_xiaodi_expired' in steps_text


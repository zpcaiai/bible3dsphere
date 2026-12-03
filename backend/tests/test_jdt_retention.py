import pytest
from scripts.purge_xiaodi_expired import purge
from jdt_memory import JdtMemoryStore
from jdt_speech import issue_receipt
from test_jdt_memory_schema import database

pytestmark = pytest.mark.no_db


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

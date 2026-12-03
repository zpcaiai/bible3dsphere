import hashlib
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from jdt_memory import JdtMemoryStore
from test_jdt_memory_schema import database

pytestmark = pytest.mark.no_db
ONE = {"email": "one@example.test", "tenant_id": "tenant-one"}


def store_for(database):
    connect, _ = database
    return JdtMemoryStore(connect, lambda c: c.close())


def test_real_persistence_opt_in_explicit_preferences_and_revocation(database):
    store = store_for(database)
    assert store.snapshot(ONE)["enabled"] is False
    with pytest.raises(HTTPException) as error:
        store.remember(ONE, "learning_goal", "学习Python")
    assert error.value.status_code == 403
    store.set_consent(ONE, True)
    saved = store.remember(ONE, "learning_goal", "学习Python")
    # A fresh store/connection reads committed SQL post-images, not instance state.
    fresh = store_for(database)
    assert fresh.context(ONE) == {"learning_goal": "学习Python"}
    assert fresh.snapshot({**ONE, "tenant_id": "tenant-two"})["items"] == []
    assert fresh.snapshot({"email": "two@example.test", "tenant_id": "tenant-one"})["items"] == []
    fresh.forget({**ONE, "tenant_id": "tenant-two"}, saved["id"])
    assert len(fresh.snapshot(ONE)["items"]) == 1
    fresh.set_consent(ONE, False)
    assert fresh.snapshot(ONE)["items"] == []
    with pytest.raises(HTTPException):
        fresh.context(ONE)


@pytest.mark.parametrize("value", ["password is test", "我的病历", "someone@example.test", "13800000000", "我想自杀"])
def test_no_sensitive_narratives_saved(database, value):
    store = store_for(database)
    store.set_consent(ONE, True)
    with pytest.raises(HTTPException):
        store.remember(ONE, "interests", value)
    assert store.snapshot(ONE)["items"] == []


def test_expiration_delete_and_audit_contains_only_hashes(database):
    store = store_for(database)
    store.set_consent(ONE, True)
    store.remember(ONE, "reply_style", "简洁")
    with store.transaction(ONE) as (cur, email, tenant):
        cur.execute("UPDATE jdt_memory_items SET created_at=now()-interval '8 days',expires_at=now()-interval '1 day' WHERE owner_email=%s AND tenant_id=%s", (email, tenant))
    assert store.snapshot(ONE)["items"] == []
    audit = store.audit(ONE, "calculator", {"expression": "7*9"}, "STARTED")
    store.audit(ONE, "calculator", {"expression": "7*9"}, "SUCCEEDED", audit)
    with store.transaction(ONE) as (cur, email, tenant):
        cur.execute("SELECT input_sha256,state FROM jdt_tool_audit WHERE id=%s", (audit,))
        digest, state = cur.fetchone()
        assert digest == hashlib.sha256(json.dumps({"expression": "7*9"}, sort_keys=True).encode()).hexdigest()
        assert state == "SUCCEEDED"
        cur.execute("SELECT COUNT(*) FROM jdt_memory_items")
        assert cur.fetchone()[0] == 0

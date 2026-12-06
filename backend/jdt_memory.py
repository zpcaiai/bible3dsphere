"""Purpose-scoped SQL memory; no transcripts, inferred profiles or in-memory DB."""
from contextlib import contextmanager
import hashlib
import json
import re
from uuid import uuid4

from fastapi import HTTPException
from crisis_engine import triage

KINDS = frozenset({"preferred_name", "language", "reply_style", "learning_goal", "interests"})
SENSITIVE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:\+?\d[\s-]?){8,}|"
    r"密码|口令|住址|身份证|银行卡|病历|诊断|自杀|虐待|性史|认罪|隐私|色情|"
    r"password|secret|diagnos|medical|confession|sexual|suicid|api.?key|bearer\s", re.I,
)


def identity(user):
    email = str(user.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(401, "请先登录")
    # Tenant comes from the trusted session, never a request body/header.
    tenant = str(user.get("tenant_id") or user.get("tenantId") or f"personal:{email}")
    if len(tenant) > 300:
        raise HTTPException(403, "无效的会话租户")
    return email, tenant


def safe_preference(kind, value):
    value = value.strip()
    if kind not in KINDS or not value or len(value) > 240:
        raise HTTPException(422, "只接受简短的称呼、语言、表达风格、学习目标或兴趣偏好")
    if SENSITIVE.search(value) or triage(value)["riskLevel"] != "green":
        raise HTTPException(422, "请勿将隐私、健康、危机或他人身份信息保存为偏好记忆")
    return value


class JdtMemoryStore:
    def __init__(self, get_db=None, release_db=None):
        self.get_db = get_db
        self.release_db = release_db

    @contextmanager
    def transaction(self, user):
        if not self.get_db or not self.release_db:
            raise HTTPException(503, "小迪的数据库能力尚未配置")
        email, tenant = identity(user)
        conn = None
        try:
            conn = self.get_db()
            with conn.cursor() as cur:
                # Check each checked-out transaction: pooled sessions can change
                # effective role, and FORCE RLS does not constrain bypass roles.
                cur.execute("SELECT NOT (rolsuper OR rolbypassrls) FROM pg_catalog.pg_roles WHERE rolname=current_user")
                role = cur.fetchone()
                if role is None or role[0] is not True:
                    raise HTTPException(503, "小迪的数据库暂不可用，本次未确认完成")
                cur.execute("SELECT set_config('app.jdt_owner',%s,true),set_config('app.jdt_tenant',%s,true)", (email, tenant))
                yield cur, email, tenant
            conn.commit()
        except HTTPException:
            if conn is not None:
                conn.rollback()
            raise
        except Exception:
            if conn is not None:
                conn.rollback()
            raise HTTPException(503, "小迪的数据库暂不可用，本次未确认完成") from None
        finally:
            if conn is not None:
                self.release_db(conn)

    @staticmethod
    def _consent(cur, email, tenant):
        cur.execute("INSERT INTO jdt_memory_consent(owner_email,tenant_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (email, tenant))
        cur.execute("SELECT enabled,revision FROM jdt_memory_consent WHERE owner_email=%s AND tenant_id=%s FOR UPDATE", (email, tenant))
        return cur.fetchone()

    def snapshot(self, user):
        with self.transaction(user) as (cur, email, tenant):
            enabled, revision = self._consent(cur, email, tenant)
            cur.execute("DELETE FROM jdt_memory_items WHERE owner_email=%s AND tenant_id=%s AND expires_at<=now()", (email, tenant))
            cur.execute("SELECT id,kind,value,expires_at FROM jdt_memory_items WHERE owner_email=%s AND tenant_id=%s AND expires_at>now() AND %s ORDER BY kind", (email, tenant, enabled))
            items = [{"id": str(r[0]), "kind": r[1], "value": r[2], "expiresAt": r[3].isoformat()} for r in cur.fetchall()]
        return {"enabled": enabled, "revision": revision, "items": items, "retentionDays": 7, "transcriptStored": False}

    def set_consent(self, user, enabled):
        if type(enabled) is not bool:
            raise HTTPException(422, "同意状态必须是布尔值")
        with self.transaction(user) as (cur, email, tenant):
            self._consent(cur, email, tenant)
            cur.execute("UPDATE jdt_memory_consent SET enabled=%s,revision=revision+1,updated_at=now() WHERE owner_email=%s AND tenant_id=%s", (enabled, email, tenant))
            cur.execute("DELETE FROM jdt_playback_receipts WHERE owner_email=%s AND tenant_id=%s", (email, tenant))
            if not enabled:
                cur.execute("DELETE FROM jdt_memory_items WHERE owner_email=%s AND tenant_id=%s", (email, tenant))
        return self.snapshot(user)

    def remember(self, user, kind, value):
        value = safe_preference(kind, value)
        with self.transaction(user) as (cur, email, tenant):
            enabled, _ = self._consent(cur, email, tenant)
            if not enabled:
                raise HTTPException(403, "请先明确开启偏好记忆")
            cur.execute("""INSERT INTO jdt_memory_items(id,owner_email,tenant_id,kind,value,expires_at)
                VALUES (%s,%s,%s,%s,%s,now()+interval '7 days')
                ON CONFLICT(owner_email,tenant_id,kind) DO UPDATE
                SET value=EXCLUDED.value,created_at=now(),expires_at=now()+interval '7 days'
                RETURNING id""", (str(uuid4()), email, tenant, kind, value))
            item_id = str(cur.fetchone()[0])
            self._invalidate(cur, email, tenant)
        return {"id": item_id, **self.snapshot(user)}

    def forget(self, user, item_id=None):
        with self.transaction(user) as (cur, email, tenant):
            self._consent(cur, email, tenant)
            if item_id is None:
                cur.execute("DELETE FROM jdt_memory_items WHERE owner_email=%s AND tenant_id=%s", (email, tenant))
            else:
                cur.execute("DELETE FROM jdt_memory_items WHERE owner_email=%s AND tenant_id=%s AND id=%s", (email, tenant, str(item_id)))
            self._invalidate(cur, email, tenant)
        return self.snapshot(user)

    @staticmethod
    def _invalidate(cur, email, tenant):
        cur.execute("UPDATE jdt_memory_consent SET revision=revision+1,updated_at=now() WHERE owner_email=%s AND tenant_id=%s", (email, tenant))
        cur.execute("DELETE FROM jdt_playback_receipts WHERE owner_email=%s AND tenant_id=%s", (email, tenant))

    def context(self, user):
        snapshot = self.snapshot(user)
        if not snapshot["enabled"]:
            raise HTTPException(403, "偏好记忆未启用或已撤回同意")
        return {item["kind"]: item["value"] for item in snapshot["items"]}

    def audit(self, user, tool, arguments, state, audit_id=None):
        audit_id = audit_id or str(uuid4())
        digest = hashlib.sha256(json.dumps(arguments, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self.transaction(user) as (cur, email, tenant):
            cur.execute("DELETE FROM jdt_tool_audit WHERE owner_email=%s AND tenant_id=%s AND created_at<now()-interval '7 days'", (email, tenant))
            if state == "STARTED":
                cur.execute("INSERT INTO jdt_tool_audit(id,owner_email,tenant_id,tool_name,input_sha256,state) VALUES (%s,%s,%s,%s,%s,%s)", (audit_id, email, tenant, tool, digest, state))
            else:
                cur.execute("UPDATE jdt_tool_audit SET state=%s WHERE id=%s AND owner_email=%s AND tenant_id=%s AND input_sha256=%s", (state, audit_id, email, tenant, digest))
                if cur.rowcount != 1:
                    raise HTTPException(409, "工具审计记录不匹配")
        return audit_id

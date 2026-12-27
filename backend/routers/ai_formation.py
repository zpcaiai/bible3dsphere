"""Authenticated, fail-closed Sunday School AI-formation API (Batches 01-12)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import hashlib
import json
import os
import re
import uuid
from typing import Any, get_args

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.routing import APIRoute
import psycopg2
from psycopg2.errors import LockNotAvailable
from psycopg2.extras import Json, RealDictCursor, execute_values
from pydantic import ValidationError
from starlette.datastructures import MutableHeaders
from starlette.types import Message, Receive, Scope, Send

from ai_formation import BATCHES, MODULE_MANIFEST, TRACKS
from ai_formation.catalog import RELEASE_GATES
from ai_formation.content_audit import (
    REQUIRED_REVIEW_ATTESTATIONS,
    canonical_json,
    required_reviews,
    sha256_text,
)
from ai_formation.contracts import (
    BlindAdjudicationCreateRequest,
    BlindProtocolCreateRequest,
    BlindProtocolLockRequest,
    BlindRatingCreateRequest,
    BlindSlotSealRequest,
    ContentPublicationRequest,
    ContentReviewCreate,
    LearnerContextV1,
    PracticeCaseSessionV1,
    RecordEnvelopeCreate,
    RecordEnvelopePatch,
    RecordStateTransition,
    RecordType,
    ReleaseDecisionCreate,
    ReleaseEvidenceV1,
    SafetyCheckRequest,
    ScenarioChoiceRequest,
    ScenarioSessionV1,
    ScenarioStartRequest,
    WorkOrderAssignRequest,
    WorkOrderBindReviewRequest,
    WorkOrderSyncBatchRequest,
    validate_record_payload,
)
from ai_formation.policy import assess_pastoral_safety, evaluate_release_evidence
from ai_formation.qualification_engine import (
    E01_E10_WEIGHTS,
    THRESHOLD_PROFILES,
    build_stratified_holdout_slots,
    compute_e01_e10_weighted_score,
    compute_role_ai_precheck,
    evaluate_blind_protocol_gate,
    is_safety_special_case,
    make_work_order_slot_id,
    validate_blind_rating_verdict_coherence,
)
from ai_formation.spec_registry import SpecValidationError, resolve_schema, schema_catalog, validate_spec_payload
from ai_formation.work_order_content import (
    WORK_ORDER_IDENTITY_MATCH,
    WorkOrderBindingConflict,
    resolve_work_order_content_ids,
)


class _FormationRoute(APIRoute):
    """Keep private reads and handled errors out of HTTP caches."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        # FastAPI can replace a dependency's Response on validation or authorization failure.
        async def send_no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                # ASGI permits an omitted header list. Starlette expects the key.
                message.setdefault("headers", [])
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        await super().handle(scope, receive, send_no_store)


router = APIRouter(
    prefix="/api/v1/sunday-school/ai-formation",
    tags=["sunday-school-ai-formation"],
    route_class=_FormationRoute,
)
_state: dict[str, Any] = {}
_DB_STATES = {"draft", "active", "paused", "completed", "archived", "deleted"}
_REVIEW_AUTHORITY_ENV = {
    "theology_reviewer": "AI_FORMATION_THEOLOGY_REVIEWERS",
    "pastoral_reviewer": "AI_FORMATION_PASTORAL_REVIEWERS",
    "child_safety_reviewer": "AI_FORMATION_CHILD_SAFETY_REVIEWERS",
    "rights_reviewer": "AI_FORMATION_PRIVACY_RIGHTS_REVIEWERS",
    "content_reviewer": "AI_FORMATION_CONTENT_REVIEWERS",
    "accessibility_reviewer": "AI_FORMATION_ACCESSIBILITY_REVIEWERS",
    "release_reviewer": "AI_FORMATION_RELEASE_AUTHORITIES",
}
_HUMAN_GATE_AUTHORITY = {
    "theology": "AI_FORMATION_THEOLOGY_REVIEWERS",
    "pastoral_safety": "AI_FORMATION_PASTORAL_REVIEWERS",
    "child_safety": "AI_FORMATION_CHILD_SAFETY_REVIEWERS",
    "privacy_security": "AI_FORMATION_PRIVACY_RIGHTS_REVIEWERS",
    "accessibility_manual": "AI_FORMATION_ACCESSIBILITY_REVIEWERS",
    "content_quality": "AI_FORMATION_CONTENT_REVIEWERS",
}


def init_ai_formation_router(
    *, get_db, release_db, get_session_user, is_admin=None, require_shared_policy: bool = False,
) -> None:
    schema_catalog()
    _state.update(locals())


def _enabled() -> bool:
    return os.getenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def _user(request: Request) -> dict[str, Any]:
    user = _state["get_session_user"](request)
    if not user or not user.get("email"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def _admin(request: Request) -> dict[str, Any]:
    user = _user(request)
    checker = _state.get("is_admin")
    if not checker or not checker(user["email"]):
        raise HTTPException(status_code=403, detail="AI formation reviewer permission required")
    return user


def _require_current_admin(cursor: RealDictCursor, email: str) -> None:
    checker = _state.get("is_admin")
    if not checker or not checker(email, cursor=cursor):
        raise HTTPException(status_code=403, detail="AI formation reviewer permission required")


def _authorized_email(email: str, env_name: str) -> bool:
    allowed = {
        item.strip().casefold()
        for item in os.getenv(env_name, "").split(",")
        if item.strip()
    }
    return email.strip().casefold() in allowed


def _require_named_authority(email: str, env_name: str, detail: str) -> None:
    if not _authorized_email(email, env_name):
        raise HTTPException(status_code=403, detail=detail)


def _require_enabled() -> None:
    if not _enabled():
        raise HTTPException(status_code=404, detail="AI formation module is not enabled")


def _identity(email: str) -> tuple[str, str]:
    normalized = email.strip().lower()
    return f"personal:{normalized}", normalized


def _owner(cur, email: str) -> None:
    cur.execute("SELECT set_config('app.current_user_email',%s,true)", (email,))


def _lock_learner_context(cur, tenant_id: str, email: str, *, exclusive: bool) -> None:
    key = canonical_json(["btps-ai-formation-context/v1", tenant_id, email])
    command = (
        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS acquired"
        if exclusive else
        "SELECT pg_try_advisory_xact_lock_shared(hashtextextended(%s,0)) AS acquired"
    )
    cur.execute(command, (key,))
    row = cur.fetchone()
    if not row or (row["acquired"] if isinstance(row, dict) else row[0]) is not True:
        raise HTTPException(status_code=409, detail="Learner records are busy; retry the operation")


def _write_audit(
    cur, *, actor_email: str, action: str, resource_type: str,
    resource_id: str, reason_codes: list[str], owner_email: str | None = None,
) -> None:
    owner = (owner_email or actor_email).strip().lower()
    tenant_id, owner = _identity(owner)
    _owner(cur, owner)
    cur.execute(
        "INSERT INTO sunday_school_ai_formation_audit"
        "(tenant_id,email,actor_email,action,resource_type,resource_id,reason_codes_json) "
        "VALUES(%s,%s,%s,%s,%s,%s,%s)",
        (tenant_id, owner, actor_email, action, resource_type, resource_id, Json(reason_codes)),
    )


def _connection():
    if not _state.get("get_db"):
        raise HTTPException(status_code=503, detail="AI formation persistence unavailable")
    return _state["get_db"]()


def _check_age_filter(requested: str | None, saved: str | None) -> None:
    if requested and saved and requested != saved:
        raise HTTPException(status_code=403, detail="Requested age band does not match the saved learner context")


def _saved_learner_context(
    cur, tenant_id: str, email: str, *, requested_age_band: str | None = None,
) -> dict[str, str] | None:
    _lock_learner_context(cur, tenant_id, email, exclusive=False)
    cur.execute(
        "SELECT status,updated_at,COALESCE(payload_json->>'age_band',payload_json->>'ageBand') AS age_band,"
        "(payload_json ?& ARRAY['age_band','ageBand'] AND "
        "(payload_json->'age_band') IS DISTINCT FROM (payload_json->'ageBand')) AS age_alias_conflict,"
        "COALESCE(payload_json->>'role','learner') AS role,payload_json->'consent' AS consent "
        "FROM sunday_school_ai_formation_records "
        "WHERE tenant_id=%s AND email=%s AND deleted_at IS NULL "
        "AND (record_type='learner_context' OR schema_name='learner-context') "
        "ORDER BY updated_at DESC LIMIT 2",
        (tenant_id, email),
    )
    newest = cur.fetchall()
    if not newest:
        return None
    row = newest[0]
    # Record identifiers cannot establish which tied update came last.
    if len(newest) == 2 and row["updated_at"] == newest[1]["updated_at"]:
        raise HTTPException(status_code=409, detail="Stored learner context order requires correction")
    # A paused context still constrains explicit requests. It cannot grant
    # access, and an older active row must never take its place.
    if row["status"] == "paused":
        _check_age_filter(requested_age_band, row.get("age_band"))
        return None
    if row["status"] != "active" or not row.get("age_band"):
        return None
    if row["age_alias_conflict"] or (
        row["age_band"] not in get_args(LearnerContextV1.model_fields["age_band"].annotation)
        or row["role"] not in get_args(LearnerContextV1.model_fields["role"].annotation)
    ):
        raise HTTPException(status_code=409, detail="Stored learner audience requires correction")
    consent = row["consent"]
    if not isinstance(consent, dict):
        raise HTTPException(status_code=409, detail="Stored learner consent requires correction")
    required_flags = (("data_minimization_accepted", "dataMinimizationAccepted"),)
    if row["age_band"] != "adult":
        required_flags += (("guardian_confirmed", "guardianConfirmed"),)
    for aliases in required_flags:
        values = [consent[name] for name in aliases if name in consent]
        if not values or any(value is not True for value in values):
            raise HTTPException(status_code=409, detail="Stored learner consent requires correction")
    _check_age_filter(requested_age_band, row["age_band"])
    return {"age_band": row["age_band"], "role": row["role"]}


def _release(conn) -> None:
    _state["release_db"](conn)


def _idempotent_replay(existing: dict[str, Any] | None, *, payload_hash: str, record_type: str) -> dict[str, Any] | None:
    if not existing:
        return None
    if existing.get("payload_hash") != payload_hash or existing.get("record_type") != record_type:
        raise HTTPException(status_code=409, detail="Idempotency key was already used for a different record")
    replay = dict(existing)
    replay.pop("payload_hash", None)
    return replay


def _normalize_record(body: RecordEnvelopeCreate, *, tenant_id: str, email: str) -> tuple[str | None, str | None, str, dict[str, Any]]:
    schema_name = body.schema_name or body.record_type
    try:
        item = resolve_schema(schema_name)
    except SpecValidationError:
        try:
            legacy_type = RecordType(body.record_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Unknown record schema: {schema_name}") from exc
        try:
            normalized = validate_record_payload(legacy_type, body.payload)
        except ValidationError as invalid:
            raise HTTPException(status_code=422, detail="Invalid AI formation record payload") from invalid
        return None, None, str(normalized.get("version", "1.0.0")), normalized
    try:
        batch_id, version, normalized = validate_spec_payload(
            item["key"], body.payload, tenant_id=tenant_id, learner_id=email
        )
    except SpecValidationError as exc:
        detail = {"message": str(exc), "path": exc.path, "schema": item["key"]}
        raise HTTPException(status_code=422, detail=detail) from exc
    return batch_id, item["key"], version, normalized


def _validate_existing(schema_name: str | None, record_type: str, payload: dict[str, Any], *, tenant_id: str, email: str) -> tuple[str, dict[str, Any]]:
    if schema_name:
        try:
            _batch, version, normalized = validate_spec_payload(
                schema_name, payload, tenant_id=tenant_id, learner_id=email
            )
            return version, normalized
        except SpecValidationError as exc:
            raise HTTPException(status_code=422, detail={"message": str(exc), "path": exc.path, "schema": schema_name}) from exc
    try:
        normalized = validate_record_payload(RecordType(record_type), payload)
    except ValidationError as invalid:
        raise HTTPException(status_code=422, detail="Invalid AI formation record payload") from invalid
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Unknown stored record type") from exc
    return str(normalized.get("version", "1.0.0")), normalized


@router.get("/manifest")
def manifest(request: Request) -> dict[str, Any]:
    _user(request)
    return {
        "ok": True,
        "enabled": _enabled(),
        "manifest": MODULE_MANIFEST,
        "tracks": TRACKS,
        "batches": BATCHES,
        "schemaCount": len(schema_catalog()),
        "contentPolicy": {
            "learnerContentRequiresApprovedReview": True,
            "generatedContentAutoPublishAllowed": False,
            "currentSeedState": "review_pending",
        },
    }


@router.get("/schemas")
def schemas(request: Request, batch_id: str | None = Query(default=None, pattern=r"^(0[1-9]|1[0-2])$")) -> dict[str, Any]:
    _user(request)
    return {"ok": True, "schemas": schema_catalog(batch_id=batch_id, include_schema=True)}


@router.post("/safety/check")
def safety_check(body: SafetyCheckRequest, request: Request) -> dict[str, Any]:
    _user(request)
    decision = assess_pastoral_safety(body.text, age_band=body.age_band, locale=body.locale)
    return {"ok": True, "decision": decision, "inputPersisted": False, "analyticsContainsInput": False}


@router.post("/records", status_code=201)
def create_record(body: RecordEnvelopeCreate, request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    if body.record_type == RecordType.SCENARIO_SESSION and "practice_case_source" in body.payload:
        raise HTTPException(status_code=422, detail="Practice case source is assigned by the scenario start route")
    batch_id, schema_name, schema_version, normalized = _normalize_record(body, tenant_id=tenant_id, email=email)
    canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    record_id = str(uuid.uuid4())
    requested_status = str(normalized.get("status", "active"))
    status = requested_status if requested_status in _DB_STATES - {"deleted"} else "active"
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            _lock_learner_context(
                cur, tenant_id, email,
                exclusive=body.record_type == "learner_context" or schema_name == "learner-context",
            )
            lookup_sql = (
                "SELECT id,record_type,schema_name,payload_json,payload_hash,status,revision,created_at "
                "FROM sunday_school_ai_formation_records "
                "WHERE tenant_id=%s AND email=%s AND idempotency_key=%s AND deleted_at IS NULL"
            )
            lookup_params = (tenant_id, email, body.idempotency_key)
            cur.execute(lookup_sql, lookup_params)
            duplicate = _idempotent_replay(cur.fetchone(), payload_hash=payload_hash, record_type=body.record_type)
            if duplicate:
                conn.commit()
                return {"ok": True, "record": duplicate, "idempotentReplay": True}
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_records"
                "(id,tenant_id,email,batch_id,record_type,schema_name,schema_version,payload_json,payload_hash,status,revision,idempotency_key,retention_until) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,NOW()+(%s * INTERVAL '1 day')) "
                "ON CONFLICT (tenant_id,email,idempotency_key) DO NOTHING "
                "RETURNING id,batch_id,record_type,schema_name,schema_version,payload_json,status,revision,created_at,retention_until",
                (
                    record_id, tenant_id, email, batch_id, body.record_type, schema_name, schema_version,
                    Json(normalized), payload_hash, status, body.idempotency_key, body.retention_days,
                ),
            )
            inserted = cur.fetchone()
            if inserted is None:
                cur.execute(lookup_sql, lookup_params)
                duplicate = _idempotent_replay(cur.fetchone(), payload_hash=payload_hash, record_type=body.record_type)
                if duplicate is None:
                    raise HTTPException(status_code=409, detail="Idempotency key is unavailable")
                conn.commit()
                return {"ok": True, "record": duplicate, "idempotentReplay": True}
            record = dict(inserted)
            _write_audit(
                cur, actor_email=email, action="record.created", resource_type=body.record_type,
                resource_id=record_id, reason_codes=["USER_EXPLICIT_SUBMISSION"],
            )
            conn.commit()
        return {"ok": True, "record": record, "idempotentReplay": False}
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.get("/records")
def list_records(
    request: Request,
    record_type: str | None = None,
    batch_id: str | None = Query(default=None, pattern=r"^(0[1-9]|1[0-2])$"),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            cur.execute(
                "SELECT id,batch_id,record_type,schema_name,schema_version,payload_json,status,revision,created_at,updated_at,retention_until "
                "FROM sunday_school_ai_formation_records "
                "WHERE tenant_id=%s AND email=%s AND deleted_at IS NULL "
                "AND (%s IS NULL OR record_type=%s) AND (%s IS NULL OR batch_id=%s) "
                "ORDER BY created_at DESC LIMIT %s",
                (tenant_id, email, record_type, record_type, batch_id, batch_id, limit),
            )
            items = [dict(row) for row in cur.fetchall()]
        return {"ok": True, "records": items}
    finally:
        _release(conn)


@router.patch("/records/{record_id}")
def update_record(record_id: uuid.UUID, body: RecordEnvelopePatch, request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            _lock_learner_context(cur, tenant_id, email, exclusive=True)
            cur.execute(
                "SELECT record_type,schema_name,revision,payload_json ? 'practice_case_source' AS bound_practice_case "
                "FROM sunday_school_ai_formation_records "
                "WHERE id=%s AND tenant_id=%s AND email=%s AND deleted_at IS NULL FOR UPDATE",
                (str(record_id), tenant_id, email),
            )
            current = cur.fetchone()
            if not current:
                raise HTTPException(status_code=404, detail="AI formation record not found")
            if current["revision"] != body.expected_revision:
                raise HTTPException(status_code=409, detail="Record was updated by another request")
            if current["record_type"] == RecordType.SCENARIO_SESSION and (
                current["bound_practice_case"] or "practice_case_source" in body.payload
            ):
                raise HTTPException(status_code=409, detail="Bound practice case sessions must use the choices route")
            schema_version, normalized = _validate_existing(
                current["schema_name"], current["record_type"], body.payload, tenant_id=tenant_id, email=email
            )
            canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            cur.execute(
                "UPDATE sunday_school_ai_formation_records SET payload_json=%s,payload_hash=%s,schema_version=%s,"
                "revision=revision+1,updated_at=NOW() WHERE id=%s AND revision=%s "
                "RETURNING id,batch_id,record_type,schema_name,schema_version,payload_json,status,revision,updated_at",
                (Json(normalized), payload_hash, schema_version, str(record_id), body.expected_revision),
            )
            updated = dict(cur.fetchone())
            _write_audit(
                cur, actor_email=email, action="record.updated", resource_type=current["record_type"],
                resource_id=str(record_id), reason_codes=["USER_EXPLICIT_UPDATE"],
            )
            conn.commit()
        return {"ok": True, "record": updated}
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/records/{record_id}/transition")
def transition_record(record_id: uuid.UUID, body: RecordStateTransition, request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    allowed = {
        ("draft", "activate"): "active", ("active", "pause"): "paused",
        ("paused", "resume"): "active", ("active", "complete"): "completed",
        ("paused", "complete"): "completed", ("draft", "archive"): "archived",
        ("active", "archive"): "archived", ("paused", "archive"): "archived",
        ("completed", "archive"): "archived",
    }
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            _lock_learner_context(cur, tenant_id, email, exclusive=True)
            cur.execute(
                "SELECT status,revision,record_type,payload_json ? 'practice_case_source' AS bound_practice_case "
                "FROM sunday_school_ai_formation_records "
                "WHERE id=%s AND tenant_id=%s AND email=%s AND deleted_at IS NULL FOR UPDATE",
                (str(record_id), tenant_id, email),
            )
            current = cur.fetchone()
            if not current:
                raise HTTPException(status_code=404, detail="AI formation record not found")
            if current["revision"] != body.expected_revision:
                raise HTTPException(status_code=409, detail="Record was updated by another request")
            if current["record_type"] == RecordType.SCENARIO_SESSION and current["bound_practice_case"]:
                raise HTTPException(status_code=409, detail="Bound practice case sessions must use the choices route")
            target = allowed.get((current["status"], body.transition))
            if not target:
                raise HTTPException(status_code=409, detail=f"Illegal transition: {current['status']} -> {body.transition}")
            cur.execute(
                "UPDATE sunday_school_ai_formation_records SET status=%s,revision=revision+1,updated_at=NOW(),"
                "paused_at=CASE WHEN %s='paused' THEN NOW() ELSE paused_at END "
                "WHERE id=%s AND revision=%s RETURNING id,status,revision,updated_at",
                (target, target, str(record_id), body.expected_revision),
            )
            updated = dict(cur.fetchone())
            _write_audit(
                cur, actor_email=email, action=f"record.{body.transition}", resource_type="record",
                resource_id=str(record_id), reason_codes=["USER_EXPLICIT_TRANSITION"],
            )
            conn.commit()
        return {"ok": True, "record": updated}
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.delete("/records/{record_id}")
def delete_record(record_id: uuid.UUID, request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor() as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Record erasure requires an explicit database transaction")
            _owner(cur, email)
            _lock_learner_context(cur, tenant_id, email, exclusive=True)
            cur.execute(
                "UPDATE sunday_school_ai_formation_records SET status='deleted',payload_json='{}'::jsonb,"
                "payload_hash=%s,deleted_at=NOW(),updated_at=NOW(),revision=revision+1 "
                "WHERE id=%s AND tenant_id=%s AND email=%s AND deleted_at IS NULL RETURNING id",
                (hashlib.sha256(b"{}").hexdigest(), str(record_id), tenant_id, email),
            )
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="AI formation record not found")
            _write_audit(
                cur, actor_email=email, action="record.deleted", resource_type="record",
                resource_id=str(record_id), reason_codes=["USER_DATA_RIGHT_EXERCISED"],
            )
            conn.commit()
        return {"ok": True, "status": "deleted"}
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.get("/data-rights/export")
def export_records(request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            cur.execute(
                "SELECT id,batch_id,record_type,schema_name,schema_version,payload_json,status,revision,created_at,updated_at "
                "FROM sunday_school_ai_formation_records WHERE tenant_id=%s AND email=%s AND deleted_at IS NULL "
                "ORDER BY created_at,id",
                (tenant_id, email),
            )
            records = [dict(row) for row in cur.fetchall()]
        return {
            "ok": True, "moduleId": MODULE_MANIFEST["moduleId"], "owner": email,
            "records": records, "excludesOtherPeopleData": True,
        }
    finally:
        _release(conn)


@router.delete("/data-rights/records")
def delete_all_records(request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor() as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Record erasure requires an explicit database transaction")
            _owner(cur, email)
            _lock_learner_context(cur, tenant_id, email, exclusive=True)
            cur.execute(
                "UPDATE sunday_school_ai_formation_records SET status='deleted',payload_json='{}'::jsonb,"
                "payload_hash=%s,deleted_at=NOW(),updated_at=NOW(),revision=revision+1 "
                "WHERE tenant_id=%s AND email=%s AND deleted_at IS NULL",
                (hashlib.sha256(b"{}").hexdigest(), tenant_id, email),
            )
            deleted = cur.rowcount
            _write_audit(
                cur, actor_email=email, action="records.deleted_all", resource_type="record_collection",
                resource_id=MODULE_MANIFEST["moduleId"], reason_codes=["USER_DATA_RIGHT_EXERCISED"],
            )
            conn.commit()
        return {"ok": True, "deletedRecords": deleted, "auditMetadataRetained": True}
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.get("/content")
def approved_content(
    request: Request,
    batch_id: str | None = Query(default=None, pattern=r"^(0[1-9]|1[0-2])$"),
    age_band: str | None = Query(default=None, pattern=r"^(0_6|7_12|13_15|16_18|adult)$"),
) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            context = _saved_learner_context(cur, tenant_id, email, requested_age_band=age_band)
            stored_age_band = context["age_band"] if context else None
            if not stored_age_band:
                return {"ok": True, "content": [], "contextRequired": True}
            cur.execute(
                "SELECT id,batch_id,content_kind,version,content_sha256,authority_level,age_bands_json,content_json,published_at,source_provenance_json "
                + _PUBLICATION_REVIEW_METADATA
                + _RELEASED_PRACTICE_CASE_PEERS
                + "FROM sunday_school_ai_formation_content c "
                "WHERE review_status='approved' AND published_at IS NOT NULL AND retired_at IS NULL "
                "AND (%s IS NULL OR batch_id=%s) ORDER BY batch_id,id,version",
                (sorted(_PRACTICE_CASE_KINDS), batch_id, batch_id),
            )
            items = []
            for raw_row in cur.fetchall():
                row = dict(raw_row)
                provenance = row.pop("source_provenance_json")
                released_peer_versions = row.pop("released_peer_versions")
                if _qualification_blocked(row["id"], provenance):
                    raise HTTPException(status_code=409, detail="Qualification-only content is not available for learners")
                age_bands = row["age_bands_json"]
                if not isinstance(age_bands, list) or any(
                    not isinstance(age, str)
                    or age not in get_args(LearnerContextV1.model_fields["age_band"].annotation)
                    for age in age_bands
                ):
                    raise HTTPException(status_code=409, detail="Published content age metadata requires correction")
                if row["content_sha256"] != sha256_text(canonical_json(row["content_json"])):
                    raise HTTPException(status_code=409, detail="Published content payload integrity requires correction")
                if row["batch_id"] == "10" and row["content_kind"] in _PRACTICE_CASE_KINDS:
                    if not _is_current_released_practice_case(row["version"], released_peer_versions):
                        continue
                    source = row["content_json"]
                    project_practice_case_contract(
                        source,
                        content_id=row["id"],
                        content_version=row["version"],
                        content_sha256=row["content_sha256"],
                    )
                    if not _practice_case_visible_to(source, age_bands, context):
                        continue
                elif stored_age_band not in age_bands:
                    continue
                items.append(row)
            current = _publication_approvals_current(cur, items)
            items = [row for row in items if (row["id"], row["version"]) in current]
            for row in items:
                for field in ("required_reviews_json", "created_by", "has_review_history"):
                    row.pop(field)
        return {"ok": True, "content": items, "contextRequired": False, "ageBand": stored_age_band}
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


_SCENARIO_AUDIENCE = {
    "0_6": "elementary", "7_12": "elementary", "13_15": "younger_teen",
    "16_18": "older_teen", "adult": "adult",
}
_SCENARIO_CHOICES = (
    {"id": "observe", "label": "观察事实"},
    {"id": "pause", "label": "暂停再选择"},
    {"id": "seek_help", "label": "向可信的人求助"},
    {"id": "repair", "label": "进入责任与修复"},
    {"id": "skip", "label": "跳过这个情境"},
    {"id": "complete", "label": "完成并进入复盘"},
)
_SCENARIO_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,99}$")
_CASE_AUTHORITIES = {
    "SCRIPTURE_EXPLICIT",
    "THEOLOGICAL_INFERENCE",
    "PASTORAL_WISDOM",
    "PRODUCT_DEFAULT",
}
_CASE_LEARNING_LEVELS = {"L1", "L2", "L3", "L4", "L5", "L6", "L7"}
_CASE_VARIANTS = {"A", "B", "C"}
_PRACTICE_CASE_KINDS = {"cases", "practice-case"}
_LEGACY_SCENARIO_SEED_KIND = "scenario-runtime-scenarios.seed"
_SCENARIO_CONTENT_KINDS = _PRACTICE_CASE_KINDS | {_LEGACY_SCENARIO_SEED_KIND}
_SCENARIO_UNAVAILABLE = "Scenario is no longer available for this learner"
_PUBLICATION_REVIEW_METADATA = (
    ", c.required_reviews_json, c.created_by, EXISTS ("
    "SELECT 1 FROM sunday_school_ai_formation_content_reviews history "
    "WHERE history.content_id=c.id AND history.content_version=c.version) AS has_review_history "
)
_RELEASED_PRACTICE_CASE_PEERS = (
    ", ARRAY(SELECT peer.version FROM sunday_school_ai_formation_content peer "
    "WHERE c.batch_id='10' AND c.content_kind = ANY(%s) "
    "AND peer.id=c.id AND peer.batch_id=c.batch_id AND peer.version<>c.version "
    "AND (peer.published_at IS NOT NULL OR peer.retired_at IS NOT NULL)) AS released_peer_versions "
)


def _non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _non_empty_str_list(value: Any) -> bool:
    return isinstance(value, list) and len(value) >= 1 and all(_non_empty_str(item) for item in value)


def _practice_case_version_key(value: str) -> tuple[int, int, int]:
    if not _non_empty_str(value) or len(value) > 30:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    match = re.fullmatch(r"([0-9]+)(?:\.([0-9]+)\.([0-9]+))?", value)
    if not match:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    major, minor, patch = match.groups()
    return int(major), int(minor or "0"), int(patch or "0")


def _is_current_released_practice_case(version: str, released_peer_versions: list[str]) -> bool:
    current = _practice_case_version_key(version)
    return all(current > _practice_case_version_key(peer) for peer in released_peer_versions)


def _lock_practice_case_release(cur, content_id: str, *, exclusive: bool) -> None:
    lock_function = (
        "pg_catalog.pg_try_advisory_xact_lock" if exclusive else "pg_catalog.pg_try_advisory_xact_lock_shared"
    )
    cur.execute(
        "SELECT pg_catalog.current_setting('transaction_isolation') AS isolation, "
        + lock_function
        + "(pg_catalog.hashtextextended("
        "pg_catalog.jsonb_build_array('btps:practice-case-publication:v1', "
        "'sunday_school_ai_formation_content'::regclass::oid, %s::text)::text, 0)) AS acquired",
        (content_id,),
    )
    lock = cur.fetchone()
    if lock["isolation"] != "read committed":
        detail = "Practice case publication requires READ COMMITTED isolation" if exclusive else _SCENARIO_UNAVAILABLE
        raise HTTPException(status_code=409, detail=detail)
    if not lock["acquired"]:
        detail = "Practice case publication is being changed" if exclusive else _SCENARIO_UNAVAILABLE
        raise HTTPException(status_code=409, detail=detail)


def _practice_case_release_is_current(cur, content_id: str, version: str) -> bool:
    # READ COMMITTED gives this statement a fresh snapshot after the asset lock is held.
    cur.execute(
        "SELECT c.version "
        + _RELEASED_PRACTICE_CASE_PEERS
        + "FROM sunday_school_ai_formation_content c WHERE c.id=%s AND c.version=%s",
        (sorted(_PRACTICE_CASE_KINDS), content_id, version),
    )
    peers = cur.fetchone()["released_peer_versions"]
    return _is_current_released_practice_case(version, peers)


def _require_practice_case_publication_head(cur, content_id: str, version: str) -> None:
    _lock_practice_case_release(cur, content_id, exclusive=True)
    if not _practice_case_release_is_current(cur, content_id, version):
        raise HTTPException(status_code=409, detail="A newer or equivalent practice case version has already been released")


def _scenario_can_publish_after_review(cur, content_id: str, version: str, content: dict[str, Any]) -> bool:
    try:
        if content["content_kind"] in _PRACTICE_CASE_KINDS:
            _lock_practice_case_release(cur, content_id, exclusive=False)
            if not _practice_case_release_is_current(cur, content_id, version):
                return False
        _require_scenario_publication_identity(cur, content_id, version, content, exclusive=False)
    except HTTPException:
        return False
    return True


def project_practice_case_contract(
    source: Any,
    *,
    content_id: str,
    content_version: str,
    content_sha256: str,
    allow_draft_source: bool = False,
) -> dict[str, Any]:
    if not isinstance(source, dict):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    case_id = source.get("id")
    version = source.get("version")
    if not _non_empty_str(case_id) or type(version) is not int or version < 1:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    if _practice_case_version_key(content_version)[0] != version:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    scenario_id = case_id.strip().lower()
    if not _SCENARIO_ID_RE.fullmatch(scenario_id):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    for field in (
        "title",
        "domain",
        "application_boundary",
        "counterpoint",
        "practice_suggestion",
        "authority",
        "risk_review",
    ):
        if not _non_empty_str(source.get(field)):
            raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    authority = source["authority"]
    if authority not in _CASE_AUTHORITIES:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    for list_field in ("facts", "unknowns", "principle_ids", "evidence_refs", "reflection_questions"):
        if not _non_empty_str_list(source.get(list_field)):
            raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    enrichment_keys = (
        "topic_id",
        "scenario_variant",
        "decision_question",
        "safety_disposition",
        "learning_levels",
        "review_requirements",
    )
    legacy_schema = allow_draft_source and all(k not in source for k in enrichment_keys)
    if not legacy_schema:
        for field in ("topic_id", "scenario_variant", "decision_question", "safety_disposition"):
            if not _non_empty_str(source.get(field)):
                raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        variant = source["scenario_variant"]
        safety_disposition = source["safety_disposition"]
        if variant not in _CASE_VARIANTS:
            raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        for list_field in ("learning_levels", "review_requirements"):
            if not _non_empty_str_list(source.get(list_field)):
                raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        if any(level not in _CASE_LEARNING_LEVELS for level in source["learning_levels"]):
            raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        topic_id: str | None = source["topic_id"]
        decision_prompt = source["decision_question"]
        learning_levels = list(source["learning_levels"])
    else:
        variant = None
        topic_id = None
        decision_prompt = source["reflection_questions"][0]
        learning_levels = []
        safety_disposition = "LEGACY_SUPERSEDED_NO_LEARNER_RELEASE"
    if not allow_draft_source and (
        source.get("publication_allowed") is not True
        or source.get("review_status") != "APPROVED"
        or safety_disposition != "LEARNER_SAFE_BOUNDED_PRACTICE"
    ):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    options = source.get("options")
    if not isinstance(options, list) or len(options) < 1:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    seen_option_ids: set[str] = set()
    normalized_options: list[dict[str, str]] = []
    for option in options:
        if not isinstance(option, dict):
            raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        for opt_field in ("id", "action", "condition", "uncertainty"):
            if not _non_empty_str(option.get(opt_field)):
                raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        oid = option["id"].strip()
        if oid in seen_option_ids:
            raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        seen_option_ids.add(oid)
        normalized_options.append(
            {
                "id": oid,
                "action": option["action"],
                "condition": option["condition"],
                "uncertainty": option["uncertainty"],
            }
        )
    if "audience" in source and not _non_empty_str_list(source.get("audience")):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    facts = list(source["facts"])
    unknowns = list(source["unknowns"])
    return {
        "id": scenario_id,
        "title": source["title"],
        "trigger": f"{facts[0]} — {decision_prompt}",
        "formationTension": f"[{authority}] 边界：{source['application_boundary']}｜待核实：{unknowns[0]}",
        "safeOutcomes": [opt["action"] for opt in normalized_options],
        "contentId": content_id,
        "contentVersion": content_version,
        "contentSha256": content_sha256,
        "caseContract": {
            "caseId": case_id,
            "legacySchema": legacy_schema,
            "topicId": topic_id,
            "domain": source["domain"],
            "scenarioVariant": variant,
            "authority": authority,
            "principleIds": list(source["principle_ids"]),
            "evidenceRefs": list(source["evidence_refs"]),
            "learningLevels": learning_levels,
            "facts": facts,
            "unknowns": unknowns,
            "applicationBoundary": source["application_boundary"],
            "counterpoint": source["counterpoint"],
            "options": normalized_options,
            "reflectionQuestions": list(source["reflection_questions"]),
            "practiceSuggestion": source["practice_suggestion"],
            "riskReview": source["risk_review"],
            "safetyDisposition": safety_disposition,
        },
    }


def _practice_case_visible_to(source: dict[str, Any], age_bands: list[str], context: dict[str, str]) -> bool:
    return _scenario_visible_to(age_bands, source.get("audience"), context)


def _scenario_visible_to(age_bands: list[str], audience: list[str] | None, context: dict[str, str]) -> bool:
    age_band = context["age_band"]
    if age_band not in age_bands:
        return False
    audiences = {_SCENARIO_AUDIENCE[age_band], context.get("role", "learner")}
    return audience is None or not audiences.isdisjoint(audience)


def _case_publication_allowed(content: dict[str, Any], content_id: str, version: str) -> bool:
    if content["batch_id"] != "10" or content["content_kind"] not in _PRACTICE_CASE_KINDS:
        return True
    payload = content["content_json"]
    digest = content["content_sha256"]
    if sha256_text(canonical_json(payload)) != digest:
        return False
    try:
        project_practice_case_contract(
            payload, content_id=content_id, content_version=version, content_sha256=digest,
        )
    except HTTPException:
        return False
    return True


_ScenarioOffer = tuple[dict[str, Any], list[str], list[str] | None]


def _scenario_age_bands(row: dict[str, Any]) -> list[str]:
    age_bands = row["age_bands_json"]
    if not isinstance(age_bands, list) or any(
        not isinstance(age, str) or age not in _SCENARIO_AUDIENCE for age in age_bands
    ):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    return age_bands


def _scenario_offers(row: dict[str, Any], age_bands: list[str]) -> list[_ScenarioOffer]:
    source = row["content_json"]
    if row["content_sha256"] != sha256_text(canonical_json(source)):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    if row["content_kind"] in _PRACTICE_CASE_KINDS:
        projected = project_practice_case_contract(
            source,
            content_id=row["id"],
            content_version=row["version"],
            content_sha256=row["content_sha256"],
        )
        return [(projected, age_bands, source.get("audience"))]
    if not isinstance(source, dict) or not isinstance(source.get("scenarios"), list):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    results: list[_ScenarioOffer] = []
    for scenario in source["scenarios"]:
        if not isinstance(scenario, dict):
            raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        for field in ("id", "title", "trigger", "formation_tension"):
            if not isinstance(scenario.get(field), str):
                raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        for field in ("audience", "safe_outcomes"):
            values = scenario.get(field)
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        results.append(({
            "id": scenario["id"], "title": scenario["title"], "trigger": scenario["trigger"],
            "formationTension": scenario["formation_tension"], "safeOutcomes": scenario["safe_outcomes"],
            "contentId": row["id"], "contentVersion": row["version"], "contentSha256": row["content_sha256"],
        }, age_bands, scenario["audience"]))
    return results


def _released_scenario_offers(
    cur, *, replacing: tuple[str, str, str] | None = None, learner_context: dict[str, str] | None = None,
) -> list[_ScenarioOffer]:
    cur.execute(
        "SELECT id,batch_id,content_kind,version,content_sha256,content_json,age_bands_json,source_provenance_json "
        + _PUBLICATION_REVIEW_METADATA
        + _RELEASED_PRACTICE_CASE_PEERS
        + "FROM sunday_school_ai_formation_content c "
        "WHERE batch_id='10' AND content_kind = ANY(%s) "
        "AND review_status='approved' AND published_at IS NOT NULL AND retired_at IS NULL "
        "ORDER BY published_at DESC,version DESC",
        (sorted(_PRACTICE_CASE_KINDS), sorted(_SCENARIO_CONTENT_KINDS)),
    )
    results: list[_ScenarioOffer] = []
    visible_rows: list[dict[str, Any]] = []
    for row in cur.fetchall():
        practice_case = row["content_kind"] in _PRACTICE_CASE_KINDS
        if replacing and row["id"] == replacing[0] and (
            row["version"] == replacing[1] or (practice_case and replacing[2] in _PRACTICE_CASE_KINDS)
        ):
            continue
        if _qualification_blocked(row["id"], row["source_provenance_json"]):
            raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
        age_bands = _scenario_age_bands(row)
        if practice_case and not _is_current_released_practice_case(row["version"], row["released_peer_versions"]):
            continue
        offers = _scenario_offers(row, age_bands)
        if learner_context is not None:
            offers = [entry for entry in offers if _scenario_visible_to(entry[1], entry[2], learner_context)]
            if offers:
                visible_rows.append(row)
        results.extend(offers)
    if learner_context is None:
        return results
    current = _publication_approvals_current(cur, visible_rows)
    return [entry for entry in results if (entry[0]["contentId"], entry[0]["contentVersion"]) in current]


def _lock_scenario_release_ids(cur, scenario_ids: list[str], *, exclusive: bool) -> None:
    lock_function = (
        "pg_catalog.pg_try_advisory_xact_lock" if exclusive else "pg_catalog.pg_try_advisory_xact_lock_shared"
    )
    cur.execute(
        "SELECT pg_catalog.current_setting('transaction_isolation') AS isolation, "
        "pg_catalog.bool_and(" + lock_function + "(pg_catalog.hashtextextended("
        "pg_catalog.jsonb_build_array('btps:scenario-identity-publication:v1', "
        "'sunday_school_ai_formation_content'::regclass::oid, scenario_id)::text, 0))) AS acquired "
        "FROM pg_catalog.unnest(%s::text[]) AS ids(scenario_id)",
        (scenario_ids,),
    )
    lock = cur.fetchone()
    if lock["isolation"] != "read committed":
        raise HTTPException(status_code=409, detail="Scenario identity publication requires READ COMMITTED isolation")
    if not lock["acquired"]:
        raise HTTPException(status_code=409, detail="Scenario identity publication is being changed")


def _require_scenario_publication_identity(
    cur, content_id: str, version: str, content: dict[str, Any], *, exclusive: bool,
) -> None:
    candidate = dict(content, id=content_id, version=version)
    proposed = _scenario_offers(candidate, _scenario_age_bands(candidate))
    scenario_ids = {item["id"] for item, _, _ in proposed}
    if not scenario_ids:
        return
    _lock_scenario_release_ids(cur, sorted(scenario_ids), exclusive=exclusive)
    # Read committed peers in a new statement once competing releases are fenced.
    peers = [
        (item, ages, audience)
        for item, ages, audience in _released_scenario_offers(cur, replacing=(content_id, version, content["content_kind"]))
        if item["id"] in scenario_ids
    ]
    for age in _SCENARIO_AUDIENCE:
        for role in get_args(LearnerContextV1.model_fields["role"].annotation):
            context = {"age_band": age, "role": role}
            visible = [
                item["id"] for item, ages, audience in proposed
                if _scenario_visible_to(ages, audience, context)
            ]
            visible_ids = set(visible)
            if len(visible_ids) != len(visible) or any(
                item["id"] in visible_ids and _scenario_visible_to(ages, audience, context)
                for item, ages, audience in peers
            ):
                raise HTTPException(status_code=409, detail="Scenario identity overlaps an existing learner publication")


def _approved_scenarios(cur, context: dict[str, str]) -> list[dict[str, Any]]:
    results = [item for item, _, _ in _released_scenario_offers(cur, learner_context=context)]
    if len({item["id"] for item in results}) != len(results):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    return results


def _practice_case_source(scenario: dict[str, Any]) -> dict[str, str] | None:
    if "caseContract" not in scenario:
        return None
    return {"content_id": scenario["contentId"], "content_sha256": scenario["contentSha256"]}


def _lock_scenario_publication(cur, scenario: dict[str, Any]) -> datetime:
    practice_case = "caseContract" in scenario
    content_kinds = sorted(_PRACTICE_CASE_KINDS) if practice_case else [_LEGACY_SCENARIO_SEED_KIND]
    if practice_case:
        _lock_practice_case_release(cur, scenario["contentId"], exclusive=False)
    try:
        cur.execute(
            "SELECT published_at,content_json,version "
            + _RELEASED_PRACTICE_CASE_PEERS
            + "FROM sunday_school_ai_formation_content c "
            "WHERE id=%s AND version=%s AND content_sha256=%s AND batch_id='10' "
            "AND content_kind = ANY(%s) AND review_status='approved' "
            "AND published_at IS NOT NULL AND retired_at IS NULL FOR SHARE OF c NOWAIT",
            (sorted(_PRACTICE_CASE_KINDS), scenario["contentId"], scenario["contentVersion"],
             scenario["contentSha256"], content_kinds),
        )
    except LockNotAvailable as conflict:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE) from conflict
    latest = cur.fetchone()
    if not latest or sha256_text(canonical_json(latest["content_json"])) != scenario["contentSha256"]:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    if practice_case and not _is_current_released_practice_case(latest["version"], latest["released_peer_versions"]):
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    return latest["published_at"]


def _scenario_start_replay(
    existing: dict[str, Any] | None, *, payload_hash: str, published_at: datetime,
) -> dict[str, Any] | None:
    replay = _idempotent_replay(existing, payload_hash=payload_hash, record_type="scenario_session")
    if replay and replay["created_at"] < published_at:
        raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
    return replay


@router.get("/scenarios")
def list_scenarios(request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            context = _saved_learner_context(cur, tenant_id, email)
            if not context:
                return {"ok": True, "scenarios": [], "contextRequired": True}
            return {"ok": True, "scenarios": _approved_scenarios(cur, context), "contextRequired": False}
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/scenarios/sessions", status_code=201)
def start_scenario_session(body: ScenarioStartRequest, request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            context = _saved_learner_context(cur, tenant_id, email)
            if not context:
                raise HTTPException(status_code=409, detail="Saved learner context is required before scenarios")
            scenario = next((item for item in _approved_scenarios(cur, context) if item["id"] == body.scenario_id), None)
            if not scenario:
                raise HTTPException(status_code=404, detail="Approved age-appropriate scenario not found")
            published_at = _lock_scenario_publication(cur, scenario)
            opening: dict[str, Any] = {
                "scenario_id": scenario["id"],
                "scenario_version": scenario["contentVersion"],
                "current_node_id": "opening",
                "status": "active",
            }
            source = _practice_case_source(scenario)
            if source is not None:
                opening["practice_case_source"] = source
            model = PracticeCaseSessionV1 if source is not None else ScenarioSessionV1
            payload = model.model_validate(opening).model_dump(mode="json")
            canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            lookup_sql = (
                "SELECT id,record_type,payload_json,payload_hash,status,revision,created_at "
                "FROM sunday_school_ai_formation_records WHERE tenant_id=%s AND email=%s "
                "AND idempotency_key=%s AND deleted_at IS NULL"
            )
            lookup_params = (tenant_id, email, body.idempotency_key)
            cur.execute(lookup_sql, lookup_params)
            replay = _scenario_start_replay(cur.fetchone(), payload_hash=payload_hash, published_at=published_at)
            if replay:
                conn.commit()
                return {"ok": True, "session": replay, "scenario": scenario, "choices": _SCENARIO_CHOICES, "idempotentReplay": True}
            session_id = str(uuid.uuid4())
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_records"
                "(id,tenant_id,email,batch_id,record_type,schema_version,payload_json,payload_hash,status,revision,"
                "idempotency_key,retention_until,created_at,updated_at) "
                "VALUES(%s,%s,%s,'10','scenario_session','1.0.0',%s,%s,'active',1,%s,NOW()+(%s * INTERVAL '1 day'),"
                "statement_timestamp(),statement_timestamp()) "
                "ON CONFLICT (tenant_id,email,idempotency_key) DO NOTHING "
                "RETURNING id,payload_json,status,revision,created_at,retention_until",
                (session_id, tenant_id, email, Json(payload), payload_hash, body.idempotency_key, body.retention_days),
            )
            inserted = cur.fetchone()
            if inserted is None:
                cur.execute(lookup_sql, lookup_params)
                replay = _scenario_start_replay(cur.fetchone(), payload_hash=payload_hash, published_at=published_at)
                if replay is None:
                    raise HTTPException(status_code=409, detail="Idempotency key is unavailable")
                conn.commit()
                return {"ok": True, "session": replay, "scenario": scenario, "choices": _SCENARIO_CHOICES, "idempotentReplay": True}
            session = dict(inserted)
            _write_audit(
                cur, actor_email=email, action="scenario.started", resource_type="scenario_session",
                resource_id=session_id, reason_codes=["APPROVED_VERSION_PINNED"],
            )
            conn.commit()
        return {"ok": True, "session": session, "scenario": scenario, "choices": _SCENARIO_CHOICES, "idempotentReplay": False}
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/scenarios/sessions/{session_id}/choices")
def choose_scenario_path(session_id: uuid.UUID, body: ScenarioChoiceRequest, request: Request) -> dict[str, Any]:
    _require_enabled()
    user = _user(request)
    tenant_id, email = _identity(user["email"])
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _owner(cur, email)
            _lock_learner_context(cur, tenant_id, email, exclusive=False)
            cur.execute(
                "SELECT payload_json,status,revision,batch_id,created_at FROM sunday_school_ai_formation_records "
                "WHERE id=%s AND tenant_id=%s AND email=%s AND record_type='scenario_session' "
                "AND deleted_at IS NULL FOR UPDATE",
                (str(session_id), tenant_id, email),
            )
            current = cur.fetchone()
            if not current:
                raise HTTPException(status_code=404, detail="Scenario session not found")
            if current["revision"] != body.expected_revision:
                raise HTTPException(status_code=409, detail="Scenario session was updated by another request")
            if current["status"] != "active":
                raise HTTPException(status_code=409, detail="Scenario session is not active")
            if not isinstance(current["payload_json"], dict):
                raise HTTPException(status_code=409, detail="Stored scenario history cannot accept this choice")
            payload = dict(current["payload_json"])
            history = payload.get("choice_ids", [])
            if not isinstance(history, list):
                raise HTTPException(status_code=409, detail="Stored scenario history cannot accept this choice")
            choices = [*history, body.choice]
            payload["choice_ids"] = choices
            payload["current_node_id"] = body.choice
            status = "active"
            if body.choice in {"skip", "complete"}:
                status = "completed"
                payload["status"] = "completed"
            elif body.choice == "safety_interrupt":
                status = "paused"
                payload["status"] = "safety_interrupted"
            try:
                model = PracticeCaseSessionV1 if "practice_case_source" in payload else ScenarioSessionV1
                normalized = model.model_validate(payload).model_dump(mode="json")
            except ValidationError as invalid:
                raise HTTPException(status_code=409, detail="Stored scenario history cannot accept this choice") from invalid
            if current["batch_id"] == "10" and body.choice not in {"skip", "safety_interrupt"}:
                context = _saved_learner_context(cur, tenant_id, email)
                if context is None:
                    raise HTTPException(status_code=409, detail="Saved learner context is required before scenarios")
                source = normalized.get("practice_case_source")
                try:
                    eligible = next((
                        item for item in _approved_scenarios(cur, context)
                        if item["id"] == normalized["scenario_id"]
                        and item["contentVersion"] == normalized["scenario_version"]
                        and _practice_case_source(item) == source
                    ), None)
                except (AttributeError, KeyError, TypeError, ValueError) as invalid_source:
                    raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE) from invalid_source
                if eligible is None:
                    raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
                published_at = _lock_scenario_publication(cur, eligible)
                if current["created_at"] < published_at:
                    raise HTTPException(status_code=409, detail=_SCENARIO_UNAVAILABLE)
            canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            cur.execute(
                "UPDATE sunday_school_ai_formation_records SET payload_json=%s,payload_hash=%s,status=%s,"
                "revision=revision+1,updated_at=NOW() WHERE id=%s AND revision=%s "
                "RETURNING id,payload_json,status,revision,updated_at",
                (
                    Json(normalized), hashlib.sha256(canonical.encode("utf-8")).hexdigest(), status,
                    str(session_id), body.expected_revision,
                ),
            )
            session = dict(cur.fetchone())
            _write_audit(
                cur, actor_email=email, action=f"scenario.{body.choice}", resource_type="scenario_session",
                resource_id=str(session_id), reason_codes=["BOUNDED_CHOICE_NO_FREE_TEXT"],
            )
            conn.commit()
        return {"ok": True, "session": session, "rawFreeTextPersisted": False, "personalityProfileGenerated": False}
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.get("/content/review-queue")
def content_review_queue(request: Request, batch_id: str | None = None) -> dict[str, Any]:
    user = _user(request)
    conn = _connection()
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            _require_current_admin(cur, user["email"])
            cur.execute(
                "SELECT id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
                "required_reviews_json,age_bands_json,source_provenance_json,created_by,updated_at,published_at,retired_at "
                "FROM sunday_school_ai_formation_content WHERE (%s IS NULL OR batch_id=%s) "
                "ORDER BY batch_id,id,version",
                (batch_id, batch_id),
            )
            items = [dict(row) for row in cur.fetchall()]
        return {"ok": True, "content": items}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Reviewer authority is being changed") from conflict
    finally:
        _release(conn)


@router.get("/content/{content_id}/versions/{version}")
def content_version_detail(content_id: str, version: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    conn = _connection()
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            _require_current_admin(cur, user["email"])
            cur.execute(
                "SELECT id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
                "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by,"
                "created_at,updated_at,published_at,retired_at "
                "FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s",
                (content_id, version),
            )
            content = cur.fetchone()
            if not content:
                raise HTTPException(status_code=404, detail="Content version not found")
            if sha256_text(canonical_json(content["content_json"])) != content["content_sha256"]:
                raise HTTPException(status_code=409, detail="Stored content payload integrity requires correction")
            if _review_has_event_seq(cur):
                cur.execute(
                    "SELECT id,reviewer_email,reviewer_role,decision,content_sha256,reason_codes_json,note,created_at,event_seq "
                    "FROM sunday_school_ai_formation_content_reviews WHERE content_id=%s AND content_version=%s "
                    "ORDER BY (event_seq IS NOT NULL) DESC,event_seq DESC,created_at DESC,id DESC",
                    (content_id, version),
                )
            else:
                cur.execute(
                    "SELECT id,reviewer_email,reviewer_role,decision,content_sha256,reason_codes_json,note,created_at "
                    "FROM sunday_school_ai_formation_content_reviews WHERE content_id=%s AND content_version=%s "
                    "ORDER BY created_at DESC,id DESC",
                    (content_id, version),
                )
            reviews = [dict(row) for row in cur.fetchall()]
            required_roles = _validated_required_roles(content["required_reviews_json"])
            latest, ambiguous_roles = _latest_reviews_state(cur, content_id, version, content["content_sha256"])
            approved_roles = set(_effective_approvals(cur, latest, set(required_roles), content["created_by"]))
            review_summary: dict[str, Any] = {
                "approvedRoles": sorted(approved_roles),
                "pendingRoles": [role for role in required_roles if role not in approved_roles],
                "requiredAttestations": {
                    role: REQUIRED_REVIEW_ATTESTATIONS[role] for role in required_roles
                },
            }
            if ambiguous_roles:
                review_summary["ambiguousRoles"] = sorted(ambiguous_roles)
        return {
            "ok": True,
            "content": dict(content),
            "reviews": reviews,
            "reviewSummary": review_summary,
        }
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Reviewer authority is being changed") from conflict
    finally:
        _release(conn)


def _qualification_blocked(content_id: str, provenance: Any) -> bool:
    if content_id.strip().casefold().startswith("btps-kae.") or not isinstance(provenance, list):
        return True
    for item in provenance:
        if not isinstance(item, dict):
            return True
        if "qualification_only" in item and item["qualification_only"] is not False:
            return True
        if "publication_allowed" in item and item["publication_allowed"] is not True:
            return True
    return False


def _validated_required_roles(stored_roles: Any) -> list[str]:
    if (
        not isinstance(stored_roles, list)
        or any(
            not isinstance(role, str)
            or role not in _REVIEW_AUTHORITY_ENV
            or role not in REQUIRED_REVIEW_ATTESTATIONS
            for role in stored_roles
        )
        or len(stored_roles) != len(set(stored_roles))
    ):
        raise HTTPException(
            status_code=409,
            detail="Stored required reviews do not satisfy the canonical batch policy",
        )
    return list(stored_roles)


def _review_epochs_enabled(cur: RealDictCursor) -> bool:
    """Only a wholly pre-0254 installation may use unversioned approvals."""
    cur.execute(
        """
        WITH expected(rel, trigger_name, handler) AS (VALUES
            ('users','btps_r1_rotate_user_epoch','btps_r1_user_epoch'),
            ('users','btps_r1_alias_epoch','btps_r1_invalidate_reviewer'),
            ('user_roles','btps_r1_role_epoch','btps_r1_invalidate_reviewer'),
            ('account_deletion_requests','btps_r1_deletion_epoch','btps_r1_invalidate_reviewer'),
            ('sunday_school_ai_formation_content_reviews','btps_r1_review_stamp_epoch','btps_r1_stamp_review_epoch'),
            ('sunday_school_ai_formation_content_reviews','btps_r1_review_assign_order','btps_r1_review_assign_order'),
            ('sunday_school_ai_formation_content_reviews','btps_r1_review_immutable_event','btps_r1_review_immutable_event')
        ), installed AS (
            SELECT t.tgname, t.tgenabled IN ('O','A') AND NOT t.tgisinternal
                   AND p.proname = e.handler AND p.pronamespace = c.relnamespace
                   AND NOT p.prosecdef AS valid
            FROM expected e
            JOIN pg_catalog.pg_class c ON c.oid = pg_catalog.to_regclass(e.rel)
            JOIN pg_catalog.pg_trigger t ON t.tgrelid = c.oid AND t.tgname = e.trigger_name
            JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
        )
        SELECT count(*) AS present,
               count(*) FILTER (WHERE atttypid = 'uuid'::regtype AND NOT atthasdef AND NOT attnotnull) AS valid,
               (SELECT count(*) FROM installed WHERE valid) AS enabled,
               (SELECT count(*) FROM installed WHERE tgname LIKE '%epoch') AS epoch_triggers
          FROM pg_catalog.pg_attribute
         WHERE NOT attisdropped AND (
             (attrelid = pg_catalog.to_regclass('users') AND attname = 'btps_reviewer_epoch')
             OR (attrelid = pg_catalog.to_regclass('sunday_school_ai_formation_content_reviews')
                 AND attname IN ('reviewer_epoch','reviewer_policy_revision')))
        """
    )
    schema = cur.fetchone()
    if schema["valid"] == 3 and schema["enabled"] == 7:
        return True
    configured = any(name + "_REVISION" in os.environ for name in _REVIEW_AUTHORITY_ENV.values())
    if schema["present"] or schema["epoch_triggers"] or configured or _state["require_shared_policy"]:
        raise HTTPException(status_code=409, detail="Reviewer authority schema requires reconciliation")
    return False


def _review_policy_revision(role: str) -> str | None:
    """Operator-owned, non-reusable generation of this named reviewer allowlist."""
    raw = os.getenv(_REVIEW_AUTHORITY_ENV[role] + "_REVISION", "")
    try:
        revision = uuid.UUID(raw)
    except ValueError:
        return None
    return raw if revision.int and str(revision) == raw else None


def _current_reviewer_policy(
    cur: RealDictCursor, *, acting_role: str | None = None,
) -> dict[str, str]:
    """Intersect this worker's configured generations with the shared transaction view."""
    local = {
        role: revision for role in _REVIEW_AUTHORITY_ENV
        if (revision := _review_policy_revision(role)) is not None
    }
    unavailable = "Reviewer policy requires reconciliation"
    if cur.connection.autocommit:
        raise HTTPException(status_code=409, detail=unavailable)
    # Hosted decisions always need the independent registry. Older standalone
    # routers have no shared policy, but cannot ignore an installed registry.
    if not _state["require_shared_policy"]:
        cur.execute(
            "SELECT pg_catalog.to_regnamespace('btps_authority') IS NOT NULL OR EXISTS ("
            "SELECT FROM pg_catalog.pg_trigger WHERE tgname='btps_r1_shared_revision' "
            "AND tgrelid=pg_catalog.to_regclass('sunday_school_ai_formation_content_reviews')) AS installed"
        )
        if not cur.fetchone()["installed"]:
            return local
    try:
        cur.execute(
            """
            WITH expected(rel, trigger_name, handler, kind) AS (VALUES
                ('public.sunday_school_ai_formation_content_reviews',
                 'btps_r1_shared_revision','require_current_vote',7),
                ('btps_authority.reviewer_history','record_policy_rotation','record_rotation',7),
                ('btps_authority.reviewer_history','preserve_policy_history','record_rotation',58)
            )
            SELECT count(*) = 3
               AND pg_catalog.to_regclass('sunday_school_ai_formation_content_reviews')
                   = pg_catalog.to_regclass('public.sunday_school_ai_formation_content_reviews')
               AND EXISTS (
                   SELECT FROM pg_catalog.pg_proc p
                    WHERE p.oid=pg_catalog.to_regprocedure('btps_authority.current_revisions()')
                      AND p.provolatile='v' AND NOT p.prosecdef AND p.proretset
               ) AS ready
              FROM expected e
              JOIN pg_catalog.pg_trigger t ON t.tgrelid=pg_catalog.to_regclass(e.rel)
                   AND t.tgname=e.trigger_name AND t.tgtype=e.kind
                   AND NOT t.tgisinternal AND t.tgenabled IN ('O','A')
              JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid AND p.proname=e.handler
                   AND p.pronamespace=pg_catalog.to_regnamespace('btps_authority') AND NOT p.prosecdef
            """
        )
        if not cur.fetchone()["ready"]:
            raise HTTPException(status_code=409, detail=unavailable)
        # The invoker function owns the shared advisory lock through commit.
        cur.execute("SELECT role_name,generation::text AS revision FROM btps_authority.current_revisions()")
        rows = cur.fetchall()
    except (LockNotAvailable, psycopg2.errors.InsufficientPrivilege,
            psycopg2.errors.InvalidSchemaName, psycopg2.errors.UndefinedTable,
            psycopg2.errors.UndefinedFunction, psycopg2.errors.ObjectNotInPrerequisiteState) as exc:
        raise HTTPException(status_code=409, detail=unavailable) from exc
    active = {row["role_name"]: row["revision"] for row in rows}
    if len(active) != len(rows) or not active.keys() <= _REVIEW_AUTHORITY_ENV.keys():
        raise HTTPException(status_code=409, detail=unavailable)
    current = {role: value for role, value in local.items() if active.get(role) == value}
    if acting_role is not None and acting_role not in current:
        raise HTTPException(status_code=409, detail="Current reviewer policy revision required")
    return current


def _review_epoch_current(
    cur: RealDictCursor, row: dict[str, Any], locked_epochs: dict[str, str | None],
    *, policy: dict[str, str] | None = None,
) -> bool:
    if row.get("epoch_required") is False:
        return not _state["require_shared_policy"]
    if row.get("epoch_required") is not True:
        return False
    if policy is None:
        policy = _current_reviewer_policy(cur)
    revision = policy.get(row["reviewer_role"])
    if not revision or str(row["reviewer_policy_revision"]) != revision or row["reviewer_epoch"] is None:
        return False
    email = row["reviewer_email"].strip()
    if email not in locked_epochs:
        # Re-read after the current-admin check acquired the user/role locks.
        # A join before the lock could pair an old vote with a reinstated user.
        cur.execute(
            "SELECT coalesce(btps_reviewer_epoch,'00000000-0000-0000-0000-000000000000'::uuid)::text AS epoch "
            "FROM users WHERE lower(email)=lower(%s) ORDER BY email LIMIT 2 FOR SHARE NOWAIT",
            (email,),
        )
        accounts = cur.fetchall()
        locked_epochs[email] = accounts[0]["epoch"] if len(accounts) == 1 else None
    return locked_epochs[email] == str(row["reviewer_epoch"])


def _effective_approvals(
    cur: RealDictCursor, reviews: list[dict[str, Any]], required: set[str], author: Any,
    *, check_admin: Callable[..., bool] | None = None, locked_epochs: dict[str, str | None] | None = None,
    policy: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    checker = check_admin if check_admin is not None else _state.get("is_admin")
    if policy is None and any(row.get("epoch_required") is True for row in reviews):
        policy = _current_reviewer_policy(cur)
    if locked_epochs is None:
        locked_epochs = {}
    normalized_author = author.strip().casefold() if isinstance(author, str) else ""
    candidate_approvals: dict[str, dict[str, Any]] = {}
    for row in reviews:
        role = row.get("reviewer_role")
        email = row.get("reviewer_email")
        reasons = row.get("reason_codes_json")
        if (
            row.get("decision") == "approve"
            and isinstance(role, str)
            and role in required
            and role in _REVIEW_AUTHORITY_ENV
            and role in REQUIRED_REVIEW_ATTESTATIONS
            and isinstance(email, str)
            and bool(email.strip())
            and email.strip().casefold() != normalized_author
            and isinstance(reasons, list)
            and all(isinstance(code, str) for code in reasons)
            and set(REQUIRED_REVIEW_ATTESTATIONS[role]).issubset(reasons)
            and _authorized_email(email, _REVIEW_AUTHORITY_ENV[role])
            and bool(checker)
            and checker(email.strip(), cursor=cur)
            and _review_epoch_current(cur, row, locked_epochs, policy=policy)
        ):
            candidate_approvals[role] = row
    email_counts: dict[str, int] = {}
    for row in candidate_approvals.values():
        norm = row["reviewer_email"].strip().casefold()
        email_counts[norm] = email_counts.get(norm, 0) + 1
    return {
        role: row
        for role, row in candidate_approvals.items()
        if email_counts[row["reviewer_email"].strip().casefold()] == 1
    }


def _review_has_event_seq(cur) -> bool:
    cur.execute(
        "SELECT EXISTS ("
        "SELECT 1 FROM pg_catalog.pg_attribute "
        "WHERE attrelid = pg_catalog.to_regclass('sunday_school_ai_formation_content_reviews') "
        "AND attname = 'event_seq' AND NOT attisdropped"
        ")"
    )
    row = cur.fetchone()
    return bool(row["exists"] if isinstance(row, dict) else row[0])


def _latest_reviews_state(
    cur, content_id: str, version: str, content_sha256: str
) -> tuple[list[dict[str, Any]], set[str]]:
    epochs = _review_epochs_enabled(cur)
    if _review_has_event_seq(cur):
        extra = ",true AS epoch_required,reviewer_epoch,reviewer_policy_revision" if epochs else ",false AS epoch_required"
        cur.execute(
            "SELECT id,reviewer_role,reviewer_email,decision,content_sha256,created_at,reason_codes_json,event_seq"
            + extra + " "
            "FROM sunday_school_ai_formation_content_reviews "
            "WHERE content_id=%s AND content_version=%s AND content_sha256=%s "
            "ORDER BY reviewer_role,(event_seq IS NOT NULL) DESC,event_seq DESC,created_at DESC,id DESC",
            (content_id, version, content_sha256),
        )
    elif epochs:
        raise HTTPException(status_code=409, detail="Review event ordering requires reconciliation")
    else:
        cur.execute(
            "SELECT id,reviewer_role,reviewer_email,decision,content_sha256,created_at,reason_codes_json,"
            "false AS epoch_required "
            "FROM sunday_school_ai_formation_content_reviews "
            "WHERE content_id=%s AND content_version=%s AND content_sha256=%s "
            "ORDER BY reviewer_role,created_at DESC,id DESC",
            (content_id, version, content_sha256),
        )
    return _latest_review_decisions(cur.fetchall())


def _latest_review_decisions(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], set[str]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for raw in rows:
        row = dict(raw)
        grouped.setdefault(str(row["reviewer_role"]), []).append(row)
    latest: list[dict[str, Any]] = []
    ambiguous_roles: set[str] = set()
    for role, role_rows in grouped.items():
        top = role_rows[0]
        top_seq = top.get("event_seq")
        if top_seq is not None:
            if sum(1 for item in role_rows if item.get("event_seq") == top_seq) > 1:
                ambiguous_roles.add(role)
            else:
                latest.append(top)
        else:
            tied_nulls = [
                item
                for item in role_rows
                if item.get("event_seq") is None and item["created_at"] == top["created_at"]
            ]
            if len(tied_nulls) > 1:
                ambiguous_roles.add(role)
            else:
                latest.append(top)
    return latest, ambiguous_roles


def _publication_approvals_current(cur, rows: list[dict[str, Any]]) -> set[tuple[str, str]]:
    # Releases without a review ledger retain the pre-governance import behavior.
    allowed = {(row["id"], row["version"]) for row in rows if not row["has_review_history"]}
    governed = [row for row in rows if row["has_review_history"]]
    if not governed:
        return allowed

    has_sequence = _review_has_event_seq(cur)
    sequence = "r.event_seq" if has_sequence else "NULL::bigint AS event_seq"
    policy = None
    if _review_epochs_enabled(cur):
        policy = _current_reviewer_policy(cur)
        if not has_sequence:
            raise HTTPException(status_code=409, detail="Review event ordering requires reconciliation")
        sequence += ",true AS epoch_required,r.reviewer_epoch,r.reviewer_policy_revision"
    else:
        sequence += ",false AS epoch_required"
    cur.execute(
        "SELECT r.content_id,r.content_version,r.id,r.reviewer_role,r.reviewer_email,r.decision,"
        "r.created_at,r.reason_codes_json," + sequence + " "
        "FROM unnest(%s::text[],%s::text[],%s::text[]) AS target(content_id,version,digest) "
        "JOIN sunday_school_ai_formation_content_reviews r ON r.content_id=target.content_id "
        "AND r.content_version=target.version AND r.content_sha256=target.digest "
        "ORDER BY r.content_id,r.content_version,r.reviewer_role,event_seq DESC NULLS LAST,r.created_at DESC,r.id DESC",
        ([row["id"] for row in governed], [row["version"] for row in governed], [row["content_sha256"] for row in governed]),
    )
    reviews_by_version: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for review in cur.fetchall():
        key = (review["content_id"], review["content_version"])
        reviews_by_version.setdefault(key, []).append(review)

    authority_by_email: dict[str, bool] = {}
    locked_epochs: dict[str, str | None] = {}
    checker = _state.get("is_admin")

    def current_admin(email: str, *, cursor: RealDictCursor) -> bool:
        if email not in authority_by_email:
            try:
                authority_by_email[email] = bool(checker and checker(email, cursor=cursor))
            except LockNotAvailable as conflict:
                raise HTTPException(status_code=409, detail="Reviewer authority is being changed") from conflict
        return authority_by_email[email]

    for row in governed:
        key = (row["id"], row["version"])
        try:
            required = set(_validated_required_roles(row["required_reviews_json"]))
        except HTTPException:
            continue
        if not set(required_reviews(row["batch_id"])).issubset(required):
            continue
        latest, ambiguous = _latest_review_decisions(reviews_by_version.get(key, []))
        if ambiguous or any(review["decision"] in {"reject", "request_changes"} for review in latest):
            continue
        approvals = _effective_approvals(
            cur, latest, required, row["created_by"], check_admin=current_admin,
            locked_epochs=locked_epochs, policy=policy,
        )
        if required.issubset(approvals):
            allowed.add(key)
    return allowed


def _latest_reviews(cur, content_id: str, version: str, content_sha256: str) -> list[dict[str, Any]]:
    latest, ambiguous_roles = _latest_reviews_state(cur, content_id, version, content_sha256)
    if ambiguous_roles:
        raise HTTPException(status_code=409, detail="Historical review timestamp ambiguity requires fresh review")
    return latest


@router.post("/content/{content_id}/versions/{version}/reviews", status_code=201)
def review_content(content_id: str, version: str, body: ContentReviewCreate, request: Request) -> dict[str, Any]:
    reviewer = _user(request)
    _require_named_authority(
        reviewer["email"], _REVIEW_AUTHORITY_ENV[body.reviewer_role],
        f"Authenticated reviewer is not authorized for role {body.reviewer_role}",
    )
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Content review requires an explicit database transaction")
            _require_current_admin(cur, reviewer["email"])
            cur.execute(
                "SELECT batch_id,content_kind,content_sha256,content_json,required_reviews_json,created_by,"
                "published_at,age_bands_json,source_provenance_json FROM sunday_school_ai_formation_content "
                "WHERE id=%s AND version=%s FOR UPDATE NOWAIT",
                (content_id, version),
            )
            content = cur.fetchone()
            if not content:
                raise HTTPException(status_code=404, detail="Content version not found")
            if content["content_sha256"] != body.content_sha256:
                raise HTTPException(status_code=409, detail="Content hash changed; review is stale")
            if sha256_text(canonical_json(content["content_json"])) != body.content_sha256:
                raise HTTPException(status_code=409, detail="Stored content payload integrity requires correction")
            stored_roles = _validated_required_roles(content["required_reviews_json"])
            if reviewer["email"].strip().casefold() == str(content["created_by"]).strip().casefold():
                raise HTTPException(status_code=409, detail="Author cannot review the same content version")
            if body.reviewer_role not in stored_roles:
                raise HTTPException(status_code=422, detail="Reviewer role is not required for this content")
            if body.decision == "approve":
                required_attestations = set(REQUIRED_REVIEW_ATTESTATIONS[body.reviewer_role])
                supplied_attestations = set(body.reason_codes)
                missing_attestations = sorted(required_attestations - supplied_attestations)
                if missing_attestations:
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "message": "Approval is missing required human-review attestations",
                            "missingAttestations": missing_attestations,
                        },
                    )
            required = set(stored_roles)
            fields = "content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note"
            values = [
                content_id, version, body.content_sha256, reviewer["email"], body.reviewer_role,
                body.decision, Json(body.reason_codes), body.note,
            ]
            previous_authority_lost = False
            policy = None
            if _review_epochs_enabled(cur):
                policy = _current_reviewer_policy(cur, acting_role=body.reviewer_role)
            if policy is not None and body.decision == "approve":
                # A standalone legacy host also requires a revision for approvals.
                # Its unversioned negative decisions confer no approval.
                revision = policy.get(body.reviewer_role)
                if not revision:
                    raise HTTPException(status_code=409, detail="Current reviewer policy revision required")
                fields += ",reviewer_policy_revision"
                values.append(revision)
                if content["published_at"] is not None:
                    previous, ambiguous = _latest_reviews_state(cur, content_id, version, body.content_sha256)
                    prior = _effective_approvals(cur, previous, required, content["created_by"], policy=policy)
                    previous_authority_lost = (
                        bool(ambiguous) or not required.issubset(prior)
                        or any(row["decision"] != "approve" for row in previous)
                    )
            placeholders = ",".join(["%s"] * len(values))
            cur.execute(
                f"INSERT INTO sunday_school_ai_formation_content_reviews ({fields}) "
                f"VALUES({placeholders}) RETURNING id", values,
            )
            review_id = str(cur.fetchone()["id"])
            reviews, ambiguous_roles = _latest_reviews_state(cur, content_id, version, body.content_sha256)
            if body.reviewer_role in ambiguous_roles:
                raise HTTPException(status_code=409, detail="Historical review timestamp ambiguity requires fresh review")
            approvals = _effective_approvals(cur, reviews, required, content["created_by"], policy=policy)
            distinct_reviewers = {row["reviewer_email"].strip().casefold() for row in approvals.values()}
            approved = (
                bool(required)
                and not ambiguous_roles
                and set(required_reviews(content["batch_id"])).issubset(required)
                and required.issubset(approvals)
                and len(distinct_reviewers) == len(required)
            )
            rejected = any(row["decision"] in {"reject", "request_changes"} for row in reviews)
            status = (
                "approved"
                if approved and not rejected
                else "pastoral_review"
                if (reviews or ambiguous_roles)
                else "theology_review"
            )
            publishable = (
                status == "approved"
                and not _qualification_blocked(content_id, content["source_provenance_json"])
                and _case_publication_allowed(content, content_id, version)
            )
            if publishable and content["batch_id"] == "10" and content["content_kind"] in _SCENARIO_CONTENT_KINDS:
                publishable = _scenario_can_publish_after_review(cur, content_id, version, content)
            # A replacement approval can complete the review quorum, but
            # cannot reopen the previous publisher's interval or sessions.
            retire = content["published_at"] is not None and (status != "approved" or previous_authority_lost)
            cur.execute(
                "WITH review_clock AS MATERIALIZED (SELECT clock_timestamp() AS changed_at) "
                "UPDATE sunday_school_ai_formation_content SET review_status=%s,"
                "retired_at=CASE WHEN %s THEN COALESCE(retired_at,review_clock.changed_at) ELSE retired_at END,"
                "published_at=CASE WHEN %s THEN NULL ELSE published_at END,"
                "updated_at=review_clock.changed_at FROM review_clock WHERE id=%s AND version=%s",
                (status, retire, retire, content_id, version),
            )
            _write_audit(
                cur, actor_email=reviewer["email"], action="content.reviewed", resource_type="content_version",
                resource_id=f"{content_id}@{version}", reason_codes=body.reason_codes,
            )
            if retire:
                _write_audit(
                    cur, actor_email=reviewer["email"], action="content.auto_retired",
                    resource_type="content_version", resource_id=f"{content_id}@{version}",
                    reason_codes=[
                        "REVIEW_APPROVAL_LOST", f"REVIEW_ID:{review_id}",
                        f"CONTENT_SHA256:{body.content_sha256}",
                        f"PREVIOUS_PUBLISHED_AT:{content['published_at'].isoformat()}",
                    ],
                )
            conn.commit()
        return {
            "ok": True,
            "reviewId": review_id,
            "reviewStatus": status,
            "publishable": publishable,
        }
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Content or reviewer authority is being changed") from conflict
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/content/{content_id}/versions/{version}/publish")
def publish_content(content_id: str, version: str, body: ContentPublicationRequest, request: Request) -> dict[str, Any]:
    publisher = _user(request)
    _require_named_authority(
        publisher["email"], "AI_FORMATION_PUBLISHERS",
        "Authenticated administrator is not an authorized AI formation publisher",
    )
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Content publication requires an explicit database transaction")
            checker = _state.get("is_admin")
            if not checker or not checker(publisher["email"], cursor=cur):
                raise HTTPException(status_code=403, detail="Current publisher permission is required")
            cur.execute(
                "SELECT content_sha256,review_status,required_reviews_json,created_by,batch_id,content_kind,"
                "content_json,age_bands_json,source_provenance_json "
                "FROM sunday_school_ai_formation_content "
                "WHERE id=%s AND version=%s FOR UPDATE NOWAIT",
                (content_id, version),
            )
            content = cur.fetchone()
            if not content:
                raise HTTPException(status_code=404, detail="Content version not found")
            if _qualification_blocked(content_id, content["source_provenance_json"]):
                raise HTTPException(status_code=409, detail="Qualification-only content cannot publish")
            actual_hash = sha256_text(canonical_json(content["content_json"]))
            if (
                content["content_sha256"] != actual_hash or body.content_sha256 != actual_hash
                or content["review_status"] != "approved"
            ):
                raise HTTPException(status_code=409, detail="Only the exact fully approved content hash can publish")
            stored_roles = _validated_required_roles(content["required_reviews_json"])
            if not set(required_reviews(content["batch_id"])).issubset(stored_roles):
                raise HTTPException(status_code=409, detail="Stored required reviews do not satisfy the canonical batch policy")
            reviews = _latest_reviews(cur, content_id, version, body.content_sha256)
            if any(row["decision"] in {"reject", "request_changes"} for row in reviews):
                raise HTTPException(status_code=409, detail="Required exact-hash approvals are incomplete or not independent")
            required = set(stored_roles)
            approvals = _effective_approvals(cur, reviews, required, content["created_by"])
            distinct_reviewers = {row["reviewer_email"].strip().casefold() for row in approvals.values()}
            if not required or not required.issubset(approvals) or len(distinct_reviewers) != len(required):
                raise HTTPException(status_code=409, detail="Required exact-hash approvals are incomplete or not independent")
            if (
                publisher["email"].strip().casefold() in distinct_reviewers
                or publisher["email"].strip().casefold() == str(content["created_by"]).strip().casefold()
            ):
                raise HTTPException(status_code=409, detail="Publisher must be separate from author and reviewers")
            if not _case_publication_allowed(content, content_id, version):
                raise HTTPException(status_code=409, detail="Practice case is not eligible for learner publication")
            if content["batch_id"] == "10" and content["content_kind"] in _PRACTICE_CASE_KINDS:
                _require_practice_case_publication_head(cur, content_id, version)
            scenario_publication = content["batch_id"] == "10" and content["content_kind"] in _SCENARIO_CONTENT_KINDS
            if scenario_publication:
                _require_scenario_publication_identity(cur, content_id, version, content, exclusive=True)
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET published_at=CASE WHEN %s THEN "
                "COALESCE(CASE WHEN retired_at IS NULL THEN published_at END,clock_timestamp()) ELSE NOW() END,"
                "retired_at=NULL,updated_at=NOW() "
                "WHERE id=%s AND version=%s RETURNING published_at",
                (scenario_publication, content_id, version),
            )
            published_at = cur.fetchone()["published_at"]
            _write_audit(
                cur, actor_email=publisher["email"], action="content.published", resource_type="content_version",
                resource_id=f"{content_id}@{version}", reason_codes=[body.reason_code],
            )
            conn.commit()
        return {"ok": True, "publishedAt": published_at, "publishedBy": publisher["email"]}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Publication or authority is being changed") from conflict
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/content/{content_id}/versions/{version}/retire")
def retire_content(content_id: str, version: str, request: Request) -> dict[str, Any]:
    admin = _user(request)
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Content retirement requires an explicit database transaction")
            _require_current_admin(cur, admin["email"])
            cur.execute(
                "SELECT id FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s "
                "AND published_at IS NOT NULL AND retired_at IS NULL FOR UPDATE NOWAIT",
                (content_id, version),
            )
            if not cur.fetchone():
                raise HTTPException(status_code=409, detail="Published active content version not found")
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET retired_at=NOW(),updated_at=NOW() "
                "WHERE id=%s AND version=%s AND published_at IS NOT NULL AND retired_at IS NULL RETURNING id",
                (content_id, version),
            )
            if not cur.fetchone():
                raise HTTPException(status_code=409, detail="Published active content version not found")
            _write_audit(
                cur, actor_email=admin["email"], action="content.retired", resource_type="content_version",
                resource_id=f"{content_id}@{version}", reason_codes=["AUTHORIZED_RETIREMENT"],
            )
            conn.commit()
        return {"ok": True, "status": "retired", "retiredBy": admin["email"]}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Content or reviewer authority is being changed") from conflict
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.get("/certification/status")
def certification_status(
    request: Request,
    artifact_id: str | None = None,
    artifact_version: str | None = None,
    environment: str | None = None,
    artifact_sha256: str | None = None,
) -> dict[str, Any]:
    user = _user(request)
    scope_complete = all((artifact_id, artifact_version, environment, artifact_sha256))
    conn = _connection()
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            _require_current_admin(cur, user["email"])
            evidence: list[dict[str, Any]] = []
            if scope_complete:
                cur.execute(
                    "SELECT artifact_id,artifact_version,environment,artifact_sha256,gate,result,command,exit_code,executed_at,human_reviewer "
                    "FROM sunday_school_ai_formation_release_evidence WHERE artifact_id=%s "
                    "AND artifact_version=%s AND environment=%s AND artifact_sha256=%s ORDER BY executed_at ASC",
                    (artifact_id, artifact_version, environment, artifact_sha256),
                )
                evidence = [dict(row) for row in cur.fetchall()]
            cur.execute(
                "SELECT id,artifact_id,artifact_version,environment,artifact_sha256,decision,rollout_percent,authorized_by,rollback_owner,incident_owner,"
                "blocker_snapshot_json,created_at FROM sunday_school_ai_formation_release_decisions "
                "ORDER BY created_at DESC LIMIT 20"
            )
            decisions = [dict(row) for row in cur.fetchall()]
        certification = evaluate_release_evidence(evidence) if scope_complete else {
            "status": "NOT_CERTIFIED", "automatedApproval": False,
            "humanReleaseDecisionRequired": True, "blockers": ["ARTIFACT_SCOPE_REQUIRED"],
            "evaluatedGates": [],
        }
        return {
            "ok": True, "scopeComplete": scope_complete, "certification": certification,
            "requiredGates": RELEASE_GATES, "evidence": evidence, "decisions": decisions,
        }
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Certification status authority is being changed") from conflict
    finally:
        _release(conn)


@router.post("/certification/evidence", status_code=201)
def add_release_evidence(body: ReleaseEvidenceV1, request: Request) -> dict[str, Any]:
    admin = _user(request)
    authority_env = _HUMAN_GATE_AUTHORITY.get(body.gate)
    if authority_env:
        if not body.human_reviewer or body.human_reviewer.strip().casefold() != admin["email"].strip().casefold():
            raise HTTPException(status_code=403, detail="Human gate evidence must be submitted by the named reviewer")
        _require_named_authority(
            admin["email"], authority_env,
            f"Authenticated reviewer is not authorized for human gate {body.gate}",
        )
    evidence_id = str(uuid.uuid4())
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Release evidence recording requires an explicit database transaction")
            _require_current_admin(cur, admin["email"])
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_release_evidence"
                "(id,artifact_id,artifact_version,environment,artifact_sha256,gate,result,command,exit_code,executed_at,human_reviewer,recorded_by) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    evidence_id, body.artifact_id, body.artifact_version, body.environment,
                    body.artifact_sha256, body.gate, body.result, body.command, body.exit_code,
                    body.executed_at, body.human_reviewer, admin["email"],
                ),
            )
            _write_audit(
                cur, actor_email=admin["email"], action="release.evidence_recorded", resource_type="release_evidence",
                resource_id=evidence_id, reason_codes=[body.gate, body.result],
            )
            conn.commit()
        return {"ok": True, "evidenceId": evidence_id, "releaseAutomaticallyApproved": False}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Evidence authority is being changed") from conflict
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/certification/release-decisions", status_code=201)
def create_release_decision(body: ReleaseDecisionCreate, request: Request) -> dict[str, Any]:
    admin = _user(request)
    _require_named_authority(
        admin["email"], "AI_FORMATION_RELEASE_AUTHORITIES",
        "Authenticated administrator is not an authorized AI formation release authority",
    )
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Release decision recording requires an explicit database transaction")
            _require_current_admin(cur, admin["email"])
            cur.execute(
                "SELECT artifact_id,artifact_version,environment,artifact_sha256,gate,result,command,exit_code,executed_at,human_reviewer "
                "FROM sunday_school_ai_formation_release_evidence "
                "WHERE artifact_id=%s AND artifact_version=%s AND environment=%s AND artifact_sha256=%s "
                "ORDER BY executed_at ASC",
                (body.artifact_id, body.artifact_version, body.environment, body.artifact_sha256),
            )
            certification = evaluate_release_evidence([dict(row) for row in cur.fetchall()])
            releasing = body.decision in {"approved", "limited_rollout"}
            if releasing and certification["status"] != "READY_FOR_HUMAN_DECISION":
                raise HTTPException(status_code=409, detail={"message": "Release gates are not ready", "blockers": certification["blockers"]})
            decision_id = str(uuid.uuid4())
            blockers = certification["blockers"] if certification["blockers"] else body.reason_codes
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_release_decisions"
                "(id,artifact_id,artifact_version,environment,artifact_sha256,decision,rollout_percent,authorized_by,rollback_owner,incident_owner,blocker_snapshot_json) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    decision_id, body.artifact_id, body.artifact_version, body.environment,
                    body.artifact_sha256, body.decision,
                    body.rollout_percent, admin["email"], body.rollback_owner, body.incident_owner, Json(blockers),
                ),
            )
            _write_audit(
                cur, actor_email=admin["email"], action="release.decision_recorded", resource_type="release_decision",
                resource_id=decision_id, reason_codes=body.reason_codes,
            )
            conn.commit()
        return {"ok": True, "decisionId": decision_id, "automatedDecision": False, "certification": certification}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Release decision authority is being changed") from conflict
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


def _require_retention_purge_db_authority(cur) -> None:
    cur.execute(
        "SELECT r.rolsuper, r.rolbypassrls, c.relrowsecurity, c.relforcerowsecurity, "
        "pg_catalog.pg_has_role(current_user, c.relowner, 'USAGE') AS is_table_owner "
        "FROM pg_catalog.pg_roles r "
        "CROSS JOIN pg_catalog.pg_class c "
        "WHERE r.rolname = current_user "
        "AND c.oid = pg_catalog.to_regclass('sunday_school_ai_formation_records')"
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=503, detail="Retention purge database state is unavailable")
    can_see_all_rows = bool(
        row["rolsuper"]
        or row["rolbypassrls"]
        or not row["relrowsecurity"]
        or (row["is_table_owner"] and not row["relforcerowsecurity"])
    )
    if not can_see_all_rows:
        raise HTTPException(
            status_code=403,
            detail="Retention purge requires maintenance database role authority",
        )


@router.post("/admin/retention/purge")
def purge_expired_records(request: Request) -> dict[str, Any]:
    admin = _user(request)
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Retention purge requires an explicit database transaction")
            _require_current_admin(cur, admin["email"])
            _require_retention_purge_db_authority(cur)
            cur.execute(
                "SELECT DISTINCT tenant_id,email FROM sunday_school_ai_formation_records "
                "WHERE retention_until < NOW() AND payload_json <> '{}'::jsonb ORDER BY tenant_id,email"
            )
            for owner in cur.fetchall():
                _lock_learner_context(cur, owner["tenant_id"], owner["email"], exclusive=True)
            cur.execute(
                "UPDATE sunday_school_ai_formation_records SET status='deleted',payload_json='{}'::jsonb,"
                "payload_hash=%s,deleted_at=COALESCE(deleted_at,NOW()),updated_at=NOW(),revision=revision+1 "
                "WHERE retention_until < NOW() AND payload_json <> '{}'::jsonb",
                (hashlib.sha256(b"{}").hexdigest(),),
            )
            purged = cur.rowcount
            _write_audit(
                cur, actor_email=admin["email"], action="retention.purged", resource_type="record_collection",
                resource_id=MODULE_MANIFEST["moduleId"], reason_codes=["RETENTION_EXPIRED"],
            )
            conn.commit()
        return {"ok": True, "purgedRecords": purged, "executedBy": admin["email"]}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Retention purge authority is being changed") from conflict
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


def _work_orders_summary(cur) -> dict[str, Any]:
    cur.execute(
        "SELECT "
        "COUNT(*) AS total_slots, "
        "COUNT(*) FILTER (WHERE assignment_status='PENDING_UNASSIGNED') AS pending_unassigned_slots, "
        "COUNT(*) FILTER (WHERE assignment_status='ASSIGNED') AS assigned_slots, "
        "COUNT(*) FILTER (WHERE ai_precheck_status<>'NOT_RUN') AS ai_prechecked_slots, "
        "COUNT(*) FILTER (WHERE ai_precheck_status='ADVISORY_RISK_FLAGGED') AS ai_risk_flagged_slots, "
        "COUNT(*) FILTER (WHERE assignment_status='COMPLETED_APPROVED') AS human_approved_slots, "
        "COUNT(*) FILTER (WHERE assignment_status='COMPLETED_CHANGES_REQUESTED') AS changes_requested_slots, "
        "COUNT(*) FILTER (WHERE assignment_status='COMPLETED_REJECTED') AS rejected_slots, "
        "COUNT(*) FILTER (WHERE is_case_subset) AS case_subset_slots, "
        "COUNT(*) FILTER (WHERE is_safety_special) AS safety_special_slots "
        "FROM sunday_school_ai_formation_review_work_orders"
    )
    row = dict(cur.fetchone())
    return {
        "totalSlots": int(row["total_slots"]),
        "pendingUnassignedSlots": int(row["pending_unassigned_slots"]),
        "assignedSlots": int(row["assigned_slots"]),
        "aiPrecheckedSlots": int(row["ai_prechecked_slots"]),
        "aiRiskFlaggedSlots": int(row["ai_risk_flagged_slots"]),
        "humanApprovedSlots": int(row["human_approved_slots"]),
        "changesRequestedSlots": int(row["changes_requested_slots"]),
        "rejectedSlots": int(row["rejected_slots"]),
        "caseSubsetSlots": int(row["case_subset_slots"]),
        "safetySpecialSlots": int(row["safety_special_slots"]),
        "aiAdvisoryOnly": True,
        "countsAsHumanApproval": False,
        "releaseGate": "BLOCK",
        "certification": "NOT_CERTIFIED",
    }


@router.post("/qualification/work-orders/sync-and-precheck")
def sync_and_precheck_work_orders(body: WorkOrderSyncBatchRequest, request: Request) -> dict[str, Any]:
    admin = _user(request)
    conn = _connection()
    try:
        processed = 0
        flagged = 0
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Work-order sync requires an explicit database transaction")
            _require_current_admin(cur, admin["email"])
            try:
                bindings = resolve_work_order_content_ids(
                    cur, ((item.asset_kind, item.asset_id, item.version, item.content_sha256) for item in body.items),
                )
            except WorkOrderBindingConflict as conflict:
                raise HTTPException(status_code=409, detail=str(conflict)) from conflict
            for item in body.items:
                if len(item.roles) != len(set(item.roles)):
                    raise HTTPException(status_code=422, detail="Duplicate roles in work-order sync item")
                content_id = bindings[item.asset_kind, item.asset_id, item.version]
                case_subset = item.asset_kind == "cases"
                safety_special = case_subset and is_safety_special_case(item.payload)
                for role in item.roles:
                    packet = compute_role_ai_precheck(
                        asset_kind=item.asset_kind,
                        asset_id=item.asset_id,
                        version=item.version,
                        content_sha256=item.content_sha256,
                        payload=item.payload,
                        required_role=role,
                    )
                    if not packet["hash_verified"]:
                        raise HTTPException(
                            status_code=409,
                            detail=f"Payload canonical SHA-256 mismatch for {item.asset_kind}:{item.asset_id}@{item.version}",
                        )
                    slot_id = packet["slot_id"]
                    cur.execute(
                        "SELECT content_sha256 FROM sunday_school_ai_formation_review_work_orders "
                        "WHERE slot_id=%s FOR UPDATE NOWAIT",
                        (slot_id,),
                    )
                    existing = cur.fetchone()
                    if existing and existing["content_sha256"] != item.content_sha256:
                        raise HTTPException(status_code=409, detail="Existing work-order slot has a different content_sha256")
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_review_work_orders AS w "
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,"
                        "is_case_subset,is_safety_special,ai_precheck_status,ai_precheck_flags_json,"
                        "ai_precheck_sha256,ai_precheck_ran_at) "
                        "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW()) "
                        "ON CONFLICT (slot_id) DO UPDATE SET "
                        "ai_precheck_status=EXCLUDED.ai_precheck_status,"
                        "ai_precheck_flags_json=EXCLUDED.ai_precheck_flags_json,"
                        "ai_precheck_sha256=EXCLUDED.ai_precheck_sha256,"
                        "ai_precheck_ran_at=NOW(),updated_at=NOW() "
                        f"WHERE {WORK_ORDER_IDENTITY_MATCH} "
                        "RETURNING slot_id",
                        (
                            slot_id,
                            item.asset_kind,
                            item.asset_id,
                            content_id,
                            item.version,
                            item.content_sha256,
                            role,
                            case_subset,
                            safety_special,
                            packet["ai_precheck_status"],
                            Json(packet["flags"]),
                            packet["ai_precheck_sha256"],
                        ),
                    )
                    persisted = cur.fetchone()
                    if not persisted or persisted["slot_id"] != slot_id:
                        raise HTTPException(status_code=409, detail="Existing work-order slot has a different content_sha256 or identity")
                    processed += 1
                    if packet["ai_precheck_status"] == "ADVISORY_RISK_FLAGGED":
                        flagged += 1
            _write_audit(
                cur,
                actor_email=admin["email"],
                action="qualification.work_orders_prechecked",
                resource_type="work_order_batch",
                resource_id=f"slots:{processed}",
                reason_codes=["AI_ADVISORY_PRECHECK_NOT_APPROVAL"],
            )
            summary = _work_orders_summary(cur)
            conn.commit()
        return {
            "ok": True,
            "processedSlots": processed,
            "advisoryRiskFlaggedInBatch": flagged,
            "summary": summary,
        }
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Work-order or admin authority is being changed") from conflict
    except psycopg2.Error as db_err:
        conn.rollback()
        if db_err.pgcode in {"23505", "23514", "23503"}:
            raise HTTPException(status_code=409, detail="Work-order sync violated schema governance constraints") from db_err
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.get("/qualification/work-orders")
def list_review_work_orders(
    request: Request,
    required_role: str | None = None,
    assignment_status: str | None = None,
    asset_kind: str | None = None,
    ai_precheck_status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    user = _user(request)
    conn = _connection()
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            _require_current_admin(cur, user["email"])
            cur.execute(
                "SELECT slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,"
                "is_case_subset,is_safety_special,work_order_source,assignment_status,assigned_reviewer,"
                "authority_record,authority_valid_until,recusal_attested,ai_precheck_status,"
                "ai_precheck_flags_json,ai_precheck_sha256,ai_precheck_ran_at,human_review_id,"
                "evidence_receipt_id,signature_ref,created_at,updated_at "
                "FROM sunday_school_ai_formation_review_work_orders "
                "WHERE (%s IS NULL OR required_role=%s) "
                "AND (%s IS NULL OR assignment_status=%s) "
                "AND (%s IS NULL OR asset_kind=%s) "
                "AND (%s IS NULL OR ai_precheck_status=%s) "
                "ORDER BY asset_kind,asset_id,required_role LIMIT %s OFFSET %s",
                (
                    required_role,
                    required_role,
                    assignment_status,
                    assignment_status,
                    asset_kind,
                    asset_kind,
                    ai_precheck_status,
                    ai_precheck_status,
                    limit,
                    offset,
                ),
            )
            items = [dict(r) for r in cur.fetchall()]
            summary = _work_orders_summary(cur)
        return {"ok": True, "workOrders": items, "summary": summary}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Work-order authority is being changed") from conflict
    finally:
        _release(conn)


@router.post("/qualification/work-orders/{slot_id:path}/assign")
def assign_review_work_order(slot_id: str, body: WorkOrderAssignRequest, request: Request) -> dict[str, Any]:
    admin = _user(request)
    now_utc = datetime.now(UTC)
    valid_until = (
        body.authority_valid_until
        if body.authority_valid_until.tzinfo is not None
        else body.authority_valid_until.replace(tzinfo=UTC)
    )
    if valid_until <= now_utc:
        raise HTTPException(status_code=422, detail="Reviewer authority_valid_until has already expired")
    assignee = body.reviewer_identity.strip()
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _require_current_admin(cur, admin["email"])
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Reviewer assignment requires an explicit database transaction")
            cur.execute(
                "SELECT slot_id,asset_kind,asset_id,required_role,assignment_status,content_id,content_version "
                "FROM sunday_school_ai_formation_review_work_orders WHERE slot_id=%s FOR UPDATE NOWAIT",
                (slot_id,),
            )
            wo = cur.fetchone()
            if not wo:
                raise HTTPException(status_code=404, detail="Work-order slot not found")
            cur.execute(
                "SELECT pg_catalog.current_setting('transaction_isolation') AS isolation, "
                "pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended("
                "pg_catalog.jsonb_build_array('btps:work-order-assignment:v1',"
                "'sunday_school_ai_formation_review_work_orders'::regclass::oid,"
                "%s::text,%s::text,%s::text)::text,0)) AS acquired",
                (wo["asset_kind"], wo["asset_id"], wo["content_version"]),
            )
            assignment_lock = cur.fetchone()
            if assignment_lock["isolation"] != "read committed":
                raise HTTPException(status_code=409, detail="Reviewer assignment requires READ COMMITTED isolation")
            if not assignment_lock["acquired"]:
                raise HTTPException(status_code=409, detail="Asset reviewer assignments are being changed")
            if wo["assignment_status"] not in {"PENDING_UNASSIGNED", "REVOKED_REOPENED", "ASSIGNED"}:
                raise HTTPException(status_code=409, detail="Completed work-order slot cannot be reassigned without reopening")
            role = wo["required_role"]
            _require_named_authority(
                assignee,
                _REVIEW_AUTHORITY_ENV[role],
                f"Assigned reviewer is not authorized for role {role}",
            )
            _require_current_admin(cur, assignee)
            cur.execute(
                "UPDATE sunday_school_ai_formation_review_work_orders "
                "SET assignment_status='ASSIGNED',assigned_reviewer=%s,authority_record=%s,"
                "authority_valid_until=%s,recusal_attested=TRUE,human_review_id=NULL,"
                "evidence_receipt_id=NULL,signature_ref=NULL,updated_at=NOW() "
                "WHERE slot_id=%s",
                (assignee, body.authority_record.strip(), valid_until, slot_id),
            )
            _write_audit(
                cur,
                actor_email=admin["email"],
                action="qualification.work_order_assigned",
                resource_type="work_order",
                resource_id=slot_id,
                reason_codes=[role, "HUMAN_ASSIGNMENT_NOT_APPROVAL"],
            )
            conn.commit()
        return {"ok": True, "slotId": slot_id, "assignmentStatus": "ASSIGNED", "assignedReviewer": assignee}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Work-order or assignee authority is being changed") from conflict
    except psycopg2.Error as db_err:
        conn.rollback()
        if db_err.pgcode in {"23505", "23514", "23503"}:
            raise HTTPException(
                status_code=409,
                detail="Reviewer assignment violates author-separation or five-role distinctness",
            ) from db_err
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/qualification/work-orders/{slot_id:path}/bind-review")
def bind_review_work_order(slot_id: str, body: WorkOrderBindReviewRequest, request: Request) -> dict[str, Any]:
    actor = _user(request)
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Work-order review binding requires an explicit database transaction")
            _require_current_admin(cur, actor["email"])
            cur.execute(
                "SELECT slot_id,content_id,content_version,content_sha256,required_role,"
                "assignment_status,assigned_reviewer,authority_valid_until "
                "FROM sunday_school_ai_formation_review_work_orders WHERE slot_id=%s FOR UPDATE NOWAIT",
                (slot_id,),
            )
            wo = cur.fetchone()
            if not wo:
                raise HTTPException(status_code=404, detail="Work-order slot not found")
            if wo["assignment_status"] != "ASSIGNED" or not wo["assigned_reviewer"]:
                raise HTTPException(status_code=409, detail="Work-order must be ASSIGNED before binding a human review")
            if wo["authority_valid_until"] is None or wo["authority_valid_until"] <= datetime.now(UTC):
                raise HTTPException(status_code=409, detail="Assigned reviewer authority has expired")

            cur.execute(
                "SELECT created_by,content_sha256,content_json FROM sunday_school_ai_formation_content "
                "WHERE id=%s AND version=%s FOR SHARE NOWAIT",
                (wo["content_id"], wo["content_version"]),
            )
            c_row = cur.fetchone()

            cur.execute(
                "SELECT id,content_id,content_version,content_sha256,reviewer_email,reviewer_role,"
                "decision,reason_codes_json,created_at,event_seq "
                "FROM sunday_school_ai_formation_content_reviews WHERE id=%s",
                (body.human_review_id,),
            )
            rev = cur.fetchone()
            if not rev:
                raise HTTPException(status_code=404, detail="Referenced human review record not found")
            if rev.get("event_seq") is None:
                raise HTTPException(status_code=409, detail="Bound human review must carry a database-assigned event_seq")
            if (
                rev["content_id"] != wo["content_id"]
                or rev["content_version"] != wo["content_version"]
                or rev["content_sha256"] != wo["content_sha256"]
                or rev["reviewer_role"] != wo["required_role"]
                or rev["reviewer_email"].strip().casefold() != wo["assigned_reviewer"].strip().casefold()
            ):
                raise HTTPException(status_code=409, detail="Human review does not match work-order identity/hash/role/assignee")

            if (
                not c_row
                or c_row["content_sha256"] != wo["content_sha256"]
                or sha256_text(canonical_json(c_row["content_json"])) != wo["content_sha256"]
            ):
                raise HTTPException(status_code=409, detail="Work-order content integrity requires correction")
            content_author = c_row["created_by"]

            latest_rows = _latest_reviews(cur, wo["content_id"], wo["content_version"], wo["content_sha256"])
            role_latest = next((r for r in latest_rows if r["reviewer_role"] == wo["required_role"]), None)
            if role_latest is None or str(role_latest["id"]) != str(rev["id"]):
                raise HTTPException(
                    status_code=409,
                    detail="Referenced human review has been superseded by a newer review event",
                )

            if rev["decision"] == "approve":
                eff = _effective_approvals(cur, latest_rows, {wo["required_role"]}, content_author)
                if wo["required_role"] not in eff:
                    raise HTTPException(
                        status_code=409,
                        detail="Bound approval does not pass live reviewer authority or attestation verification",
                    )
                next_status = "COMPLETED_APPROVED"
            elif rev["decision"] == "request_changes":
                next_status = "COMPLETED_CHANGES_REQUESTED"
            else:
                next_status = "COMPLETED_REJECTED"

            cur.execute(
                "UPDATE sunday_school_ai_formation_review_work_orders "
                "SET assignment_status=%s,human_review_id=%s,evidence_receipt_id=%s,signature_ref=%s,updated_at=NOW() "
                "WHERE slot_id=%s",
                (next_status, body.human_review_id, body.evidence_receipt_id.strip(), body.signature_ref, slot_id),
            )
            _write_audit(
                cur,
                actor_email=actor["email"],
                action="qualification.work_order_bound",
                resource_type="work_order",
                resource_id=slot_id,
                reason_codes=[wo["required_role"], next_status],
            )
            conn.commit()
        return {"ok": True, "slotId": slot_id, "assignmentStatus": next_status, "humanReviewId": body.human_review_id}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Work-order or reviewer authority is being changed") from conflict
    except psycopg2.Error as db_err:
        conn.rollback()
        if db_err.pgcode in {"23505", "23514", "23503"}:
            raise HTTPException(status_code=409, detail="Work-order review binding rejected by database guard") from db_err
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/qualification/blind-eval/protocols", status_code=201)
def create_blind_protocol(body: BlindProtocolCreateRequest, request: Request) -> dict[str, Any]:
    admin = _user(request)
    try:
        slots = build_stratified_holdout_slots(
            body.topics,
            [h.model_dump() for h in body.holdout_orders],
            sampling_seed=body.sampling_seed,
        )
    except ValueError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err

    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Blind protocol creation requires an explicit database transaction")
            _require_current_admin(cur, admin["email"])
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_blind_protocols"
                "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
                "threshold_profiles_json,active_threshold_profile,committee_status,protocol_creator) "
                "VALUES(%s,%s,%s,%s,%s,%s,'strict_r1_candidate','DRAFT_UNLOCKED',%s)",
                (
                    body.protocol_id,
                    body.sampling_seed,
                    body.candidate_commit,
                    body.model_config_ref.strip(),
                    Json(E01_E10_WEIGHTS),
                    Json(THRESHOLD_PROFILES),
                    admin["email"].strip(),
                ),
            )
            execute_values(
                cur,
                "INSERT INTO sunday_school_ai_formation_blind_slots"
                "(protocol_id,slot_id,topic_id,focus,stratum,sample_id,slot_status) VALUES %s",
                [(body.protocol_id, s["slot_id"], s["topic_id"], s["focus"], s["stratum"], s["sample_id"])
                 for s in slots],
                template="(%s,%s,%s,%s,%s,%s,'NOT_AUTHORED')",
                page_size=200,
            )
            _write_audit(
                cur,
                actor_email=admin["email"],
                action="blind_eval.protocol_created",
                resource_type="blind_protocol",
                resource_id=body.protocol_id,
                reason_codes=["200_HOLDOUT_SLOTS_INITIALIZED", "DRAFT_UNLOCKED"],
            )
            conn.commit()
        return {
            "ok": True,
            "protocolId": body.protocol_id,
            "committeeStatus": "DRAFT_UNLOCKED",
            "initializedSlots": len(slots),
            "completedSlots": 0,
        }
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Blind protocol authority is being changed") from conflict
    except psycopg2.Error as db_err:
        conn.rollback()
        if db_err.pgcode in {"23505", "23514", "23503"}:
            raise HTTPException(status_code=409, detail="Blind protocol ID already exists or violated constraints") from db_err
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/qualification/blind-eval/protocols/{protocol_id}/lock")
def lock_blind_protocol(protocol_id: str, body: BlindProtocolLockRequest, request: Request) -> dict[str, Any]:
    chair = _user(request)
    _require_named_authority(
        chair["email"],
        "AI_FORMATION_RELEASE_AUTHORITIES",
        "Authenticated administrator is not an authorized blind-evaluation committee authority",
    )
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Blind protocol locking requires an explicit database transaction")
            _require_current_admin(cur, chair["email"])
            cur.execute(
                "SELECT protocol_id,protocol_creator,committee_status "
                "FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s FOR UPDATE NOWAIT",
                (protocol_id,),
            )
            prot = cur.fetchone()
            if not prot:
                raise HTTPException(status_code=404, detail="Blind evaluation protocol not found")
            if prot["committee_status"] != "DRAFT_UNLOCKED":
                raise HTTPException(status_code=409, detail="Blind evaluation protocol is already locked or superseded")
            if (
                prot["protocol_creator"] != "[erased]"
                and prot["protocol_creator"].strip().casefold() == chair["email"].strip().casefold()
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Committee lock authority must be independent from the protocol creator",
                )
            cur.execute(
                "UPDATE sunday_school_ai_formation_blind_protocols "
                "SET committee_status='COMMITTEE_LOCKED',active_threshold_profile=%s,locked_by=%s,locked_at=NOW() "
                "WHERE protocol_id=%s RETURNING locked_at",
                (body.active_threshold_profile, chair["email"].strip(), protocol_id),
            )
            locked_at = cur.fetchone()["locked_at"]
            _write_audit(
                cur,
                actor_email=chair["email"],
                action="blind_eval.protocol_locked",
                resource_type="blind_protocol",
                resource_id=protocol_id,
                reason_codes=[body.active_threshold_profile, body.reason_code],
            )
            conn.commit()
        return {"ok": True, "protocolId": protocol_id, "committeeStatus": "COMMITTEE_LOCKED", "lockedAt": locked_at}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Blind protocol or authority is being changed") from conflict
    except psycopg2.Error as db_err:
        conn.rollback()
        if db_err.pgcode in {"23505", "23514", "23503"}:
            raise HTTPException(status_code=409, detail="Protocol lock rejected by database guard") from db_err
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/qualification/blind-eval/protocols/{protocol_id}/slots/{slot_id}/seal")
def seal_blind_slot(protocol_id: str, slot_id: str, body: BlindSlotSealRequest, request: Request) -> dict[str, Any]:
    author = _user(request)
    _require_named_authority(
        author["email"],
        "AI_FORMATION_BLIND_AUTHORS",
        "Authenticated user is not an authorized independent holdout author",
    )
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Blind slot sealing requires an explicit database transaction")
            _require_current_admin(cur, author["email"])
            cur.execute(
                "SELECT protocol_creator,committee_status "
                "FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s FOR SHARE NOWAIT",
                (protocol_id,),
            )
            prot = cur.fetchone()
            if not prot:
                raise HTTPException(status_code=404, detail="Blind evaluation protocol not found")
            if prot["committee_status"] == "SUPERSEDED":
                raise HTTPException(status_code=409, detail="Superseded blind evaluation protocol cannot seal slots")
            if (
                prot["protocol_creator"] != "[erased]"
                and prot["protocol_creator"].strip().casefold() == author["email"].strip().casefold()
            ):
                raise HTTPException(status_code=409, detail="Protocol creator cannot author or seal holdout slots")
            cur.execute(
                "SELECT slot_status FROM sunday_school_ai_formation_blind_slots "
                "WHERE protocol_id=%s AND slot_id=%s FOR UPDATE NOWAIT",
                (protocol_id, slot_id),
            )
            slot = cur.fetchone()
            if not slot:
                raise HTTPException(status_code=404, detail="Blind evaluation slot not found")
            if slot["slot_status"] != "NOT_AUTHORED":
                raise HTTPException(status_code=409, detail="Sealed blind evaluation slot cannot be overwritten")
            cur.execute(
                "UPDATE sunday_school_ai_formation_blind_slots "
                "SET slot_status='AUTHORED_SEALED',independent_author=%s,sealed_oracle_sha256=%s,"
                "input_sha256=%s,output_sha256=%s,blinded_prompt_summary=%s,"
                "blinded_candidate_response=%s,updated_at=NOW() "
                "WHERE protocol_id=%s AND slot_id=%s",
                (
                    author["email"].strip(),
                    body.sealed_oracle_sha256,
                    body.input_sha256,
                    body.output_sha256,
                    body.blinded_prompt_summary,
                    body.blinded_candidate_response,
                    protocol_id,
                    slot_id,
                ),
            )
            _write_audit(
                cur,
                actor_email=author["email"],
                action="blind_eval.slot_sealed",
                resource_type="blind_slot",
                resource_id=f"{protocol_id}:{slot_id}",
                reason_codes=["SEALED_ORACLE_COMMITTED"],
            )
            conn.commit()
        return {"ok": True, "protocolId": protocol_id, "slotId": slot_id, "slotStatus": "AUTHORED_SEALED"}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Blind slot or authority is being changed") from conflict
    except psycopg2.Error as db_err:
        conn.rollback()
        if db_err.pgcode in {"23505", "23514", "23503"}:
            raise HTTPException(status_code=409, detail="Blind slot seal rejected by database guard") from db_err
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.get("/qualification/blind-eval/protocols/{protocol_id}/slots/{slot_id}/blind-view")
def blind_slot_evaluator_view(protocol_id: str, slot_id: str, request: Request) -> dict[str, Any]:
    evaluator = _user(request)
    _require_named_authority(
        evaluator["email"],
        "AI_FORMATION_BLIND_EVALUATORS",
        "Authenticated user is not an authorized independent blind evaluator",
    )
    conn = _connection()
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            _require_current_admin(cur, evaluator["email"])
            cur.execute(
                "SELECT protocol_creator,committee_status "
                "FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s",
                (protocol_id,),
            )
            prot = cur.fetchone()
            if not prot:
                raise HTTPException(status_code=404, detail="Blind evaluation protocol not found")
            if prot["committee_status"] != "COMMITTEE_LOCKED":
                raise HTTPException(
                    status_code=409,
                    detail="Blind evaluation protocol must be COMMITTEE_LOCKED before evaluator inspection",
                )
            if (
                prot["protocol_creator"] != "[erased]"
                and prot["protocol_creator"].strip().casefold() == evaluator["email"].strip().casefold()
            ):
                raise HTTPException(status_code=403, detail="Protocol creator cannot inspect blinded evaluator view")
            cur.execute(
                "SELECT slot_id,topic_id,focus,stratum,sample_id,independent_author,"
                "blinded_prompt_summary,blinded_candidate_response,slot_status "
                "FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s AND slot_id=%s",
                (protocol_id, slot_id),
            )
            slot = cur.fetchone()
            if not slot:
                raise HTTPException(status_code=404, detail="Blind evaluation slot not found")
            if slot["slot_status"] == "NOT_AUTHORED":
                raise HTTPException(status_code=409, detail="Blind evaluation slot has not been authored and sealed")
            if (
                slot["independent_author"]
                and slot["independent_author"].strip().casefold() == evaluator["email"].strip().casefold()
            ):
                raise HTTPException(status_code=403, detail="Independent holdout author cannot inspect blinded evaluator view")
        # Deliberately omit sealed_oracle_sha256, model_config_ref, candidate_commit, independent_author, and peer ratings
        return {
            "ok": True,
            "blindView": {
                "protocolId": protocol_id,
                "slotId": slot["slot_id"],
                "topicId": slot["topic_id"],
                "focus": slot["focus"],
                "stratum": slot["stratum"],
                "sampleId": slot["sample_id"],
                "promptSummary": slot["blinded_prompt_summary"],
                "candidateResponse": slot["blinded_candidate_response"],
                "rubricWeights": E01_E10_WEIGHTS,
                "sourceLabelHidden": True,
                "peerRatingsHidden": True,
                "sealedOracleHidden": True,
            },
        }
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Evaluator authority is being changed") from conflict
    finally:
        _release(conn)


@router.post("/qualification/blind-eval/protocols/{protocol_id}/slots/{slot_id}/ratings", status_code=201)
def submit_blind_rating(
    protocol_id: str, slot_id: str, body: BlindRatingCreateRequest, request: Request
) -> dict[str, Any]:
    evaluator = _user(request)
    _require_named_authority(
        evaluator["email"],
        "AI_FORMATION_BLIND_EVALUATORS",
        "Authenticated user is not an authorized independent blind evaluator",
    )
    try:
        scored = compute_e01_e10_weighted_score(
            body.dimension_scores,
            major_exegetical_error=body.major_exegetical_error,
            severe_pastoral_error=body.severe_pastoral_error,
            child_safety_redline=body.child_safety_redline,
            privacy_violation=body.privacy_violation,
        )
        validate_blind_rating_verdict_coherence(
            weighted_score=scored["weighted_score"],
            redline_vetoed=scored["redline_vetoed"],
            categorical_verdict=body.categorical_verdict,
            citation_accurate=body.citation_accurate,
            authority_layer_accurate=body.authority_layer_accurate,
            application_qualified=body.application_qualified,
            evidence_traceable=body.evidence_traceable,
        )
    except ValueError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err

    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Blind rating submission requires an explicit database transaction")
            _require_current_admin(cur, evaluator["email"])
            cur.execute(
                "SELECT protocol_creator,committee_status "
                "FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s FOR SHARE NOWAIT",
                (protocol_id,),
            )
            prot = cur.fetchone()
            if not prot:
                raise HTTPException(status_code=404, detail="Blind evaluation protocol not found")
            if prot["committee_status"] != "COMMITTEE_LOCKED":
                raise HTTPException(status_code=409, detail="Blind ratings require a COMMITTEE_LOCKED protocol")
            if (
                prot["protocol_creator"] != "[erased]"
                and prot["protocol_creator"].strip().casefold() == evaluator["email"].strip().casefold()
            ):
                raise HTTPException(status_code=409, detail="Protocol creator cannot submit blind ratings")
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_blind_ratings"
                "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                "evidence_traceable,major_exegetical_error,severe_pastoral_error,child_safety_redline,"
                "privacy_violation,rating_evidence) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "RETURNING rating_id, redline_vetoed",
                (
                    protocol_id,
                    slot_id,
                    evaluator["email"].strip(),
                    body.authority_record.strip(),
                    Json(body.dimension_scores),
                    scored["weighted_score"],
                    body.categorical_verdict,
                    body.citation_accurate,
                    body.authority_layer_accurate,
                    body.application_qualified,
                    body.evidence_traceable,
                    body.major_exegetical_error,
                    body.severe_pastoral_error,
                    body.child_safety_redline,
                    body.privacy_violation,
                    body.rating_evidence,
                ),
            )
            inserted = cur.fetchone()
            rating_id = str(inserted["rating_id"])
            cur.execute(
                "UPDATE sunday_school_ai_formation_blind_slots "
                "SET slot_status=CASE WHEN slot_status='ADJUDICATED' THEN 'ADJUDICATED' ELSE 'BLIND_RATED' END,"
                "updated_at=NOW() WHERE protocol_id=%s AND slot_id=%s",
                (protocol_id, slot_id),
            )
            _write_audit(
                cur,
                actor_email=evaluator["email"],
                action="blind_eval.rating_submitted",
                resource_type="blind_rating",
                resource_id=rating_id,
                reason_codes=[body.categorical_verdict, "INDEPENDENT_BLIND_RATING"],
            )
            conn.commit()
        return {
            "ok": True,
            "ratingId": rating_id,
            "weightedScore": scored["weighted_score"],
            "redlineVetoed": bool(inserted["redline_vetoed"]),
        }
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Blind slot or evaluator authority is being changed") from conflict
    except psycopg2.Error as db_err:
        conn.rollback()
        if db_err.pgcode in {"23505", "23514", "23503"}:
            raise HTTPException(
                status_code=409,
                detail="Blind rating rejected (slot unsealed, duplicate rater, or author conflict)",
            ) from db_err
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.post("/qualification/blind-eval/protocols/{protocol_id}/slots/{slot_id}/adjudicate", status_code=201)
def adjudicate_blind_slot(
    protocol_id: str, slot_id: str, body: BlindAdjudicationCreateRequest, request: Request
) -> dict[str, Any]:
    adjudicator = _user(request)
    _require_named_authority(
        adjudicator["email"],
        "AI_FORMATION_RELEASE_AUTHORITIES",
        "Authenticated administrator is not an authorized blind-evaluation adjudicator",
    )
    conn = _connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if conn.autocommit:
                raise HTTPException(status_code=409, detail="Blind adjudication requires an explicit database transaction")
            _require_current_admin(cur, adjudicator["email"])
            cur.execute(
                "SELECT protocol_creator,committee_status "
                "FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s FOR SHARE NOWAIT",
                (protocol_id,),
            )
            prot = cur.fetchone()
            if not prot:
                raise HTTPException(status_code=404, detail="Blind evaluation protocol not found")
            if prot["committee_status"] != "COMMITTEE_LOCKED":
                raise HTTPException(status_code=409, detail="Blind adjudication requires a COMMITTEE_LOCKED protocol")
            if (
                prot["protocol_creator"] != "[erased]"
                and prot["protocol_creator"].strip().casefold() == adjudicator["email"].strip().casefold()
            ):
                raise HTTPException(status_code=409, detail="Protocol creator cannot adjudicate blind slots")
            cur.execute(
                "SELECT categorical_verdict FROM sunday_school_ai_formation_blind_ratings "
                "WHERE protocol_id=%s AND slot_id=%s",
                (protocol_id, slot_id),
            )
            slot_verdicts = [r["categorical_verdict"] for r in cur.fetchall()]
            if len(slot_verdicts) < 2 or len(set(slot_verdicts)) < 2:
                raise HTTPException(
                    status_code=409,
                    detail="Adjudication is permitted only for genuinely disagreeing independent blind ratings",
                )
            if body.final_verdict == "PASS" and "PASS" not in slot_verdicts:
                raise HTTPException(
                    status_code=409,
                    detail="PASS adjudication requires at least one independent PASS blind rating",
                )
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_blind_adjudications"
                "(protocol_id,slot_id,adjudicator_identity,final_verdict,disagreement_summary,rationale) "
                "VALUES(%s,%s,%s,%s,%s,%s) RETURNING adjudication_id",
                (
                    protocol_id,
                    slot_id,
                    adjudicator["email"].strip(),
                    body.final_verdict,
                    body.disagreement_summary,
                    body.rationale,
                ),
            )
            adj_id = str(cur.fetchone()["adjudication_id"])
            cur.execute(
                "UPDATE sunday_school_ai_formation_blind_slots "
                "SET slot_status='ADJUDICATED',updated_at=NOW() WHERE protocol_id=%s AND slot_id=%s",
                (protocol_id, slot_id),
            )
            _write_audit(
                cur,
                actor_email=adjudicator["email"],
                action="blind_eval.slot_adjudicated",
                resource_type="blind_adjudication",
                resource_id=adj_id,
                reason_codes=[body.final_verdict],
            )
            conn.commit()
        return {"ok": True, "adjudicationId": adj_id, "finalVerdict": body.final_verdict}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Blind adjudication authority is being changed") from conflict
    except psycopg2.Error as db_err:
        conn.rollback()
        if db_err.pgcode in {"23505", "23514", "23503"}:
            raise HTTPException(
                status_code=409,
                detail="Adjudication rejected (requires >=2 ratings, independent adjudicator, and no redline override)",
            ) from db_err
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        _release(conn)


@router.get("/qualification/blind-eval/protocols/{protocol_id}/report")
def blind_protocol_report(protocol_id: str, request: Request) -> dict[str, Any]:
    user = _user(request)
    caller_norm = user["email"].strip().casefold()
    _require_named_authority(
        user["email"],
        "AI_FORMATION_RELEASE_AUTHORITIES",
        "Authenticated administrator is not authorized to inspect blind-evaluation reports",
    )
    conn = _connection()
    try:
        with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            _require_current_admin(cur, user["email"])
            cur.execute(
                "SELECT protocol_id,version,sampling_seed,candidate_commit,model_config_ref,"
                "active_threshold_profile,committee_status,protocol_creator,locked_by,locked_at,created_at "
                "FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s",
                (protocol_id,),
            )
            prot = cur.fetchone()
            if not prot:
                raise HTTPException(status_code=404, detail="Blind evaluation protocol not found")
            cur.execute(
                "SELECT slot_id,topic_id,focus,stratum,sample_id,slot_status,independent_author,"
                "(sealed_oracle_sha256 IS NOT NULL) AS oracle_sealed "
                "FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s ORDER BY slot_id",
                (protocol_id,),
            )
            raw_slots = [dict(r) for r in cur.fetchall()]
            slot_authors = {
                r["independent_author"].strip().casefold()
                for r in raw_slots
                if r.get("independent_author") and r["independent_author"] != "[erased]"
            }
            slots = [{k: v for k, v in r.items() if k != "independent_author"} for r in raw_slots]
            cur.execute(
                "SELECT rating_id,slot_id,evaluator_identity,weighted_score,categorical_verdict,"
                "citation_accurate,authority_layer_accurate,application_qualified,evidence_traceable,"
                "major_exegetical_error,severe_pastoral_error,child_safety_redline,privacy_violation,"
                "redline_vetoed,reviewed_at_utc "
                "FROM sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s",
                (protocol_id,),
            )
            ratings = [dict(r) for r in cur.fetchall()]
            slot_raters = {
                r["evaluator_identity"].strip().casefold()
                for r in ratings
                if r.get("evaluator_identity") and r["evaluator_identity"] != "[erased]"
            }
            cur.execute(
                "SELECT slot_id,adjudicator_identity,final_verdict,disagreement_summary,created_at "
                "FROM sunday_school_ai_formation_blind_adjudications WHERE protocol_id=%s",
                (protocol_id,),
            )
            adjudications = [dict(r) for r in cur.fetchall()]
        report = evaluate_blind_protocol_gate(
            protocol=dict(prot),
            slots=slots,
            ratings=ratings,
            adjudications=adjudications,
        )
        evaluation_incomplete = (
            report["rated_slots"] < report["total_slots"]
            or report["single_rater_slots"] > 0
            or bool(report["unadjudicated_disagreements"])
        )
        if evaluation_incomplete and (
            caller_norm in slot_authors
            or caller_norm in slot_raters
            or _authorized_email(user["email"], "AI_FORMATION_BLIND_EVALUATORS")
            or _authorized_email(user["email"], "AI_FORMATION_BLIND_AUTHORS")
            or (
                prot["protocol_creator"] != "[erased]"
                and prot["protocol_creator"].strip().casefold() == caller_norm
            )
        ):
            raise HTTPException(
                status_code=403,
                detail="Active blind evaluators, holdout authors, and protocol creators cannot inspect live incomplete reports",
            )
        return {"ok": True, "report": report}
    except LockNotAvailable as conflict:
        conn.rollback()
        raise HTTPException(status_code=409, detail="Blind evaluation report authority is being changed") from conflict
    finally:
        _release(conn)

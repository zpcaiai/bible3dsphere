"""Real HTTP/private-PG17.5 GOV-06 / R1-10 300-case runtime adapter verification.

Separates pure schema-mappability verification across all 300 latest + 30 legacy BTPS
teaching cases from live learner runtime execution using authorized non-BTPS synthetic
practice cases, while keeping all 827 BTPS qualification assets 100% blocked.
"""
from __future__ import annotations

import ast
from contextlib import closing, contextmanager
from copy import deepcopy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import uuid

from fastapi import HTTPException
from psycopg2.errors import LockNotAvailable
from psycopg2.extras import Json
import pytest

from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS, required_reviews
from backend.routers import main_extracted_auth_email as auth
import routers.ai_formation as formation
from routers.ai_formation import _REVIEW_AUTHORITY_ENV
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service
from test_context_projection import context as build_context

UNAVAILABLE = "Scenario is no longer available for this learner"
ARCHIVE_PATH = Path("/Users/stephen/Downloads/BTPS-Complete-Codex-Skills-v1.1.0.zip")
RECOVERED_PATH = Path(
    "/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110/db-original-207.json"
)


def _digest(payload: object) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _apply_review_order_sql(cur, sql_path: Path) -> None:
    cur.execute("SELECT current_schema()")
    schema = cur.fetchone()[0]
    sql = sql_path.read_text(encoding="utf-8")
    if schema != "public":
        sql = sql.replace("public.", f"{schema}.").replace("'public'::regnamespace", f"'{schema}'::regnamespace")
    cur.execute(sql)


def _load_all_330_btps_cases(root: Path) -> tuple[dict[tuple[str, int], dict], dict[str, dict]]:
    repo_root = Path(__file__).resolve().parents[3]
    scripts_dir = str(repo_root / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    spec = importlib.util.spec_from_file_location("audit_btps_sources_gov06", repo_root / "scripts/audit_btps_sources.py")
    sources = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sources)
    manifest, supplied = sources.load_source(ARCHIVE_PATH)
    all_payloads = dict(supplied)
    for row in sources.export_rows(RECOVERED_PATH, 207):
        key = sources.identity(row["asset_kind"], row["asset_id"], row["version"])
        all_payloads[key] = row["payload"]
    case_versions = {
        (cid, ver): payload
        for (kind, cid, ver), payload in sorted(all_payloads.items())
        if kind == "cases"
    }
    latest_cases: dict[str, dict] = {}
    for (cid, ver), payload in case_versions.items():
        if cid not in latest_cases or ver > latest_cases[cid]["version"]:
            latest_cases[cid] = payload
    assert len(case_versions) == 330
    assert len(latest_cases) == 300
    return case_versions, latest_cases


def _synthetic_approved_case(
    case_id: str = "SYN-CASE-001",
    *,
    version: int = 1,
    authority: str = "PASTORAL_WISDOM",
    audience: list[str] | None = None,
) -> dict:
    payload = {
        "id": case_id,
        "version": version,
        "title": "合成职场诚实与同事合作练习",
        "domain": "work",
        "topic_id": "SYN-WK01",
        "scenario_variant": "A",
        "source_type": "SYNTHETIC_PRACTICE_FIXTURE",
        "review_status": "APPROVED",
        "publication_allowed": True,
        "authority": authority,
        "risk_review": "STANDARD_REVIEW",
        "safety_disposition": "LEARNER_SAFE_BOUNDED_PRACTICE",
        "facts": ["项目汇报前发现共享表格有一处统计口径偏差"],
        "unknowns": ["偏差是否由上游自动脚本缓存引起、主管是否已知情"],
        "stakeholders": ["组员", "同事", "主管"],
        "principle_ids": ["SYN-TP-truthfulness", "SYN-TP-stewardship"],
        "evidence_refs": ["Ephesians 4:25", "Proverbs 12:22"],
        "counterpoint": "核实事实前不宜仓促归咎个人，应同时保护团队沟通信任。",
        "application_boundary": "诚实核对数据不等于公开羞辱同事；审慎核实不是隐瞒事实",
        "decision_question": "在核实偏差来源与影响范围后，如何选择合宜且尊重同事的行动？",
        "options": [
            {
                "id": "O1",
                "action": "先与相关同事核对原始口径并共同向主管说明修正方案",
                "condition": "在汇报前仍有核对窗口且双方可取得原始日志时优先采用。",
                "uncertainty": "可能需要推迟数分钟提交最终页，需提前告知日程。",
            },
            {
                "id": "O2",
                "action": "在会议中先标注该指标待复核并会后提交书面更正",
                "condition": "当汇报已开始且暂时无法确认上游脚本状态时采用。",
                "uncertainty": "现场可能追问细节，需要明确区分已知事实与待核实项。",
            },
        ],
        "reflection_questions": [
            "哪些是已确认的事实，哪些仍是待核实的假设？",
            "如何在持守诚实的同时避免把审慎判断夸大为绝对定论？",
        ],
        "practice_suggestion": "仅在安全且自愿的前提下记录一次事实与假设区分练习；可随时跳过。",
        "learning_levels": ["L1", "L2", "L3", "L4"],
        "review_requirements": ["THEOLOGY", "PASTORAL", "CHILD_SAFETY", "PRIVACY_RIGHTS", "CONTENT_QUALITY"],
    }
    if audience is not None:
        payload["audience"] = audience
    return payload


@pytest.fixture(scope="module")
def case_runtime_service(service, scenario_service):
    client, database, namespace = service
    root = Path(__file__).resolve().parents[2]
    if "_is_current_admin" not in namespace:
        main_path = root / "main.py"
        nodes = [
            node
            for node in ast.parse(main_path.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name == "_is_current_admin"
        ]
        assert len(nodes) == 1
        namespace["LockNotAvailable"] = LockNotAvailable
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(main_path), "exec"), namespace)
    up_path = sorted((root / "migrations").glob("*_btps_r1_review_order.sql"))[0]
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute((root / "migrations/0241_ai_formation_five_role_content_review.sql").read_text())
        _apply_review_order_sql(cur, up_path)
        # Retire baseline seed row during this module so scenario lists reflect exact case fixtures under test
        cur.execute(
            "UPDATE sunday_school_ai_formation_content SET retired_at=NOW() "
            "WHERE id='sunday-school.ai-formation.batch-10.scenario-runtime-scenarios.seed' AND retired_at IS NULL"
        )
        conn.commit()
    try:
        yield client, database, namespace, root
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET retired_at=NULL "
                "WHERE id='sunday-school.ai-formation.batch-10.scenario-runtime-scenarios.seed'"
            )
            conn.commit()


@pytest.fixture(scope="module")
def actors(case_runtime_service):
    client, database, _ns, _root = case_runtime_service
    os.environ["SUNDAY_SCHOOL_AI_FORMATION_ENABLED"] = "true"
    roles = required_reviews("10")
    team: dict[str, tuple[str, dict[str, str]]] = {}
    for role in roles:
        auth.limiter._storage.reset()
        resp, acc = register(client, "bearer")
        assert resp.status_code == 200
        team[role] = (acc["email"], {"Authorization": "Bearer " + resp.json()["token"]})
    auth.limiter._storage.reset()
    pub_resp, pub_acc = register(client, "bearer")
    assert pub_resp.status_code == 200
    publisher = (pub_acc["email"], {"Authorization": "Bearer " + pub_resp.json()["token"]})

    learners: dict[str, tuple[str, dict[str, str], str]] = {}
    for key, (age_band, role_name) in {
        "adult_learner": ("adult", "learner"),
        "adult_parent": ("adult", "parent"),
        "teen_learner": ("13_15", "learner"),
    }.items():
        auth.limiter._storage.reset()
        lresp, lacc = register(client, "bearer")
        assert lresp.status_code == 200
        lheaders = {"Authorization": "Bearer " + lresp.json()["token"]}
        ctx_payload = build_context(age_band)
        ctx_payload["role"] = role_name
        cresp = client.post(
            f"{BASE}/records",
            headers=lheaders,
            json={
                "record_type": "learner_context",
                "payload": ctx_payload,
                "idempotency_key": f"ctx-{key}-{uuid.uuid4().hex[:8]}",
                "retention_days": 30,
            },
        )
        assert cresp.status_code == 201, cresp.text
        learners[key] = (lacc["email"], lheaders, cresp.json()["record"]["id"])

    with closing(database()) as conn, conn.cursor() as cur:
        for email, _ in [*team.values(), publisher]:
            cur.execute("UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s", (email,))
        conn.commit()
    client.cookies.clear()
    return team, publisher, learners


def _configure_env(monkeypatch, team: dict[str, tuple[str, dict[str, str]]], publisher_email: str) -> None:
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    for role, (email, _) in team.items():
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role], email)
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", publisher_email)


def _emit_postimage(database, label: str, content_id: str, version: str) -> dict:
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        cur.execute(
            "SELECT review_status,published_at::text,retired_at::text,content_sha256 "
            "FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s",
            (content_id, version),
        )
        row = cur.fetchone()
        state = {
            "review_status": row[0] if row else None,
            "published_at": row[1] if row else None,
            "retired_at": row[2] if row else None,
            "content_sha256": row[3] if row else None,
        }
    digest = _digest(state)
    print(
        "GOV06_CASE_POSTIMAGE "
        + json.dumps({"label": label, "backend_pid": pid, "sha256": digest, "state": state}, sort_keys=True),
        flush=True,
    )
    return state


@contextmanager
def _inserted_case_row(
    database,
    *,
    content_id: str,
    version: str,
    content_kind: str = "practice-case",
    age_bands: object = ("adult",),
    payload: object,
    provenance: object = None,
    review_status: str = "theology_review",
    published: bool = False,
    content_sha256_override: str | None = None,
):
    prov = (
        provenance
        if provenance is not None
        else [{"kind": "synthetic_curriculum", "qualification_only": False, "publication_allowed": True}]
    )
    digest = content_sha256_override or _digest(payload)
    ages_val = list(age_bands) if isinstance(age_bands, tuple) else age_bands
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content"
            "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
            "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by,published_at) "
            "VALUES(%s,'10',%s,%s,%s,'PASTORAL_WISDOM',%s,%s,%s,%s,%s,'curriculum.author@example.invalid',"
            "CASE WHEN %s THEN NOW() ELSE NULL END)",
            (
                content_id,
                content_kind,
                version,
                digest,
                review_status,
                Json(required_reviews("10")),
                Json(ages_val),
                Json(payload),
                Json(prov),
                published,
            ),
        )
        conn.commit()
    try:
        yield content_id, version, digest
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (f"{content_id}@{version}",))
            cur.execute(
                "DELETE FROM sunday_school_ai_formation_content_reviews WHERE content_id=%s AND content_version=%s",
                (content_id, version),
            )
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s", (content_id, version))
            conn.commit()


def test_all_300_latest_and_30_legacy_btps_cases_map_without_authority_inflation_or_live_release(
    case_runtime_service,
):
    _client, database, _ns, root = case_runtime_service
    case_versions, latest_cases = _load_all_330_btps_cases(root)
    assert hasattr(formation, "project_practice_case_contract"), "project_practice_case_contract helper missing"

    mapped_latest_ids: set[str] = set()
    legacy_v1_checked = 0
    for (cid, ver), raw_case in case_versions.items():
        stripped = {k: v for k, v in raw_case.items() if k != "content_sha256"}
        digest = _digest(stripped)
        assert digest == raw_case["content_sha256"]
        projected = formation.project_practice_case_contract(
            raw_case,
            content_id=f"btps-kae.cases.{cid}",
            content_version=str(ver),
            content_sha256=digest,
            allow_draft_source=True,
        )
        assert projected["id"] == cid.lower()
        assert projected["caseContract"]["caseId"] == cid
        assert projected["contentVersion"] == str(ver)
        assert projected["contentSha256"] == digest
        assert raw_case["facts"][0] in projected["trigger"]
        expected_prompt = raw_case.get("decision_question", raw_case["reflection_questions"][0])
        assert expected_prompt in projected["trigger"]
        assert projected["formationTension"].startswith(f"[{raw_case['authority']}]")
        assert raw_case["application_boundary"] in projected["formationTension"]
        assert raw_case["unknowns"][0] in projected["formationTension"]
        if raw_case["authority"] != "SCRIPTURE_EXPLICIT":
            assert "[SCRIPTURE_EXPLICIT]" not in projected["formationTension"]
        assert projected["safeOutcomes"] == [o["action"] for o in raw_case["options"]]
        contract = projected["caseContract"]
        assert contract["principleIds"] == raw_case["principle_ids"]
        assert contract["evidenceRefs"] == raw_case["evidence_refs"]
        assert len(contract["options"]) >= 1
        if ver == 1 and int(cid.split("-")[1]) <= 30:
            assert contract["legacySchema"] is True
            assert contract["safetyDisposition"] == "LEGACY_SUPERSEDED_NO_LEARNER_RELEASE"
            legacy_v1_checked += 1
        else:
            assert contract["legacySchema"] is False
            assert contract["topicId"] == raw_case["topic_id"]
            assert contract["scenarioVariant"] in {"A", "B", "C"}
            assert contract["learningLevels"] == raw_case["learning_levels"]
        if latest_cases[cid]["version"] == ver:
            mapped_latest_ids.add(cid)

        # Live runtime mode (allow_draft_source=False) MUST reject every unapproved BTPS source payload!
        with pytest.raises(HTTPException) as exc_info:
            formation.project_practice_case_contract(
                raw_case,
                content_id=f"synthetic.nonbtps.{cid}",
                content_version=str(ver),
                content_sha256=_digest(raw_case),
                allow_draft_source=False,
            )
        assert exc_info.value.status_code == 409

    assert len(mapped_latest_ids) == 300
    assert legacy_v1_checked == 30
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        print(
            "GOV06_CASE_POSTIMAGE "
            + json.dumps({"label": "mapped_330_btps_versions", "backend_pid": cur.fetchone()[0], "count": 330}),
            flush=True,
        )


def test_real_btps_case_rows_stay_blocked_across_content_scenarios_sessions_and_publish(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch
):
    client, database, _ns, root = case_runtime_service
    team, (publisher_email, publisher_headers), learners = actors
    _configure_env(monkeypatch, team, publisher_email)
    _, adult_headers, _ = learners["adult_learner"]
    case_versions, _ = _load_all_330_btps_cases(root)
    case_v2 = deepcopy(case_versions[("CASE-001", 2)])

    with _inserted_case_row(
        database,
        content_id="btps-kae.cases.CASE-001",
        version="2",
        content_kind="cases",
        payload=case_v2,
        provenance=[{"kind": "btps_kae", "qualification_only": True, "publication_allowed": False}],
        review_status="approved",
        published=True,
    ) as (cid, ver, digest):
        assert client.get(f"{BASE}/content?batch_id=10", headers=adult_headers).status_code == 409
        assert client.get(f"{BASE}/scenarios", headers=adult_headers).status_code == 409
        start_resp = client.post(
            f"{BASE}/scenarios/sessions",
            headers=adult_headers,
            json={"scenario_id": "case-001", "idempotency_key": f"btps-block-{uuid.uuid4().hex}", "retention_days": 7},
        )
        assert start_resp.status_code == 409
        pub_resp = client.post(
            f"{BASE}/content/{cid}/versions/{ver}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "BTPS_CASE_MUST_NOT_PUBLISH"},
        )
        assert pub_resp.status_code == 409
        _emit_postimage(database, "real_btps_case_blocked", cid, ver)


@pytest.mark.parametrize("collision_kind", ["cases", "scenario-runtime-scenarios.seed"])
def test_learner_routes_reject_ambiguous_scenario_identity(
    case_runtime_service, actors, isolated_rate_limits, collision_kind,
):
    client, database, _, _ = case_runtime_service
    _, _, learners = actors
    email, headers, _ = learners["adult_learner"]
    _, teen_headers, _ = learners["teen_learner"]
    case_id = "SYN-IDENTITY-" + uuid.uuid4().hex[:10].upper()
    scenario_id = case_id.lower()
    original_id = "curriculum.batch10.case." + scenario_id
    collision_id = "curriculum.batch10.collision." + scenario_id
    original = _synthetic_approved_case(case_id)
    if collision_kind == "cases":
        collision = _synthetic_approved_case(scenario_id)
    else:
        collision = {"scenarios": [{
            "id": scenario_id, "title": "Synthetic legacy collision", "trigger": "Synthetic workflow",
            "formation_tension": "Existing-scenario identity collision", "audience": ["adult"],
            "safe_outcomes": ["skip"],
        }]}
    initial_request = {"scenario_id": scenario_id, "idempotency_key": f"unique-{uuid.uuid4().hex}"}
    rejected_request = {"scenario_id": scenario_id, "idempotency_key": f"collision-{uuid.uuid4().hex}"}

    def snapshot():
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT pg_backend_pid(), "
                "ARRAY(SELECT to_jsonb(r) FROM sunday_school_ai_formation_records r "
                "WHERE email=%s AND idempotency_key=ANY(%s) ORDER BY id), "
                "ARRAY(SELECT to_jsonb(a) FROM sunday_school_ai_formation_audit a "
                "WHERE email=%s AND action LIKE 'scenario.%%' ORDER BY id)",
                (email, [initial_request["idempotency_key"], rejected_request["idempotency_key"]], email),
            )
            pid, records, audits = cur.fetchone()
            return pid, {"records": records, "audits": audits}

    with _inserted_case_row(database, content_id=original_id, version="1", payload=original,
                            review_status="approved", published=True):
        opened = client.post(f"{BASE}/scenarios/sessions", headers=headers, json=initial_request)
        assert opened.status_code == 201, opened.text
        assert opened.json()["scenario"]["contentId"] == original_id
        session_id = opened.json()["session"]["id"]
        choice_url = f"{BASE}/scenarios/sessions/{session_id}/choices"
        choice_body = {"choice": "complete", "expected_revision": 1}
        _, before = snapshot()
        with _inserted_case_row(database, content_id=collision_id, version="1", content_kind=collision_kind,
                                payload=collision, review_status="approved", published=True):
            catalog = client.get(f"{BASE}/scenarios", headers=headers)
            start = client.post(f"{BASE}/scenarios/sessions", headers=headers, json=rejected_request)
            choice = client.post(choice_url, headers=headers, json=choice_body)
            teen_catalog = client.get(f"{BASE}/scenarios", headers=teen_headers)
            pid, after = snapshot()
            statuses = [catalog.status_code, start.status_code, choice.status_code]
            print("GOV06_CASE_POSTIMAGE " + json.dumps({
                "label": "scenario_identity_collision_" + collision_kind, "backend_pid": pid,
                "statuses": statuses, "unchanged": after == before,
                "before_sha256": _digest(before), "after_sha256": _digest(after),
            }, sort_keys=True), flush=True)
            assert statuses == [409, 409, 409]
            assert all(response.json() == {"detail": UNAVAILABLE} for response in (catalog, start, choice))
            assert pid > 0 and after == before
            assert teen_catalog.status_code == 200
            assert all(row["id"] != scenario_id for row in teen_catalog.json()["scenarios"])

        resolved = client.get(f"{BASE}/scenarios", headers=headers)
        assert resolved.status_code == 200
        assert [row["contentId"] for row in resolved.json()["scenarios"] if row["id"] == scenario_id] == [original_id]
        retry = client.post(f"{BASE}/scenarios/sessions", headers=headers, json=rejected_request)
        assert retry.status_code == 201 and retry.json()["scenario"]["contentId"] == original_id
        advanced = client.post(choice_url, headers=headers, json=choice_body)
        assert advanced.status_code == 200 and advanced.json()["session"]["revision"] == 2


def test_authorized_non_btps_practice_case_runs_end_to_end_lifecycle_and_auto_retires(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch
):
    client, database, _ns, _root = case_runtime_service
    team, (publisher_email, publisher_headers), learners = actors
    _configure_env(monkeypatch, team, publisher_email)
    adult_email, adult_headers, _ = learners["adult_learner"]
    _, teen_headers, _ = learners["teen_learner"]

    case_id = f"SYN-CASE-{uuid.uuid4().hex[:6].upper()}"
    scenario_id = case_id.lower()
    case_payload = _synthetic_approved_case(case_id, version=1, authority="PASTORAL_WISDOM")
    row_id = f"curriculum.batch10.case.{scenario_id}"

    with _inserted_case_row(
        database,
        content_id=row_id,
        version="1",
        content_kind="practice-case",
        age_bands=("adult",),
        payload=case_payload,
    ) as (cid, ver, digest):
        # Unpublished draft is invisible to learners
        pre_list = client.get(f"{BASE}/scenarios", headers=adult_headers)
        assert pre_list.status_code == 200 and pre_list.json()["scenarios"] == []

        # Six distinct Batch 10 role approvals + independent publisher
        req_roles = required_reviews("10")
        path = f"{BASE}/content/{cid}/versions/{ver}"
        for idx, role in enumerate(req_roles, 1):
            _, rheaders = team[role]
            rresp = client.post(
                f"{path}/reviews",
                headers=rheaders,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                    "note": f"approve-{idx}",
                },
            )
            assert rresp.status_code == 201, rresp.text
            if idx == len(req_roles):
                assert rresp.json()["publishable"] is True

        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "NON_BTPS_PRACTICE_CASE_RELEASE"},
        )
        assert pub.status_code == 200, pub.text

        # Teen learner excluded by age_bands; adult learner receives authority-preserving projection
        teen_list = client.get(f"{BASE}/scenarios", headers=teen_headers)
        assert teen_list.status_code == 200 and teen_list.json()["scenarios"] == []
        teen_start = client.post(
            f"{BASE}/scenarios/sessions",
            headers=teen_headers,
            json={"scenario_id": scenario_id, "idempotency_key": f"teen-{uuid.uuid4().hex}", "retention_days": 7},
        )
        assert teen_start.status_code == 404

        adult_list = client.get(f"{BASE}/scenarios", headers=adult_headers)
        assert adult_list.status_code == 200, adult_list.text
        scenarios = adult_list.json()["scenarios"]
        assert len(scenarios) == 1
        projected = scenarios[0]
        assert projected["id"] == scenario_id
        assert projected["caseContract"]["caseId"] == case_id
        assert projected["contentId"] == cid
        assert projected["contentVersion"] == "1"
        assert projected["contentSha256"] == digest
        assert projected["formationTension"].startswith("[PASTORAL_WISDOM]")
        assert projected["safeOutcomes"] == [o["action"] for o in case_payload["options"]]
        assert projected["caseContract"]["topicId"] == "SYN-WK01"

        idem = f"adult-start-{uuid.uuid4().hex}"
        started = client.post(
            f"{BASE}/scenarios/sessions",
            headers=adult_headers,
            json={"scenario_id": scenario_id, "idempotency_key": idem, "retention_days": 7},
        )
        assert started.status_code == 201, started.text
        assert started.json()["idempotentReplay"] is False
        replay = client.post(
            f"{BASE}/scenarios/sessions",
            headers=adult_headers,
            json={"scenario_id": scenario_id, "idempotency_key": idem, "retention_days": 7},
        )
        assert replay.status_code == 201 and replay.json()["idempotentReplay"] is True
        session_id = started.json()["session"]["id"]

        try:
            rev_num = 1
            for choice in ("observe", "pause", "seek_help", "repair"):
                cresp = client.post(
                    f"{BASE}/scenarios/sessions/{session_id}/choices",
                    headers=adult_headers,
                    json={"choice": choice, "expected_revision": rev_num},
                )
                assert cresp.status_code == 200, cresp.text
                assert cresp.json()["rawFreeTextPersisted"] is False
                assert cresp.json()["personalityProfileGenerated"] is False
                rev_num = cresp.json()["session"]["revision"]

            # Negative re-review auto-retires published case and invalidates active progress while preserving safety_interrupt
            _, theology_headers = team["theology_reviewer"]
            neg = client.post(
                f"{path}/reviews",
                headers=theology_headers,
                json={
                    "reviewer_role": "theology_reviewer",
                    "decision": "request_changes",
                    "content_sha256": digest,
                    "reason_codes": ["BOUNDARY_CLARIFICATION_NEEDED"],
                    "note": "withdraw-case",
                },
            )
            assert neg.status_code == 201

            blocked_progress = client.post(
                f"{BASE}/scenarios/sessions/{session_id}/choices",
                headers=adult_headers,
                json={"choice": "observe", "expected_revision": rev_num},
            )
            assert blocked_progress.status_code == 409
            assert blocked_progress.json() == {"detail": UNAVAILABLE}

            safe_exit = client.post(
                f"{BASE}/scenarios/sessions/{session_id}/choices",
                headers=adult_headers,
                json={"choice": "safety_interrupt", "expected_revision": rev_num},
            )
            assert safe_exit.status_code == 200, safe_exit.text
            assert safe_exit.json()["session"]["status"] == "paused"
            post = _emit_postimage(database, "non_btps_case_e2e_and_retire", cid, ver)
            assert post["published_at"] is None and post["retired_at"] is not None
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (session_id,))
                cur.execute("DELETE FROM sunday_school_ai_formation_records WHERE id=%s AND email=%s", (session_id, adult_email))
                conn.commit()


def test_version_upgrade_and_retirement_prevents_silent_version_fallback(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch
):
    client, database, _ns, _root = case_runtime_service
    team, (publisher_email, publisher_headers), learners = actors
    _configure_env(monkeypatch, team, publisher_email)
    adult_email, adult_headers, _ = learners["adult_learner"]

    case_id = f"SYN-VER-{uuid.uuid4().hex[:6].upper()}"
    scenario_id = case_id.lower()
    row_id = f"curriculum.batch10.cases.{scenario_id}"
    v1_payload = _synthetic_approved_case(case_id, version=1)
    v2_payload = _synthetic_approved_case(case_id, version=2)
    v2_payload["title"] = "合成职场诚实与同事合作练习（第二版）"

    with _inserted_case_row(
        database, content_id=row_id, version="1", content_kind="cases", payload=v1_payload, review_status="approved", published=True
    ), _inserted_case_row(
        database, content_id=row_id, version="2", content_kind="cases", payload=v2_payload, review_status="theology_review", published=False
    ):
        s1 = client.post(
            f"{BASE}/scenarios/sessions",
            headers=adult_headers,
            json={"scenario_id": scenario_id, "idempotency_key": f"v1-{uuid.uuid4().hex}", "retention_days": 7},
        )
        assert s1.status_code == 201, s1.text
        assert s1.json()["session"]["payload_json"]["scenario_version"] == "1"
        sid1 = s1.json()["session"]["id"]

        # Publish v2 and retire v1; session pinned to v1 must NOT fall back to v2 on 'observe'!
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET review_status='approved',published_at=NOW() WHERE id=%s AND version='2'",
                (row_id,),
            )
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET retired_at=NOW() WHERE id=%s AND version='1'",
                (row_id,),
            )
            conn.commit()

        sid2 = None
        try:
            blocked_v1 = client.post(
                f"{BASE}/scenarios/sessions/{sid1}/choices",
                headers=adult_headers,
                json={"choice": "observe", "expected_revision": 1},
            )
            assert blocked_v1.status_code == 409
            assert blocked_v1.json() == {"detail": UNAVAILABLE}

            skip_v1 = client.post(
                f"{BASE}/scenarios/sessions/{sid1}/choices",
                headers=adult_headers,
                json={"choice": "skip", "expected_revision": 1},
            )
            assert skip_v1.status_code == 200

            s2 = client.post(
                f"{BASE}/scenarios/sessions",
                headers=adult_headers,
                json={"scenario_id": scenario_id, "idempotency_key": f"v2-{uuid.uuid4().hex}", "retention_days": 7},
            )
            assert s2.status_code == 201, s2.text
            assert s2.json()["session"]["payload_json"]["scenario_version"] == "2"
            sid2 = s2.json()["session"]["id"]
            _emit_postimage(database, "version_pin_and_retire", row_id, "2")
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                for sid in (sid1, sid2):
                    if sid:
                        cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (sid,))
                        cur.execute("DELETE FROM sunday_school_ai_formation_records WHERE id=%s AND email=%s", (sid, adult_email))
                conn.commit()


def test_case_optional_audience_narrows_role_without_overriding_age_band(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch
):
    client, database, _ns, _root = case_runtime_service
    team, (publisher_email, _), learners = actors
    _configure_env(monkeypatch, team, publisher_email)
    _, adult_learner_headers, _ = learners["adult_learner"]
    _, adult_parent_headers, _ = learners["adult_parent"]
    _, teen_headers, _ = learners["teen_learner"]

    case_id = f"SYN-AUD-{uuid.uuid4().hex[:6].upper()}"
    scenario_id = case_id.lower()
    row_id = f"curriculum.batch10.case.{scenario_id}"
    parent_case = _synthetic_approved_case(case_id, version=1, audience=["parent"])

    with _inserted_case_row(
        database,
        content_id=row_id,
        version="1",
        content_kind="practice-case",
        age_bands=("adult",),
        payload=parent_case,
        review_status="approved",
        published=True,
    ) as (cid, ver, _digest):
        assert client.get(f"{BASE}/scenarios", headers=adult_learner_headers).json()["scenarios"] == []
        assert client.get(f"{BASE}/scenarios", headers=teen_headers).json()["scenarios"] == []
        parent_list = client.get(f"{BASE}/scenarios", headers=adult_parent_headers)
        assert parent_list.status_code == 200
        assert [s["id"] for s in parent_list.json()["scenarios"]] == [scenario_id]
        _emit_postimage(database, "optional_audience_role_filter", cid, ver)


@pytest.mark.parametrize(
    "defect",
    [
        "hash_tamper",
        "publication_false",
        "draft_status",
        "no_learner_release_disposition",
        "version_bool",
        "invalid_variant",
        "invalid_authority",
        "empty_facts",
        "non_str_unknowns",
        "empty_options",
        "option_missing_uncertainty",
        "duplicate_option_ids",
        "invalid_learning_level",
        "audience_not_list",
        "unicode_digit_version",
        "semver_mismatch",
        "overlong_version",
        "overlong_case_id",
    ],
)
def test_malformed_or_unreleased_case_payloads_fail_closed_across_list_start_and_choice(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, defect
):
    client, database, _ns, _root = case_runtime_service
    team, (publisher_email, _), learners = actors
    _configure_env(monkeypatch, team, publisher_email)
    adult_email, adult_headers, _ = learners["adult_learner"]

    case_id = f"SYN-BAD-{uuid.uuid4().hex[:6].upper()}"
    scenario_id = case_id.lower()
    row_id = f"curriculum.batch10.case.{scenario_id}"
    clean_payload = _synthetic_approved_case(case_id, version=1)

    with _inserted_case_row(
        database,
        content_id=row_id,
        version="1",
        content_kind="practice-case",
        age_bands=("adult",),
        payload=clean_payload,
        review_status="approved",
        published=True,
    ) as (cid, ver, _clean_digest):
        started = client.post(
            f"{BASE}/scenarios/sessions",
            headers=adult_headers,
            json={"scenario_id": scenario_id, "idempotency_key": f"bad-{uuid.uuid4().hex}", "retention_days": 7},
        )
        assert started.status_code == 201, started.text
        sid = started.json()["session"]["id"]
        target_ver = ver
        try:
            mutated = deepcopy(clean_payload)
            override_sha = None
            if defect == "hash_tamper":
                override_sha = "0" * 64
            elif defect == "publication_false":
                mutated["publication_allowed"] = False
            elif defect == "draft_status":
                mutated["review_status"] = "DRAFT"
            elif defect == "no_learner_release_disposition":
                mutated["safety_disposition"] = "REVIEW_REQUIRED_NO_LEARNER_RELEASE"
            elif defect == "version_bool":
                mutated["version"] = True
            elif defect == "invalid_variant":
                mutated["scenario_variant"] = "Z"
            elif defect == "invalid_authority":
                mutated["authority"] = "UNVERIFIED_OPINION"
            elif defect == "empty_facts":
                mutated["facts"] = []
            elif defect == "non_str_unknowns":
                mutated["unknowns"] = [42]
            elif defect == "empty_options":
                mutated["options"] = []
            elif defect == "option_missing_uncertainty":
                del mutated["options"][0]["uncertainty"]
            elif defect == "duplicate_option_ids":
                mutated["options"][1]["id"] = mutated["options"][0]["id"]
            elif defect == "invalid_learning_level":
                mutated["learning_levels"] = ["L9"]
            elif defect == "audience_not_list":
                mutated["audience"] = "adult"
            elif defect == "unicode_digit_version":
                pass
            elif defect == "semver_mismatch":
                pass
            elif defect == "overlong_version":
                pass
            elif defect == "overlong_case_id":
                mutated["id"] = "SYN-" + ("A" * 98)

            new_sha = override_sha or _digest(mutated)
            target_ver = ver
            if defect == "unicode_digit_version":
                target_ver = "\u00b2"
            elif defect == "semver_mismatch":
                target_ver = "2.0.0"
            elif defect == "overlong_version":
                target_ver = "1." + ("0" * 28) + ".0"
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE sunday_school_ai_formation_content SET version=%s,content_json=%s,content_sha256=%s WHERE id=%s AND version=%s",
                    (target_ver, Json(mutated), new_sha, cid, ver),
                )
                conn.commit()

            for resp in (
                client.get(f"{BASE}/scenarios", headers=adult_headers),
                client.post(
                    f"{BASE}/scenarios/sessions",
                    headers=adult_headers,
                    json={"scenario_id": scenario_id, "idempotency_key": f"bad2-{uuid.uuid4().hex}", "retention_days": 7},
                ),
                client.post(
                    f"{BASE}/scenarios/sessions/{sid}/choices",
                    headers=adult_headers,
                    json={"choice": "observe", "expected_revision": 1},
                ),
            ):
                assert resp.status_code == 409, f"Expected 409 for {defect}, got {resp.status_code}: {resp.text}"
                assert resp.json() == {"detail": UNAVAILABLE}
            _emit_postimage(database, f"malformed_{defect}", cid, target_ver)
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s", (cid, target_ver))
                cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (sid,))
                cur.execute("DELETE FROM sunday_school_ai_formation_records WHERE id=%s AND email=%s", (sid, adult_email))
                conn.commit()

"""Reconcile all original work-order identities on a disposable public-schema PG17."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from psycopg2.extensions import make_dsn
from psycopg2.extras import Json, execute_values
import pytest

from public_qualification_support import service, scenario_service, qual_api_service, qualification_index
from test_qualification_and_blind_eval_api import FIVE_CORE_ROLES, _sha

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import run_btps_qualification_automation as automation


@pytest.fixture(scope="module")
def material(qualification_index):
    database = qualification_index["operator_db"]
    with closing(database()) as db, db.cursor() as cur:
        cur.execute("SELECT current_database(),current_schema()")
        name, schema = cur.fetchone()
        assert name.startswith("btps_public_") and schema == "public"
    archive = Path(os.environ["BTPS_V110_ARCHIVE"])
    recovered = Path(os.environ["BTPS_RECOVERED_EXPORT"])
    meta, latest = automation.load_all_latest_payloads(archive, recovered)
    expected = {}
    values = []
    for (kind, asset), (version, digest, payload) in latest.items():
        body = payload if _sha(payload) == digest else {k: v for k, v in payload.items() if k != "content_sha256"}
        assert _sha(body) == digest
        identity = f"btps-kae.{kind}.{asset}"
        assert identity != identity.lower()
        values.append((identity, "10" if kind == "cases" else "09", kind, str(version), digest,
                       Json(body), Json(list(FIVE_CORE_ROLES))))
        for role in FIVE_CORE_ROLES:
            slot = f"WO:{kind}:{asset}:v{version}:{role}"
            expected[slot] = (kind, asset, identity, str(version), digest, role)
    assert len(values) == 827 and len(expected) == len(meta["sources"]["asset_orders"]) == 4135
    with closing(database()) as db, db.cursor() as cur:
        execute_values(
            cur, "INSERT INTO public.sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,content_sha256,content_json,required_reviews_json,"
            "authority_level,review_status,age_bands_json,source_provenance_json,created_by) VALUES %s", values,
            template="(%s,%s,%s,%s,%s,%s,%s,'PASTORAL_WISDOM','theology_review','[\"adult\"]',"
                     "'[{\"qualification_only\":true,\"publication_allowed\":false}]','import@example.invalid')",
        )
        db.commit()
    options = dict(
        archive=archive, recovered=recovered,
        candidate_commit=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        database_url=make_dsn(os.environ["NATIVE_AUTH_TEST_DSN"], dbname=name,
                              options="-csearch_path=public -cstatement_timeout=8000 -clock_timeout=5000"),
    )
    return database, options, expected, meta["sources"]["asset_orders"][-1]


@pytest.fixture
def isolated(material):
    database, *_ = material
    with closing(database()) as db, db.cursor() as cur:
        cur.execute("DELETE FROM public.sunday_school_ai_formation_blind_slots")
        cur.execute("DELETE FROM public.sunday_school_ai_formation_blind_protocols")
        cur.execute("DELETE FROM public.sunday_school_ai_formation_review_work_orders")
        db.commit()
    return material


def _snapshot(database):
    images = {}
    with closing(database()) as db, db.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid, = cur.fetchone()
        for table, key in (("review_work_orders", "slot_id"), ("blind_protocols", "protocol_id"),
                           ("blind_slots", "protocol_id,slot_id"), ("content", "id,version")):
            cur.execute(f"SELECT * FROM public.sunday_school_ai_formation_{table} ORDER BY {key}")
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(",", ":")).encode()
            images[table] = (len(rows), hashlib.sha256(raw).hexdigest())
    assert pid > 0
    print("ORDER_CLI_POSTIMAGE", pid, json.dumps(images, sort_keys=True), flush=True)
    return images


def test_materializes_and_replays_all_original_identifiers(isolated):
    database, options, expected, _ = isolated
    for _ in range(2):
        report = automation.execute_qualification_automation(**options)
        persistence = report["database_persistence"]
        assert persistence["persisted"] and persistence["pg_backend_pid"] > 0
        assert persistence["work_orders_human_approved"] == persistence["blind_ratings_count"] == 0
        assert persistence["blind_slots_persisted"] == 200
        with closing(database()) as db, db.cursor() as cur:
            assert db.get_backend_pid() != persistence["pg_backend_pid"]
            cur.execute(
                "SELECT w.slot_id,w.asset_kind,w.asset_id,w.content_id,w.content_version,w.content_sha256,"
                "w.required_role,c.id,w.is_case_subset,w.assignment_status,w.human_review_id,c.published_at "
                "FROM public.sunday_school_ai_formation_review_work_orders w "
                "LEFT JOIN public.sunday_school_ai_formation_content c ON c.id=w.content_id "
                "AND c.version=w.content_version AND c.content_sha256=w.content_sha256"
            )
            rows = cur.fetchall()
            assert len(rows) == sum(row[7] is not None for row in rows) == 4135
            assert {row[0]: row[1:7] for row in rows} == expected
            assert persistence["work_order_bindings_sha256"] == _sha(sorted(row[:7] for row in rows))
            assert sum(row[8] for row in rows) == 1500
            assert all(row[9:] == ("PENDING_UNASSIGNED", None, None) for row in rows)
        assert _snapshot(database)["review_work_orders"][0] == 4135


@pytest.mark.parametrize("fault", ["unrelated-target", "inconsistent-asset"])
def test_last_same_digest_slot_conflict_rolls_back_entire_cli_batch(isolated, fault):
    database, options, expected, last = isolated
    slot = "WO:{asset_kind}:{asset_id}:v{version}:{required_role}".format(**last)
    kind, asset, identity, version, digest, role = expected[slot]
    with closing(database()) as db, db.cursor() as cur:
        cur.execute(
            "INSERT INTO public.sunday_school_ai_formation_review_work_orders "
            "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,is_case_subset) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
            (slot, kind, asset if fault == "unrelated-target" else "different-asset",
             identity.lower() if fault == "unrelated-target" else identity, version, digest, role, kind == "cases"),
        )
        db.commit()
    before = _snapshot(database)
    assert before["review_work_orders"][0] == 1 and before["blind_protocols"][0] == 0
    with pytest.raises(ValueError, match="work-order slot"):
        automation.execute_qualification_automation(**options)
    assert _snapshot(database) == before

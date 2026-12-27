"""The operator CLI runs only against the disposable PG17 database from the epoch fixture."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import uuid

import psycopg2
from psycopg2 import errors, sql
from psycopg2.extensions import parse_dsn
import pytest

from test_btps_policy_ledger import ROLE, SQL, _active, _state, installed
from test_btps_review_epoch_migration import _apply, _approve, cluster


ENTRY = SQL / "rotate.psql"
ROLES = (
    ROLE, "pastoral_reviewer", "child_safety_reviewer", "rights_reviewer",
    "content_reviewer", "accessibility_reviewer", "release_reviewer",
)


def _psql(dsn, file, fields, *, login=None, password=None, denied=False, wrapped=False, stdin=None):
    assert file in (ENTRY, SQL / "install.sql", SQL / "uninstall_unused.sql", "-")
    assert (file == "-") is (stdin is not None)
    cfg = parse_dsn(dsn)
    assert cfg["dbname"].startswith("btps_epoch_")
    assert cfg["host"].startswith("/") or cfg["host"] in {"::1", "127.0.0.1"}
    target = login or cfg["user"]
    cli = shutil.which("psql")
    assert cli, "Install the native PostgreSQL psql client"
    command = [cli, "-X", "-w", "-qAt", "-v", "VERBOSITY=verbose", "-v", "ON_ERROR_STOP=1"]
    if wrapped:
        command.append("--single-transaction")
    for key, value in fields.items():
        if value is not None:
            command.extend(["--set", f"{key}={value}"])
    command.extend(["--file", str(file)])
    with tempfile.TemporaryDirectory(prefix="btps-policy-") as tmp:
        env = dict(HOME=tmp, PGUSER=target, PGDATABASE=cfg["dbname"], PGHOST=cfg["host"],
                   PGPORT=cfg.get("port", "5432"), PGCONNECT_TIMEOUT="3", LC_ALL="C")
        secret = password or cfg.get("password")
        if secret:
            assert "\n" not in secret and "\r" not in secret
            escaped = secret.replace("\\", "\\\\").replace(":", "\\:")
            passfile = Path(tmp) / "private"
            with os.fdopen(os.open(passfile, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w") as stream:
                stream.write(f"*:{env['PGPORT']}:{cfg['dbname']}:{target}:{escaped}\n")
            env["PGPASSFILE"] = str(passfile)
        with subprocess.Popen(command, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, text=True) as process:
            try:
                output, diagnostic = process.communicate(input=stdin, timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
                raise
        print("BTPS_POLICY_CLI", process.pid, process.returncode)
        assert process.pid > 0 and process.returncode == (3 if denied else 0), diagnostic
        return output, diagnostic


def _invoke(dsn, *, login=None, password=None, denied=False, wrapped=False, **args):
    cfg = parse_dsn(dsn)
    target = login or cfg["user"]
    fields = dict(expected_database=cfg["dbname"], expected_operator=target,
                  reviewer_role=ROLE, expected_revision="INITIAL",
                  operation="enable", change_reference="LOCAL/OP-23")
    fields.update(args)
    output, diagnostic = _psql(dsn, ENTRY, fields, login=login, password=password, denied=denied, wrapped=wrapped)
    if denied:
        assert not output.strip() and diagnostic
        return diagnostic
    assert not diagnostic and len(output.splitlines()) == 1
    receipt = json.loads(output)
    assert receipt["database_name"] == cfg["dbname"] and receipt["operator"] == target
    assert receipt["reviewer_role"] == fields["reviewer_role"]
    assert receipt["change_reference"] == fields["change_reference"]
    assert receipt["enabled"] is (fields["operation"] == "enable")
    assert receipt["previous_revision"] == (None if fields["expected_revision"] == "INITIAL"
                                            else fields["expected_revision"])
    assert receipt["backend_pid"] > 0
    revision = uuid.UUID(receipt["revision"])
    assert revision.version == 4 and str(revision) == receipt["revision"]
    return receipt

def test_fresh_install_cancel_and_reinstall_through_psql(cluster):
    _apply(cluster)
    dsn = cluster[0]
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        for script in ("install.sql", "uninstall_unused.sql", "install.sql"):
            assert _psql(dsn, SQL / script, {}, wrapped=True) == ("", "")
            cur.execute("SELECT to_regnamespace('btps_authority') IS NOT NULL")
            present = script == "install.sql"
            assert cur.fetchone() == (present,)
            if present:
                assert _active(cur) == {}
            conn.commit()
        first = _invoke(dsn)["revision"]
        before = _state(cur)
        conn.commit()
        _, refusal = _psql(dsn, SQL / "uninstall_unused.sql", {}, wrapped=True, denied=True)
        assert "55000" in refusal
        assert _state(cur) == before and _active(cur) == {ROLE: first}


def test_runbook_lists_exact_application_role_bindings():
    from routers.ai_formation import _REVIEW_AUTHORITY_ENV

    book = (SQL / "README.md").read_text(encoding="utf-8")
    pairs = [line.strip("| ").split(" | ") for line in book.splitlines() if " | AI_FORMATION_" in line]
    assert len(pairs) == len(ROLES) and dict(pairs) == _REVIEW_AUTHORITY_ENV
    assert set(ROLES) == set(_REVIEW_AUTHORITY_ENV)


@pytest.mark.parametrize("role", ROLES)
def test_operator_rotates_the_exact_role(installed, role):
    dsn, conn, cur = installed
    first = _invoke(dsn, reviewer_role=role)
    revision = first["revision"]
    assert first["backend_pid"] != conn.get_backend_pid()
    cur.execute("SELECT pg_xact_status(%s::xid8)", (first["transaction_id"],))
    assert cur.fetchone() == ("committed",)
    assert _active(cur) == {role: revision}
    cur.execute("SELECT revision::text,previous_revision,enabled,recorded_by,change_reference "
                "FROM btps_authority.reviewer_history WHERE reviewer_role=%s", (role,))
    assert cur.fetchall() == [(revision, None, True, first["operator"], first["change_reference"])]
    _state(cur)


def test_disabled_head_survives_restore_and_prior_approval_stays_revoked(installed):
    dsn, conn, cur = installed
    initial = _invoke(dsn)["revision"]
    assert _approve(cur, policy=initial)[2] == 1
    conn.commit()
    second = _invoke(dsn, expected_revision=initial)["revision"]
    off = _invoke(dsn, expected_revision=second, operation="disable")["revision"]
    assert _active(cur) == {}
    conn.commit()
    for stale in ("INITIAL", initial, second):
        before = _state(cur)
        error = _invoke(dsn, denied=True, expected_revision=stale)
        assert "23514" in error and "Current reviewer policy changed" in error
        assert _state(cur) == before
    current = _invoke(dsn, expected_revision=off)["revision"]
    assert len({initial, second, off, current}) == 4
    assert _active(cur) == {ROLE: current}
    for stale in (initial, second, off):
        with pytest.raises(errors.CheckViolation, match="Inactive reviewer policy revision"):
            _approve(cur, policy=stale)
        conn.rollback()
    assert _approve(cur, policy=current)[2] == 2
    _state(cur)


@pytest.mark.parametrize(("field", "value"), [
    ("expected_operator", "unrelated_user"), ("expected_database", "unrelated_db"),
    ("reviewer_role", "publisher"), ("expected_revision", None), ("operation", "on"),
    ("operation", ""), ("change_reference", "not a change"), ("change_reference", None),
    ("AUTOCOMMIT", "off"),
])
def test_operator_refuses_ambiguous_scope_and_missing_parameters(installed, field, value):
    dsn, _, cur = installed
    before = _state(cur)
    _invoke(dsn, denied=True, **{field: value})
    assert _state(cur) == before


def test_implicit_outer_transaction_cannot_return_an_uncommitted_receipt(installed):
    dsn, _, cur = installed
    before = _state(cur)
    _invoke(dsn, denied=True, wrapped=True)
    assert _state(cur) == before


def test_parent_must_match_the_canonical_revision_in_the_receipt(installed):
    dsn, _, cur = installed
    first = _invoke(dsn)["revision"]
    before = _state(cur)
    _invoke(dsn, denied=True, expected_revision="{" + first + "}", operation="disable")
    assert _state(cur) == before


def test_operator_cannot_overtake_an_open_decision(installed):
    dsn, conn, cur = installed
    first = _invoke(dsn)["revision"]
    assert _active(cur) == {ROLE: first}
    before = _state(cur)
    conflict = _invoke(dsn, denied=True, expected_revision=first, operation="disable")
    assert "55P03" in conflict and _state(cur) == before
    conn.commit()
    _invoke(dsn, expected_revision=first, operation="disable")
    assert _active(cur) == {}


@pytest.mark.parametrize(("table", "trigger"), [
    ("btps_authority.reviewer_history", "record_policy_rotation"),
    ("btps_authority.reviewer_history", "preserve_policy_history"),
    ("public.sunday_school_ai_formation_content_reviews", "btps_r1_shared_revision"),
    ("public.sunday_school_ai_formation_content_reviews", "btps_r1_review_stamp_epoch"),
])
def test_deactivated_guard_blocks_rotation(installed, table, trigger):
    dsn, conn, cur = installed
    cur.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(
        sql.Identifier(*table.split(".")), sql.Identifier(trigger)))
    conn.commit()
    before = _state(cur)
    _invoke(dsn, denied=True)
    assert _state(cur) == before


def test_actual_policy_reader_login_cannot_activate_a_generation(installed):
    dsn, conn, cur = installed
    reader = "btps_cli_" + uuid.uuid4().hex
    name = sql.Identifier(reader)
    password = secrets.token_hex(24)
    cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(name), (password,))
    conn.commit()
    try:
        grants = """GRANT USAGE ON SCHEMA btps_authority TO :"runtime_role";
GRANT EXECUTE ON FUNCTION btps_authority.current_revisions() TO :"runtime_role";
GRANT SELECT (reviewer_role, revision, previous_revision, enabled)
    ON btps_authority.reviewer_history TO :"runtime_role";
"""
        assert grants in (SQL / "README.md").read_text(encoding="utf-8")
        assert _psql(dsn, "-", {"runtime_role": reader}, wrapped=True, stdin=grants) == ("", "")
        before = _state(cur)
        with closing(psycopg2.connect(dsn, user=reader, password=password)) as ro, ro.cursor() as check:
            assert _active(check) == {}
        rejection = _invoke(dsn, login=reader, password=password, denied=True)
        assert "42501" in rejection and _state(cur) == before
    finally:
        conn.rollback()
        cur.execute(sql.SQL("REVOKE ALL ON FUNCTION btps_authority.current_revisions() FROM {}").format(name))
        cur.execute(sql.SQL("REVOKE ALL ON TABLE btps_authority.reviewer_history FROM {}").format(name))
        cur.execute(sql.SQL("REVOKE ALL ON SCHEMA btps_authority FROM {}").format(name))
        cur.execute(sql.SQL("DROP ROLE {}").format(name))
        conn.commit()

"""Owned public-schema host for unchanged qualification API assertions.

Real production auth helpers, FastAPI/Uvicorn and PG are used. This bounded
development-auth fixture does not establish full application/provider acceptance.
"""
import ast
from contextlib import closing
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import random
import secrets
import socket
import threading
import time
import uuid

from fastapi import FastAPI, HTTPException, Request, Response
import httpx
import psycopg2
from psycopg2 import sql
from psycopg2.extras import RealDictCursor
import pytest
import uvicorn

from core.migrations import run_migrations
from backend.routers import main_extracted_auth_email as auth
from test_choice_boundary import isolated_rate_limits, scenario_service
from test_qualification_and_blind_eval_api import actors, qual_api_service


ROOT = Path(__file__).resolve().parents[2]
CAPSULE = Path('/Volumes/ELMOSWork/btps-public-api-01a23b3f')


@pytest.fixture(scope='module')
def service():
    params = psycopg2.extensions.parse_dsn(os.environ['NATIVE_AUTH_TEST_DSN'])
    sockets = Path(params['host'])
    assert sockets.parent.parent == CAPSULE / 'tmp' and sockets.name == 'sock'
    assert sockets.parent.name.startswith('btps-pg17-')
    assert sockets.stat().st_mode & 0o777 == 0o700
    name = 'btps_public_' + uuid.uuid4().hex
    listener = server = thread = None
    with closing(psycopg2.connect(**params)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute("SELECT current_setting('data_directory'),inet_server_addr(),"
                        "current_setting('server_version_num')::int")
            assert cur.fetchone() == (str(sockets.parent / 'pg'), None, 170005)
            cur.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        subject = dict(params, dbname=name)

        def database():
            return psycopg2.connect(**subject, options='-csearch_path=public -cstatement_timeout=8000 -clock_timeout=5000')

        try:
            tree = ast.parse((ROOT / 'db_schema.py').read_text())
            statements = [n.args[0].value for n in ast.walk(tree)
                          if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                          and n.func.attr == 'execute' and n.args
                          and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)]
            with closing(database()) as conn, conn.cursor() as cur:
                for table in ('users', 'user_tokens', 'security_audit', 'user_roles'):
                    matches = [s for s in statements if f'CREATE TABLE IF NOT EXISTS {table} (' in s]
                    assert len(matches) == 1
                    cur.execute(matches[0])
                cur.execute('ALTER TABLE users ADD COLUMN is_admin BOOLEAN DEFAULT FALSE')
                cur.execute('ALTER TABLE users ADD COLUMN is_banned BOOLEAN DEFAULT FALSE')
                cur.execute((ROOT / 'migrations/0246_account_deletion_requests.sql').read_text())
                conn.commit()

            names = {'_get_user', '_get_user_by_email', '_create_user', '_make_session',
                     '_get_session_user', '_set_session_cookie', '_clear_session_cookie',
                     '_request_is_https', '_security_audit', '_generate_code',
                     '_is_admin', '_invalidate_admin_cache'}
            original = ROOT / 'main.py'
            nodes = [n for n in ast.parse(original.read_text()).body
                     if isinstance(n, ast.FunctionDef) and n.name in names]
            assert {n.name for n in nodes} == names
            namespace = {
                'HTTPException': HTTPException, 'RealDictCursor': RealDictCursor,
                'Request': Request, 'Response': Response, 'json': json, 'secrets': secrets,
                'random': random, 'time': time, 'ipaddress': ipaddress,
                '_SESSION_LOCK': threading.Lock(), '_SESSION_STORE': {},
                '_AUDIT_LOCK': threading.Lock(), '_get_db': database,
                '_release_db': psycopg2.extensions.connection.close,
                'SESSION_COOKIE_NAME': 'biblesphere_session',
                'SESSION_COOKIE_MAX_AGE': 30 * 24 * 3600,
                '_ADMIN_CACHE': {}, '_ADMIN_CACHE_TTL': 300, 'ADMIN_EMAILS': set(),
            }
            exec(compile(ast.Module(body=nodes, type_ignores=[]), str(original), 'exec'), namespace)
            from backend.routers import admin_common
            admin_common._state.update(get_session_user=namespace['_get_session_user'], is_admin=namespace['_is_admin'])
            auth.init_main_extracted_auth_email(
                get_db=database, release_db=namespace['_release_db'],
                get_session_user=namespace['_get_session_user'], get_user=namespace['_get_user'],
                get_user_by_email=namespace['_get_user_by_email'], create_user=namespace['_create_user'],
                make_session=namespace['_make_session'], set_session_cookie=namespace['_set_session_cookie'],
                clear_session_cookie=namespace['_clear_session_cookie'], send_email=None,
                generate_code=namespace['_generate_code'], security_audit=namespace['_security_audit'],
                code_store={}, code_lock=threading.Lock(), session_store=namespace['_SESSION_STORE'],
                session_lock=namespace['_SESSION_LOCK'], session_cookie_name='biblesphere_session',
                smtp_host='', smtp_port=0, smtp_user='', smtp_pass='', sendgrid_api_key='',
                resend_api_key='', allow_dev_auth_code=True, code_ttl_seconds=600,
            )
            app = FastAPI()
            app.state.limiter = auth.limiter
            app.include_router(auth.router)
            namespace['app'] = app
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            server = uvicorn.Server(uvicorn.Config(app, log_level='warning', lifespan='off'))
            thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
            thread.start()
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('SELECT current_database(),current_schema(),pg_backend_pid()')
                dbname, schema, pid = cur.fetchone()
                assert dbname == name and schema == 'public' and pid > 0
            print('PUBLIC_SCHEMA_BINDING ' + json.dumps({'database': name, 'schema': schema, 'backend_pid': pid,
                  'auth_source_sha256': hashlib.sha256(original.read_bytes()).hexdigest()}), flush=True)
            with httpx.Client(base_url=f'http://127.0.0.1:{listener.getsockname()[1]}', timeout=5, trust_env=False) as client:
                yield client, database, namespace
        finally:
            if server is not None:
                server.should_exit = True
            if thread is not None and thread.ident is not None:
                thread.join(timeout=10)
                assert not thread.is_alive()
            if listener is not None:
                listener.close()
            with admin.cursor() as cur:
                cur.execute('SELECT count(*) FROM pg_stat_activity WHERE datname=%s', (name,))
                assert cur.fetchone()[0] == 0, 'Owned public host connections leaked'
                cur.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))


@pytest.fixture(scope='module', autouse=True)
def qualification_index(qual_api_service):
    database = qual_api_service['operator_db']
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT current_database(),current_schema()')
        dbname, schema = cur.fetchone()
        assert dbname.startswith('btps_public_') and schema == 'public'
    # Connection display DSNs may obscure credentials; retain the trusted
    # worker's private transport/authentication and bind the observed database.
    dsn = psycopg2.extensions.make_dsn(
        os.environ['NATIVE_AUTH_TEST_DSN'], dbname=dbname,
        options='-csearch_path=public -cstatement_timeout=8000 -clock_timeout=5000',
    )
    base = Path(os.environ['BTPS_PUBLIC_MIGRATIONS'])
    assert base.parent.parent == CAPSULE and base.parent.name.startswith('public-api-')
    directory = base / dbname
    directory.mkdir(mode=0o700, parents=True)
    source = ROOT / 'migrations/0253_btps_r1_reviewer_uniqueness.sql'
    target = directory / source.name
    target.write_bytes(source.read_bytes())
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert [r.version for r in run_migrations(dsn, directory, strict=True)] == ['0253']
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid(),pg_get_indexdef('public.uq_btps_wo_asset_version_reviewer'::regclass)")
        pid, definition = cur.fetchone()
        cur.execute("SELECT checksum FROM public.schema_migrations WHERE version='0253'")
        assert cur.fetchone() == (digest,) and pid > 0
    print('PUBLIC_0253_INSTALL ' + json.dumps({'database': dbname, 'backend_pid': pid,
          'migration_sha256': digest, 'definition_sha256': hashlib.sha256(definition.encode()).hexdigest()}), flush=True)
    return qual_api_service

"""Observe the actual reader role in an operator-owned disposable PostgreSQL 17 server."""
from contextlib import closing
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import sys
import time

import psycopg2
from psycopg2 import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audit_btps_pg_readback import DATABASE, open_readers
from audit_btps_sources import SourceAuditError

ROLE = 'btps_readback'
ATTRIBUTES = {'CREATEDB': 'rolcreatedb', 'CREATEROLE': 'rolcreaterole', 'REPLICATION': 'rolreplication'}
ROLE_ERROR = 'Expected the exact non-privileged readback role'


def read_probe(socket):
    try:
        with open_readers(socket, 5432, ROLE) as (connections, observations):
            values = []
            for connection in connections:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT id FROM btps_kae_ingest.asset_draft ORDER BY id')
                    values.append([row[0] for row in cursor.fetchall()])
    except SourceAuditError as error:
        return {'status': 'BLOCK', 'reason': str(error)}
    assert values == [[1], [1]]
    return {'status': 'ACCEPTED', 'postimage': values, 'reader_pids': [row['backend_pid'] for row in observations]}


def observe_attributes(admin, socket, expected_status):
    admin.autocommit = True
    with admin.cursor() as cursor:
        cursor.execute("""
            CREATE SCHEMA btps_kae_ingest;
            CREATE TABLE btps_kae_ingest.asset_draft(id int PRIMARY KEY);
            INSERT INTO btps_kae_ingest.asset_draft VALUES (1);
            GRANT USAGE ON SCHEMA btps_kae_ingest TO btps_readback;
            GRANT SELECT ON btps_kae_ingest.asset_draft TO btps_readback;
        """)
        healthy = read_probe(socket)
        assert healthy['status'] == 'ACCEPTED'
        cases = []
        for attribute, column in ATTRIBUTES.items():
            cursor.execute(sql.SQL('ALTER ROLE {} {}').format(sql.Identifier(ROLE), sql.SQL(attribute)))
            try:
                cursor.execute(sql.SQL('SELECT {}, has_table_privilege(%s, %s, %s) FROM pg_roles WHERE rolname = %s')
                               .format(sql.Identifier(column)), (ROLE, 'btps_kae_ingest.asset_draft',
                                                                 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER', ROLE))
                assert cursor.fetchone() == (True, False)
                observed = read_probe(socket)
                assert observed['status'] == expected_status
                if expected_status == 'BLOCK':
                    assert observed['reason'] == ROLE_ERROR
            finally:
                cursor.execute(sql.SQL('ALTER ROLE {} {}').format(sql.Identifier(ROLE), sql.SQL('NO' + attribute)))
            cursor.execute(sql.SQL('SELECT {} FROM pg_roles WHERE rolname = %s').format(sql.Identifier(column)), (ROLE,))
            assert cursor.fetchone() == (False,)
            restored = read_probe(socket)
            assert restored['status'] == 'ACCEPTED' and restored['postimage'] == healthy['postimage']
            cases.append(dict(attribute=attribute, enabled=True, table_write_acl=False, post_revoke_enabled=False,
                              observed=observed, restored=restored))
        return healthy, cases


def main():
    mode, output_arg, scratch_arg, pg_arg = sys.argv[1:]
    assert mode in ('red', 'green') and os.getpgrp() == os.getpid()
    out, scratch, pg = map(Path, (output_arg, scratch_arg, pg_arg))
    assert scratch.resolve() == scratch and (scratch / 'owner').is_file()
    user = pwd.getpwuid(os.geteuid()).pw_name
    assert user.isascii() and user.replace('_', '').replace('-', '').isalnum()
    data, socket = scratch / 'data', scratch / 's'
    socket.mkdir(mode=0o700)
    assert len(os.fsencode(socket / '.s.PGSQL.5432')) < 100
    result = dict(status='NOT_RUN', full_r1_02='NOT_RUN')
    server = None
    try:
        with (out / 'initdb.log').open('xb') as logfile:
            init = subprocess.Popen([str(pg / 'initdb'), '-D', str(data), '--username=' + user,
                                     '--locale-provider=builtin', '--locale=C.UTF-8', '--encoding=UTF8',
                                     '--auth-local=peer', '--auth-host=reject'], stdout=logfile, stderr=subprocess.STDOUT)
            try:
                code = init.wait(timeout=30)
            except subprocess.TimeoutExpired:
                init.kill()
                init.wait(timeout=10)
                raise
            result.update(initdb_pid=init.pid, initdb_exit_code=code)
            assert code == 0
        hba = data / 'pg_hba.conf'
        hba.write_text(f'local {DATABASE} {ROLE} peer map=btps_owned_role\n' + hba.read_text())
        with (data / 'pg_ident.conf').open('a') as ident:
            ident.write(f'btps_owned_role {user} {ROLE}\n')
        with (out / 'postgres.log').open('xb') as logfile:
            server = subprocess.Popen([str(pg / 'postgres'), '-D', str(data), '-k', str(socket), '-h', '',
                                       '-c', 'unix_socket_permissions=0700', '-c', 'shared_buffers=32MB'],
                                      stdout=logfile, stderr=subprocess.STDOUT)
            assert os.getpgid(server.pid) == os.getpgrp()
            result['postmaster_pid'] = server.pid
            opts = dict(host=str(socket), user=user, connect_timeout=2, port=5432)
            connection = None
            deadline = time.monotonic() + 12
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    connection = psycopg2.connect(dbname='postgres', **opts)
                    break
                except psycopg2.OperationalError:
                    time.sleep(0.1)
            assert connection is not None
            with closing(connection):
                connection.autocommit = True
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(DATABASE)))
                    cursor.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS').format(sql.Identifier(ROLE)))
            with closing(psycopg2.connect(dbname=DATABASE, **opts)) as admin:
                healthy, cases = observe_attributes(admin, socket, 'ACCEPTED' if mode == 'red' else 'BLOCK')
                with admin.cursor() as cursor:
                    cursor.execute("SET statement_timeout='25s'")
                    cursor.execute('CHECKPOINT')
            result.update(status='OBSERVED', healthy=healthy, attribute_cases=cases, checkpoint_before_shutdown=True)
    finally:
        if server is not None:
            if server.poll() is None:
                server.send_signal(signal.SIGINT)
            try:
                result['postmaster_exit_code'] = server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                result['shutdown'] = 'UNCONFIRMED'
        with (out / 'worker-result.json').open('x') as stream:
            json.dump(result, stream, indent=2)
            stream.write('\n')
        if server is not None:
            assert result.get('postmaster_exit_code') == 0


if __name__ == '__main__':
    main()

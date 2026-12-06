"""Read-only runtime identity observation; never export a DSN or user rows.

The optional --exec mode preserves the original application command even when
the diagnostic cannot connect. This observation does not approve a DB target.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path

import psycopg2

PREFIX = 'XIAODI_HF_PROBE '


def digest(value):
    return hashlib.sha256(str(value).encode()).hexdigest() if value is not None else None


def _configured_value(value):
    text = (value or '').strip() if isinstance(value, str) else ''
    return text if text and not text.startswith(('your_', 'placeholder')) else ''


def inspect_runtime(environ=None):
    env = os.environ if environ is None else environ
    jdt_dsn = _configured_value(env.get('JDT_DATABASE_URL', ''))
    source = 'JDT_DATABASE_URL' if jdt_dsn else 'DATABASE_URL'
    livekit_url = _configured_value(env.get('LIVEKIT_URL', ''))
    report = {
        'schema': 'xiaodi-runtime-identity/v1', 'readOnly': True,
        'probePid': os.getpid(), 'sourceSha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'spaceId': env.get('SPACE_ID'), 'connectionSource': source,
        'bindingState': 'NOT_ATTESTED', 'runtimeAcceptance': 'NOT_RUN',
        'serviceIdentitySha256': {'livekitUrl': digest(livekit_url) if livekit_url else None},
        'configurationPresent': {name: bool(_configured_value(env.get(name, ''))) for name in [
            'DEEPSEEK_API_KEY', 'ELEVENLABS_API_KEY', 'JDT_ELEVENLABS_VOICE_ID',
            'DEEPGRAM_API_KEY', 'VITE_DEEPGRAM_API_KEY', 'TAVILY_API_KEY',
            'LIVEKIT_URL', 'LIVEKIT_API_KEY', 'LIVEKIT_API_SECRET',
            'DIGITAL_HUMAN_METAPERSON_CLIENT_ID', 'DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET',
            'DIGITAL_HUMAN_ASSET_MANIFEST_JSON',
        ]},
    }
    dsn = jdt_dsn if source == 'JDT_DATABASE_URL' else _configured_value(env.get('DATABASE_URL', ''))
    if not dsn:
        return {**report, 'state': 'DATABASE_NOT_CONFIGURED'}
    conn = None
    try:
        conn = psycopg2.connect(dsn, connect_timeout=5)
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout='5s'")
            cur.execute('''SELECT current_database(),current_schema(),current_user,pg_backend_pid(),
                current_setting('transaction_read_only'),
                (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user),
                (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=%s)''', (conn.info.user,))
            db, schema, role, pid, readonly, effective_bypass, login_bypass = cur.fetchone()
            report.update(state='OBSERVED', backendPid=pid, transactionReadOnly=readonly == 'on',
                identitySha256={
                    'host': digest(conn.info.host), 'port': digest(conn.info.port),
                    'database': digest(db), 'schema': digest(schema),
                    'loginRole': digest(conn.info.user), 'effectiveRole': digest(role),
                }, effectiveRoleBypassesRls=effective_bypass, loginRoleBypassesRls=login_bypass,
                ordinaryRole=effective_bypass is False and login_bypass is False)
            try:
                cur.execute("SELECT to_regclass('schema_migrations')")
                if cur.fetchone()[0] is None:
                    report['migration0250'] = 'LEDGER_MISSING'
                else:
                    cur.execute("SELECT checksum FROM schema_migrations WHERE version='0250'")
                    row = cur.fetchone()
                    report['migration0250'] = {'state': 'PRESENT', 'checksum': row[0]} if row else 'NOT_APPLIED'
            except psycopg2.Error:
                report['migration0250'] = 'UNREADABLE'
        return report
    except Exception:
        return {**report, 'state': 'DATABASE_CHECK_FAILED'}
    finally:
        if conn is not None:
            try:
                conn.rollback()
            finally:
                conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exec', dest='command', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    report = inspect_runtime()
    print(PREFIX + json.dumps(report, sort_keys=True), flush=True)
    if args.command:
        os.execvp(args.command[0], args.command)
    return 0 if report['state'] == 'OBSERVED' else 2


if __name__ == '__main__':
    raise SystemExit(main())

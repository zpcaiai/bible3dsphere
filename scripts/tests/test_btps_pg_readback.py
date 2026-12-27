"""Operator CLI admission boundaries for the PostgreSQL asset reader."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

from audit_btps_pg_readback import validate_socket
from audit_btps_sources import SourceAuditError


class ReadbackSocketAdmissionTest(unittest.TestCase):
    def test_regular_socket_lookalike_is_rejected_through_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve()
            (directory / '.s.PGSQL.5432').touch()
            result = subprocess.run([
                sys.executable, '-B', str(ROOT / 'scripts/audit_btps_pg_readback.py'),
                '--socket-dir', str(directory), '--user', 'reader', '--archive', str(directory / 'archive'),
                '--recovered', str(directory / 'recovered'), '--reference-manifest', str(directory / 'manifest'),
            ], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads(result.stdout)['reason'], 'Expected operator-owned PostgreSQL Unix socket')

    def test_private_socket_admits_local_transport_only(self):
        with tempfile.TemporaryDirectory(dir='/tmp', prefix='btps-sock-') as tmp, socket.socket(socket.AF_UNIX) as sock:
            directory = Path(tmp).resolve()
            sock.bind(str(directory / '.s.PGSQL.5432'))
            with patch.dict('os.environ', {}, clear=True):
                validate_socket(directory, 5432)
            with patch.dict('os.environ', {'PGHOSTADDR': '192.0.2.5'}):
                with self.assertRaisesRegex(SourceAuditError, 'Ambient PostgreSQL routing'):
                    validate_socket(directory, 5432)
            directory.chmod(0o755)
            with self.assertRaisesRegex(SourceAuditError, 'not private and operator-owned'):
                validate_socket(directory, 5432)

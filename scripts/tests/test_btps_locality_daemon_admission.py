"""Exact Linux/rootless daemon policy checks, separate from native R1-09."""
import json
import unittest

from scripts import qualify_btps_locality as locality


def daemon_info(**changes):
    return {'id': 'owned-daemon-id', 'os': 'linux', 'security_options': ['name=seccomp', 'name=rootless'], **changes}


def inspect(info, code=0):
    def command(args, *, check):
        if args != ['info', '--format', locality.DAEMON_INFO_FORMAT] or check:
            raise AssertionError('Daemon inspection must use only the projected info command')
        return code, json.dumps(info)

    return locality.inspect_daemon(command)


class DaemonAdmissionTest(unittest.TestCase):
    def test_linux_with_explicit_rootless_can_reach_probe_gate(self):
        genuine_shape = inspect(daemon_info())
        self.assertEqual(genuine_shape, {'id': 'owned-daemon-id', 'os': 'linux', 'rootless': True,
                                         'status': 'ADMITTED'})
        locality.require_probe_daemon(genuine_shape, genuine_shape)

    def test_linux_rootful_remains_inventory_only(self):
        result = inspect(daemon_info(security_options=['name=seccomp', 'name=userns']))
        self.assertEqual(result['status'], 'ROOTLESS_REQUIRED')
        with self.assertRaisesRegex(RuntimeError, 'LINUX_ROOTLESS_DAEMON_REQUIRED'):
            locality.require_probe_daemon(result, result)

    def test_non_linux_daemon_cannot_admit_a_probe(self):
        result = inspect(daemon_info(os='windows'))
        self.assertEqual(result['status'], 'LINUX_REQUIRED')
        with self.assertRaisesRegex(RuntimeError, 'LINUX_ROOTLESS_DAEMON_REQUIRED'):
            locality.require_probe_daemon(result, result)

    def test_failed_or_malformed_info_cannot_admit_a_probe(self):
        for value, code in (([], 0), (daemon_info(id=''), 0), (daemon_info(id='other daemon'), 0),
                            (daemon_info(os=7), 0), (daemon_info(security_options=None), 0),
                            (daemon_info(security_options=[True]), 0), (daemon_info(), True),
                            (daemon_info(), 1)):
            with self.subTest(value=value, code=code):
                self.assertEqual(inspect(value, code), {'status': 'INCONCLUSIVE'})
        malformed = locality.inspect_daemon(lambda *args, **kwargs: (0, 'not-json'))
        self.assertEqual(malformed, {'status': 'INCONCLUSIVE'})
        with self.assertRaisesRegex(RuntimeError, 'DAEMON_CHANGED_KEEP_FENCE'):
            locality.require_probe_daemon(malformed, malformed)

    def test_exact_rootless_token_and_same_daemon_are_required_at_effect_boundary(self):
        initially = inspect(daemon_info())
        for changed in (daemon_info(id='different-daemon'), daemon_info(os='windows'),
                        daemon_info(security_options=['name=rootless-proxy']),
                        daemon_info(security_options=['name=rootless=false']), []):
            with self.subTest(changed=changed), self.assertRaisesRegex(RuntimeError, 'DAEMON_CHANGED_KEEP_FENCE'):
                locality.require_probe_daemon(initially, inspect(changed))

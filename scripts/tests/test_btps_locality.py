"""Resource-fence and least-privilege contracts; no source runtime claim."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.qualify_btps_locality import (
    IMAGES, MODULES, PROGRAM, confirmed_missing, release_fence, validate_owned, validate_probe,
)
import scripts.qualify_btps_locality as locality

NAME = 'btps-locality-probe-test'
IMAGE = next(iter(IMAGES))


def container():
    return {'Image': IMAGE, 'Name': '/'+NAME,
            'Config': {'User': '65534:65534', 'Labels': {'uk.holiness.btps.locality': 'owner'},
                       'Entrypoint': [IMAGES[IMAGE]], 'Cmd': ['-I', '-S', '-B', '-c', PROGRAM],
                       'WorkingDir': '/tmp'},
            'HostConfig': {'ReadonlyRootfs': True, 'NetworkMode': 'none', 'Privileged': False,
                           'CapDrop': ['ALL'], 'SecurityOpt': ['no-new-privileges:true'],
                           'Binds': None, 'PortBindings': {}, 'Devices': [], 'DeviceRequests': None,
                           'Memory': 536870912, 'NanoCpus': 1000000000, 'PidsLimit': 64},
            'Mounts': [{'Type': 'tmpfs'}]}


class LocalityContractTest(unittest.TestCase):
    def test_changed_entrypoint_command_or_workdir_is_rejected(self):
        for key, value in [('Entrypoint', ['/bin/sh']), ('Cmd', ['-c', 'unapproved']),
                           ('WorkingDir', '/home/runner')]:
            with self.subTest(key=key):
                data = container()
                data['Config'][key] = value
                with self.assertRaisesRegex(ValueError, 'PROGRAM'):
                    validate_owned(data, IMAGE, NAME, 'owner')

    def test_existing_process_fence_prevents_launch_without_rewriting_it(self):
        with tempfile.TemporaryDirectory() as directory:
            fence = Path(directory)/'fence'
            locality.require_unfenced(fence)
            original = b'{"owner":"foreign","owned_groups":[123]}'
            fence.write_bytes(original)
            with self.assertRaisesRegex(RuntimeError, 'PROCESS_FENCE'):
                locality.require_unfenced(fence)
            self.assertEqual(fence.read_bytes(), original)

    def test_exact_missing_output_releases_owned_fence(self):
        for prefix in ['Error response from daemon: No such container: ', 'Error: No such object: ']:
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as directory:
                fence = Path(directory)/'fence'
                fence.write_text('owned')
                release_fence(1, '[]\n'+prefix+NAME+'\n', NAME, fence)
                self.assertFalse(fence.exists())

    def test_unknown_daemon_output_preserves_real_fence_bytes(self):
        errors = ['Cannot connect to the Docker daemon', 'permission denied',
                  'context not found', '', 'No such container: '+NAME,
                  'Error: No such object: another-container',
                  'permission denied\nError: No such object: '+NAME]
        for text in errors:
            with self.subTest(text=text), tempfile.TemporaryDirectory() as directory:
                fence = Path(directory)/'fence'
                original = b'{"owner":"owner","state":"UNKNOWN"}'
                fence.write_bytes(original)
                with self.assertRaisesRegex(RuntimeError, 'KEEP_FENCE'):
                    release_fence(1, text, NAME, fence)
                self.assertEqual(fence.read_bytes(), original)

    def test_success_and_boolean_exit_code_cannot_establish_missing(self):
        text = 'Error: No such object: '+NAME
        for code in [0, True, None]:
            self.assertFalse(confirmed_missing(code, text, NAME))

    def test_exact_policy_accepts_only_declared_owned_container(self):
        validate_owned(container(), IMAGE, NAME, 'owner')
        for field, value in [('Image', 'sha256:unapproved'), ('Name', '/foreign')]:
            data = container()
            data[field] = value
            with self.assertRaises(ValueError):
                validate_owned(data, IMAGE, NAME, 'owner')
        with self.assertRaisesRegex(ValueError, 'OWNER'):
            validate_owned(container(), IMAGE, NAME, 'foreign')

    def test_policy_rejects_broadened_host_and_network_access(self):
        changes = {'ReadonlyRootfs': False, 'NetworkMode': 'host', 'Privileged': True,
                   'CapDrop': [], 'SecurityOpt': [], 'Binds': ['/private:/private'],
                   'PortBindings': {'80/tcp': [{}]}, 'Devices': [{'PathOnHost': '/dev/disk0'}],
                   'DeviceRequests': [{}], 'Memory': 0, 'NanoCpus': 0, 'PidsLimit': -1}
        for key, value in changes.items():
            with self.subTest(key=key):
                data = container()
                data['HostConfig'][key] = value
                with self.assertRaisesRegex(ValueError, 'POLICY'):
                    validate_owned(data, IMAGE, NAME, 'owner')
        data = container()
        data['Mounts'] = [{'Type': 'bind'}]
        with self.assertRaises(ValueError):
            validate_owned(data, IMAGE, NAME, 'owner')

    def test_probe_observation_does_not_coerce_identity_or_module_presence(self):
        value = {'pid': 1, 'uid': 65534, 'python': '3.12', 'modules': dict.fromkeys(MODULES, False)}
        self.assertEqual(validate_probe(value), list(MODULES))
        for field, replacement in [('pid', True), ('uid', 0), ('modules', {'pytest': True})]:
            data = deepcopy(value)
            data[field] = replacement
            with self.assertRaises(ValueError):
                validate_probe(data)
        value['modules']['pytest'] = 1
        with self.assertRaises(ValueError):
            validate_probe(value)

    def test_cli_is_wired_and_refuses_existing_output_without_docker(self):
        script = Path(__file__).resolve().parents[1]/'qualify_btps_locality.py'
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, '-B', str(script), '--output', directory],
                                    capture_output=True, text=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('OUTPUT_MUST_BE_FRESH', result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == '__main__':
    unittest.main()

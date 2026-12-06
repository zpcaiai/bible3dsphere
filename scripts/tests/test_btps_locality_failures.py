"""Unit-only CLI transport doubles; actual filesystem fencing, no native claims."""
import json
from pathlib import Path
import tempfile
import unittest

from scripts.qualify_btps_locality import reconcile_container, inventory, IMAGES
from scripts.tests.test_btps_locality import container, NAME

IMAGE = next(iter(IMAGES))


class ReconciliationTest(unittest.TestCase):
    def test_noncanonical_and_symlink_outputs_fail_before_docker_or_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'inner').mkdir()
            (root/'link').symlink_to(root/'inner', target_is_directory=True)
            for target, message in [(root/'inner/../new', 'NONCANONICAL'),
                                    (root/'link/new', 'SYMLINK'),
                                    (root/'inner', 'FRESH_ABSOLUTE')]:
                with self.subTest(target=target), self.assertRaisesRegex(ValueError, message):
                    inventory(target)
            self.assertFalse((root/'new').exists())
            self.assertFalse((root/'inner/new').exists())

    def test_unknown_or_foreign_inspection_never_removes_fence_or_resource(self):
        foreign = container()
        foreign['Config']['Labels']['uk.holiness.btps.locality'] = 'foreign'
        for code, text in [(1, 'Cannot connect to the Docker daemon'), (1, 'permission denied'),
                           (0, json.dumps([foreign])), (0, '[]')]:
            with self.subTest(code=code, text=text), tempfile.TemporaryDirectory() as directory:
                fence = Path(directory)/'fence'
                original = b'{"owner":"owner","state":"UNKNOWN"}'
                fence.write_bytes(original)
                calls = []

                def daemon():
                    calls.append('daemon')

                def command(args, check=True):
                    calls.append(args)
                    self.assertEqual(args, ['container', 'inspect', NAME])
                    return code, text

                with self.assertRaises((RuntimeError, ValueError, IndexError)):
                    reconcile_container(command, daemon, IMAGE, NAME, 'owner', fence)
                self.assertEqual(fence.read_bytes(), original)
                self.assertEqual(calls, ['daemon', ['container', 'inspect', NAME]])

    def test_changed_daemon_is_rejected_before_inspect_or_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            fence = Path(directory)/'fence'
            fence.write_bytes(b'owned')

            def daemon():
                raise RuntimeError('DAEMON_CHANGED_KEEP_FENCE')

            def command(args, check=True):
                self.fail('Changed daemon must prevent every resource operation')

            with self.assertRaisesRegex(RuntimeError, 'DAEMON_CHANGED'):
                reconcile_container(command, daemon, IMAGE, NAME, 'owner', fence)
            self.assertEqual(fence.read_bytes(), b'owned')

    def test_only_exact_owned_id_is_deleted_and_absence_must_follow(self):
        for missing in [False, True]:
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as directory:
                fence = Path(directory)/'fence'
                fence.write_bytes(b'owned')
                data = container()
                data['Id'] = 'a'*64
                calls = []

                def daemon():
                    calls.append('daemon')

                def command(args, check=True):
                    calls.append(args)
                    if len(calls) == 2:
                        return 0, json.dumps([data])
                    if len(calls) == 3:
                        self.assertEqual(args, ['rm', '--force', data['Id']])
                        return 0, data['Id']
                    self.assertEqual(args, ['container', 'inspect', NAME])
                    return 1, ('[]\nError: No such object: '+NAME if missing else 'permission denied')

                if missing:
                    reconcile_container(command, daemon, IMAGE, NAME, 'owner', fence)
                    self.assertFalse(fence.exists())
                else:
                    with self.assertRaisesRegex(RuntimeError, 'KEEP_FENCE'):
                        reconcile_container(command, daemon, IMAGE, NAME, 'owner', fence)
                    self.assertEqual(fence.read_bytes(), b'owned')
                self.assertEqual(len(calls), 4)


if __name__ == '__main__':
    unittest.main()

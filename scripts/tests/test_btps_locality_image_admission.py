"""Exact cached-image admission and inspection failure classification."""
import json
import unittest

from scripts import qualify_btps_locality as locality

IMAGE = next(iter(locality.IMAGES))


class ImageAdmissionTest(unittest.TestCase):
    def test_image_inspection_accepts_only_the_exact_linux_image_without_volumes(self):
        valid = {'Id': IMAGE, 'Os': 'linux', 'Architecture': 'arm64', 'Config': {'Volumes': None}}
        calls = []

        def inspect(args, *, check):
            calls.append((args, check))
            return 0, json.dumps([valid])

        self.assertEqual(locality.inspect_image(inspect, IMAGE), {
            'image': IMAGE, 'exit_code': 0, 'status': 'ADMITTED', 'architecture': 'arm64',
        })
        self.assertEqual(calls, [(['image', 'inspect', IMAGE], False)])
        for field, value in [('Id', 'sha256:foreign'), ('Os', 'windows'), ('Architecture', ''),
                             ('Config', None), ('Config', {'Volumes': {'/data': {}}}),
                             ('Config', {'Volumes': False})]:
            with self.subTest(field=field, value=value):
                candidate = {**valid, field: value}
                row = locality.inspect_image(lambda *a, **k: (0, json.dumps([candidate])), IMAGE)
                self.assertEqual(row['status'], 'REJECTED_POLICY')
                self.assertNotIn('architecture', row)

    def test_image_absence_requires_exact_image_and_docker_error(self):
        missing = 'Error response from daemon: No such image: '+IMAGE
        for code, output, expected in [
            (1, missing, 'MISSING'), (1, '[]\n'+missing+'\n', 'MISSING'),
            (1, 'permission denied\n'+missing, 'INCONCLUSIVE'), (1, 'cannot connect', 'INCONCLUSIVE'),
            (1, missing+'-other', 'INCONCLUSIVE'), (2, missing, 'INCONCLUSIVE'),
            (True, missing, 'INCONCLUSIVE'), (None, '', 'INCONCLUSIVE'),
            (0, missing, 'INCONCLUSIVE'), (0, '{}', 'INCONCLUSIVE'),
            (0, '[null]', 'INCONCLUSIVE'), (0, '[{}, {}]', 'INCONCLUSIVE'),
        ]:
            with self.subTest(code=code, output=output):
                row = locality.inspect_image(lambda *a, **k: (code, output), IMAGE)
                self.assertEqual(row, {'image': IMAGE, 'exit_code': code, 'status': expected})

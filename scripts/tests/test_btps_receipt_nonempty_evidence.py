"""Synthetic structural controls for empty and nonempty gate artifacts."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_btps_execution_receipt import structure_fixture
from audit_btps_execution_receipt import check


PROGRAM = Path(__file__).resolve().parents[1] / 'audit_btps_execution_receipt.py'
EMPTY_PROBLEM = 'R1-09:NONEMPTY_VERIFIED_ARTIFACT_REQUIRED'


def stderr_file(root):
    name = 'stderr.log'
    (root / name).write_bytes(b'')
    return {'path': name, 'sha256': hashlib.sha256(b'').hexdigest(), 'byte_count': 0}


def test_cli_blocks_gate_with_only_digest_matched_empty_file(tmp_path):
    root = tmp_path.resolve()
    receipt = structure_fixture(root)
    receipt['gates'][8]['artifacts'] = [stderr_file(root)]
    candidate = root / 'receipt.json'
    candidate.write_text(json.dumps(receipt), encoding='utf-8')
    result = subprocess.run([sys.executable, '-B', str(PROGRAM), str(candidate)],
                            capture_output=True, text=True, timeout=20)
    report = json.loads(result.stdout)
    assert result.returncode == 2
    assert report['structural_result'] == 'BLOCK'
    assert report['problems'] == [EMPTY_PROBLEM]
    assert report['gate_denominator'] == 14
    assert report['release_gate'] == 'BLOCK'


def test_empty_stderr_can_accompany_a_verified_nonempty_file(tmp_path):
    root = tmp_path.resolve()
    receipt = structure_fixture(root)
    gate = receipt['gates'][8]
    gate['artifacts'].insert(0, stderr_file(root))
    report = check(receipt, root)
    assert report['structural_result'] == 'ELIGIBLE_FOR_INDEPENDENT_REVIEW'
    assert report['problems'] == []
    assert report['artifact_files_checked'] == 15
    assert report['execution_authentication'] == 'NOT_PERFORMED'
    assert report['release_gate'] == 'BLOCK'


@pytest.mark.parametrize(('attribute', 'submitted', 'problem'), [
    ('sha256', '0' * 64, 'R1-09:ARTIFACT_DIGEST_MISMATCH'),
    ('byte_count', 0, 'R1-09:ARTIFACT_BYTE_COUNT_MISMATCH'),
])
def test_nonempty_bytes_count_only_after_digest_and_declared_size_match(tmp_path, attribute, submitted, problem):
    root = tmp_path.resolve()
    receipt = structure_fixture(root)
    gate = receipt['gates'][8]
    gate['artifacts'][0][attribute] = submitted
    gate['artifacts'].append(stderr_file(root))
    report = check(receipt, root)
    assert report['structural_result'] == 'BLOCK'
    assert report['problems'] == [problem, EMPTY_PROBLEM]

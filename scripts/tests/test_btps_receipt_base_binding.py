"""Check the original R1 baseline at both receipt entry points."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_btps_execution_receipt import structure_fixture
from audit_btps_execution_receipt import check


ROOT = Path(__file__).resolve().parents[2]
SOURCE_BASE_COMMIT = "1c85c2d02cc23d50815d7e09f04a81a78d1fe41f"


@pytest.mark.parametrize(
    ("fields", "problems"),
    [
        pytest.param({"base_commit": SOURCE_BASE_COMMIT}, [], id="original"),
        pytest.param({"base_commit": "f" * 40}, ["BASE_COMMIT_MISMATCH"], id="wrong"),
        pytest.param({"base_commit": SOURCE_BASE_COMMIT.upper()}, ["BASE_SHA_REQUIRED"], id="uppercase"),
        pytest.param({"base_commit": SOURCE_BASE_COMMIT[:-1]}, ["BASE_SHA_REQUIRED"], id="short"),
        pytest.param({"base_commit": None}, ["BASE_SHA_REQUIRED"], id="null"),
        pytest.param({"base_commit": True}, ["BASE_SHA_REQUIRED"], id="boolean"),
        pytest.param({}, ["BASE_SHA_REQUIRED"], id="absent"),
    ],
)
def test_base_commit_validation(tmp_path, fields, problems):
    root = tmp_path.resolve()
    receipt = structure_fixture(root)
    receipt.pop("base_commit")
    receipt.update(fields)

    result = check(receipt, root)

    assert result["problems"] == problems
    assert result["structural_result"] == ("BLOCK" if problems else "ELIGIBLE_FOR_INDEPENDENT_REVIEW")
    assert result["gate_denominator"] == result["artifact_files_checked"] == 14
    assert result["release_gate"] == "BLOCK"


@pytest.mark.parametrize(
    ("baseline", "problems", "exit_code"),
    [
        pytest.param(SOURCE_BASE_COMMIT, [], 0, id="original"),
        pytest.param("f" * 40, ["BASE_COMMIT_MISMATCH"], 2, id="wrong"),
        pytest.param(SOURCE_BASE_COMMIT.upper(), ["BASE_SHA_REQUIRED"], 2, id="uppercase"),
    ],
)
def test_cli_binds_original_source_baseline(tmp_path, baseline, problems, exit_code):
    root = tmp_path.resolve()
    receipt = structure_fixture(root)
    receipt["base_commit"] = baseline
    raw = json.dumps(receipt).encode("utf-8")
    submitted = root / "receipt.json"
    submitted.write_bytes(raw)
    program = os.environ.get("BTPS_RECEIPT_BASE_TEST_PROGRAM", str(ROOT / "scripts/audit_btps_execution_receipt.py"))

    run = subprocess.run(
        [sys.executable, "-B", program, str(submitted), "--evidence-root", str(root)],
        capture_output=True, text=True, timeout=20,
    )

    assert run.returncode == exit_code, run.stderr
    result = json.loads(run.stdout)
    assert result["problems"] == problems
    assert result["structural_result"] == ("BLOCK" if problems else "ELIGIBLE_FOR_INDEPENDENT_REVIEW")
    assert result["receipt_sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["receipt_byte_count"] == len(raw)
    assert result["gate_denominator"] == result["artifact_files_checked"] == 14
    assert result["execution_authentication"] == "NOT_PERFORMED"
    assert result["independent_acceptance"] == "NOT_VERIFIED"
    assert result["release_gate"] == "BLOCK"

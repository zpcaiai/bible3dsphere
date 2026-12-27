"""Operator evidence must identify both directions of the rehearsed SQL."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts import generate_ai_formation_local_evidence as evidence
from scripts import verify_ai_formation_migrations as module
from scripts import verify_full_postgis_migration_chain as full


pytestmark = pytest.mark.no_db
REQUIRED = [*module.FORWARD, *module.ROLLBACK, evidence.BACKEND / "core" / "migrations.py"]


def test_evidence_exactly_covers_the_operator_chain():
    files = evidence.artifact_files()
    sql = [path for path in files if path.is_relative_to(evidence.BACKEND / "migrations")]
    assert len(sql) == 16
    assert set(sql) == set(module.FORWARD + module.ROLLBACK)
    assert [p.name[:4] for p in module.FORWARD] == list(full.AI_MIGRATION_VERSIONS)
    assert [p.name[:4] for p in module.ROLLBACK] == list(reversed(full.AI_MIGRATION_VERSIONS))
    assert all(path.is_file() and files.count(path) == 1 for path in REQUIRED)


def _standalone(backend: Path) -> dict:
    report = backend.parent / "observed.json"
    if report.exists():
        report.unlink()
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(backend / "scripts" / Path(evidence.__file__).name),
         "--output", str(report)],
        capture_output=True, text=True, cwd=backend.parent, timeout=25,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(report.read_bytes())
    assert payload["certificationStatus"] == "NOT_CERTIFIED"
    assert payload["automatedApproval"] is False and payload["humanReleaseDecisionRequired"] is True
    assert payload["localGateExecutionRequested"] is False
    assert len(payload["evidence"]) == len(evidence.GATES) == 10
    assert all(item["result"] == "not_run" and item["humanReviewer"] is None
               and item["evidenceSha256"] is None for item in payload["evidence"])
    assert len({item["artifactSha256"] for item in payload["evidence"]}) == 1
    return payload


def _copy_input(backend: Path, source: Path) -> Path:
    target = backend / source.relative_to(evidence.BACKEND)
    target.parent.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copyfile(source, target))


@pytest.mark.parametrize("source", [*module.FORWARD[-2:], *module.ROLLBACK[:2], REQUIRED[-1]],
                         ids=lambda path: path.name)
def test_missing_changed_and_restored_operator_bytes_are_distinct(tmp_path, source):
    backend = tmp_path / "backend"
    _copy_input(backend, Path(evidence.__file__))
    target = _copy_input(backend, source)
    raw = target.read_bytes()
    original = _standalone(backend)
    assert original["artifactFilesPresent"] == 2
    target.write_bytes(raw + b"\n")
    different = _standalone(backend)
    target.unlink()
    missing = _standalone(backend)
    assert missing["artifactFilesPresent"] == 1
    assert "backend/" + source.relative_to(evidence.BACKEND).as_posix() in missing["missingArtifactFiles"]
    target.write_bytes(raw)
    restored = _standalone(backend)
    digests = [r["evidence"][0]["artifactSha256"] for r in (original, different, missing, restored)]
    assert len(set(digests[:3])) == 3 and digests[0] == digests[-1]


def test_report_matches_independently_framed_checkout_bytes():
    files = evidence.artifact_files()
    digest = hashlib.sha256()
    for path in files:
        if path.is_relative_to(evidence.BACKEND):
            name = "backend/" + path.relative_to(evidence.BACKEND).as_posix()
        else:
            name = "web/" + path.relative_to(evidence.WEB).as_posix()
        record = b"present\x00" + path.read_bytes() if path.is_file() else b"missing\x00"
        digest.update(name.encode("utf-8") + b"\x00" + record + b"\x00")
    report, failed = evidence.build_report(run_local_gates=False, database_url=None)
    assert not failed
    assert report["artifactFileCount"] == len(files)
    assert report["artifactFilesPresent"] == sum(p.is_file() for p in files)
    assert {row["artifactSha256"] for row in report["evidence"]} == {digest.hexdigest()}

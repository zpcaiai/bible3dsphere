"""Read-only byte audit of pinned BTPS v1.1 sources and explicit DB exports.

This CLI never imports archive programs, connects to a database, changes content,
or grants review/publication authority. A matching hash proves byte identity only.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import zipfile

ARCHIVE_SHA256 = "cc2a63610106e008f8b28d41f4ab4fc213de52344e15f307b6c089692aaf46fa"
PREFIX = "BTPS-Complete-Codex-Skills-v1.1.0/"
ASSETS = PREFIX + ".agents/skills/btps-r1-orchestrator/assets/historical-evidence/recovered-pre-r1/"
KINDS = {"cases": 330, "character-events": 100, "concepts": 50, "conflicts": 50,
         "courses": 20, "legacy-character-profiles": 7, "misuses": 100,
         "principles": 100, "topics": 100}
SUPPLIED = {"cases": 300, "character-events": 100, "conflicts": 50,
            "misuses": 100, "principles": 100}
MAX_BYTES = 4 * 1024 * 1024


class SourceAuditError(ValueError):
    """Source or export cannot establish the claimed byte identity."""


def require(condition, message):
    if not condition:
        raise SourceAuditError(message)


def read_bytes(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size <= MAX_BYTES, "Unsafe input size/type")
        data = stream.read(MAX_BYTES + 1)
        after = os.fstat(stream.fileno())
    require(len(data) <= MAX_BYTES, "Input grew beyond limit")
    identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    require(len(data) == info.st_size and identity(info) == identity(after),
            "Source input changed while reading")
    return data


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def reject_constant(value):
    raise SourceAuditError("Non-finite JSON number: " + value)


def parse_json(data):
    return json.loads(data, object_pairs_hook=unique_object, parse_constant=reject_constant)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def valid_digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def identity(kind, asset_id, version):
    require(kind in KINDS and isinstance(asset_id, str) and bool(asset_id), "Unknown asset identity")
    require(type(version) is int and version >= 1, "Version must be a positive integer")
    return kind, asset_id, version


def check_payload(key, payload, expected):
    require(isinstance(payload, dict), "Payload must be an object")
    require(identity(key[0], payload.get("id"), payload.get("version", 1)) == key, "Payload identity mismatch")
    canonical = json.dumps({k: v for k, v in payload.items() if k != "content_sha256"},
                           ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    actual = digest(canonical.encode("utf-8"))
    require(actual == expected and payload.get("content_sha256", actual) == actual, "Payload hash mismatch")
    require(payload.get("review_status") == "DRAFT", "Source is not an unapproved draft")
    if "publication_allowed" in payload:
        require(payload["publication_allowed"] is False, "Source publication flag is not false")
    else:
        require(key[0] in {"topics", "legacy-character-profiles"}, "Unexpected missing publication flag")


def load_source(archive):
    raw = read_bytes(archive)
    require(len(raw) == 557522 and digest(raw) == ARCHIVE_SHA256, "Pinned archive mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as source:
        names = source.namelist()
        require(len(names) == len(set(names)), "Duplicate ZIP member")
        for entry in source.infolist():
            path = PurePosixPath(entry.filename)
            require(not path.is_absolute() and ".." not in path.parts and "\\" not in entry.filename,
                    "Unsafe ZIP path")
            require(entry.file_size <= MAX_BYTES, "Oversized ZIP member")
        checksums = source.read(PREFIX + "SHA256SUMS").decode().splitlines()
        require(len(checksums) == 85, "Unexpected checksum denominator")
        checked = set()
        for row in checksums:
            checksum, name = row.split(None, 1)
            name = PREFIX + name.lstrip("*")
            require(name not in checked and digest(source.read(name)) == checksum, "ZIP checksum mismatch")
            checked.add(name)
        manifest = {}
        for row in csv.DictReader(io.StringIO(source.read(ASSETS + "source-asset-manifest.csv").decode("utf-8-sig"))):
            key = identity(row["asset_kind"], row["asset_id"], int(row["version"]))
            checksum = row["expected_content_sha256"]
            require(key not in manifest and valid_digest(checksum), "Invalid/duplicate manifest identity")
            manifest[key] = checksum
        require(Counter(k[0] for k in manifest) == Counter(KINDS), "Manifest denominator mismatch")
        require(len({k[:2] for k in manifest}) == 827, "Logical asset denominator mismatch")
        for i in range(1, 31):
            require(all(("cases", f"CASE-{i:03d}", v) in manifest for v in (1, 2)), "Lost legacy version")
        supplied = {}
        for kind, count in SUPPLIED.items():
            rows = parse_json(source.read(ASSETS + kind + ".json"))
            require(isinstance(rows, list) and len(rows) == count, "Supplied denominator mismatch")
            for payload in rows:
                key = identity(kind, payload.get("id"), payload.get("version", 1))
                require(key in manifest and key not in supplied, "Unknown/duplicate supplied identity")
                check_payload(key, payload, manifest[key])
                supplied[key] = payload
    return manifest, supplied


def export_rows(path, expected_count):
    export = parse_json(read_bytes(path))
    require(isinstance(export, dict) and export.get("truncated") is False, "Incomplete export")
    rows = export.get("rows")
    require(isinstance(rows, list) and len(rows) == expected_count, "Export row denominator mismatch")
    require(type(export.get("totalRowCount")) is int and export["totalRowCount"] == len(rows), "Export count mismatch")
    return rows


def inspect_source(archive, recovered=None, database_manifest=None, database_payloads=None):
    """Return the report and the exact manifest and payloads used to build it."""
    manifest, supplied = load_source(archive)
    all_payloads = dict(supplied)
    recovered_sources = {}
    if recovered is not None:
        for row in export_rows(recovered, 207):
            require(isinstance(row, dict), "Invalid recovery row")
            key = identity(row.get("asset_kind"), row.get("asset_id"), row.get("version"))
            require(key in manifest and key not in all_payloads, "Unknown/duplicate recovery identity")
            require(row.get("content_sha256") == manifest[key], "Recovery hash field mismatch")
            require(valid_digest(row.get("source_package_sha256")), "Missing source-package digest")
            check_payload(key, row.get("payload"), manifest[key])
            all_payloads[key] = row["payload"]
            recovered_sources[key] = row["source_package_sha256"]
        require(set(all_payloads) == set(manifest), "Recovery does not close exact missing identities")
    reference_sources = dict(recovered_sources)
    if database_manifest is not None:
        seen = set()
        for row in export_rows(database_manifest, 857):
            require(isinstance(row, dict), "Invalid database-manifest row")
            key = identity(row.get("asset_kind"), row.get("asset_id"), row.get("version"))
            require(key in manifest and key not in seen, "Unknown/duplicate database identity")
            require(row.get("content_sha256") == manifest[key], "Database digest mismatch")
            require(valid_digest(row.get("source_package_sha256")), "Missing database source-package digest")
            if key in recovered_sources:
                require(row["source_package_sha256"] == recovered_sources[key], "Source-package binding mismatch")
            reference_sources[key] = row["source_package_sha256"]
            seen.add(key)
        require(seen == set(manifest), "Database manifest identity mismatch")
    readback_pids = set()
    provenance_matched = provenance_unanchored = 0
    if database_payloads is not None:
        seen = set()
        for row in export_rows(database_payloads, 857):
            require(isinstance(row, dict), "Invalid full-payload row")
            key = identity(row.get("asset_kind"), row.get("asset_id"), row.get("version"))
            require(key in manifest and key not in seen, "Unknown/duplicate full-payload identity")
            require(row.get("content_sha256") == manifest[key], "Full-payload digest field mismatch")
            check_payload(key, row.get("payload"), manifest[key])
            require(valid_digest(row.get("source_package_sha256")), "Missing full-payload provenance digest")
            if key in reference_sources:
                require(row["source_package_sha256"] == reference_sources[key],
                        "Full-payload source-package binding mismatch")
                provenance_matched += 1
            else:
                provenance_unanchored += 1
            require(type(row.get("readback_pid")) is int and row["readback_pid"] > 0, "Missing readback PID")
            readback_pids.add(row["readback_pid"])
            seen.add(key)
        require(seen == set(manifest), "Full-payload identity denominator mismatch")
    missing = sorted(set(manifest) - set(all_payloads))
    report = {
        "scope": "SOURCE_PAYLOAD_AND_EXPORTED_FIELD_HASHES_ONLY",
        "archive_sha256": ARCHIVE_SHA256, "checksum_entries": 85,
        "manifest_versions": 857, "logical_assets": 827, "supplied_payloads": len(supplied),
        "recovered_payloads": len(recovered_sources), "matched_payloads": len(all_payloads),
        "missing": [{"kind": k, "id": i, "version": v, "sha256": manifest[k, i, v]} for k, i, v in missing],
        "historical_missing_publication_flags": sum("publication_allowed" not in p for p in all_payloads.values()),
        "database_manifest_matched": database_manifest is not None,
        "database_payloads_recomputed": 857 if database_payloads is not None else 0,
        "database_payload_provenance_matched": provenance_matched,
        "database_payload_provenance_unanchored": provenance_unanchored,
        "submitted_readback_pids": sorted(readback_pids),
        "database_connection_performed": False, "source_programs_executed": False,
        "publication_authorized": False, "human_review": "NOT_RUN",
        "release_gate": "BLOCK", "certification": "NOT_CERTIFIED",
    }
    return report, manifest, all_payloads


def audit(archive, recovered=None, database_manifest=None, database_payloads=None):
    report, _, _ = inspect_source(archive, recovered, database_manifest, database_payloads)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--recovered-export", type=Path)
    parser.add_argument("--database-manifest", type=Path)
    parser.add_argument("--database-payloads", type=Path)
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()
    try:
        result = audit(args.archive, args.recovered_export, args.database_manifest, args.database_payloads)
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        print(json.dumps({"status": "REJECTED", "error": str(exc), "release_gate": "BLOCK"}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if args.require_complete and result["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())

"""Prepare inert, source-checked reading companions; no review or approval effects."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import zipfile

import prepare_btps_review_materials as materials


def _literal(value, *, indent):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=indent, allow_nan=False)
    for character, escaped in [('<', '\\u003c'), ('>', '\\u003e'), ('&', '\\u0026'), ('|', '\\u007c')]:
        text = text.replace(character, escaped)
    return text


def _fence(text, minimum):
    return '`' * max(minimum, 1 + max((len(run) for run in re.findall(r'`+', text)), default=0))


def literal_json(value):
    """Literal JSON with a delimiter that cannot be closed by source content."""
    text = _literal(value, indent=2)
    fence = _fence(text, 3)
    return fence + 'json\n' + text + '\n' + fence + '\n'


def inline_identity(value):
    text = _literal(value, indent=None)
    fence = _fence(text, 1)
    return fence + text + fence


def render(archive, recovered, bundle, output, candidate_commit):
    output = Path(output)
    materials.core.require(output.is_absolute() and output == output.resolve() and
                           not output.is_relative_to(materials.ROOT) and not output.exists() and
                           not output.is_symlink() and output.parent.is_dir(),
                           'FRESH_CANONICAL_OUTPUT_OUTSIDE_CHECKOUT_REQUIRED')
    captured = materials._bundle_bytes(bundle)
    with tempfile.TemporaryDirectory(prefix='.btps-reading-', dir=output.parent) as directory:
        private_bundle = Path(directory) / 'captured.zip'
        private_bundle.write_bytes(captured)
        checked = materials.verify(archive, recovered, private_bundle, candidate_commit)
    source_digest = hashlib.sha256(captured).hexdigest()
    materials.core.require(checked['bundle_sha256'] == source_digest, 'CAPTURED_SOURCE_MISMATCH')
    # The original path is never re-read after verification of this captured copy.
    with zipfile.ZipFile(io.BytesIO(captured)) as source:
        packets = {name: json.loads(source.read(name)) for name in source.namelist()}
    files = {}
    for name, packet in sorted(packets.items()):
        if name.startswith('assets/'):
            metadata = {key: value for key, value in packet.items() if key != 'payload'}
            text = '# 原始草稿阅读材料（未批准）\n\n## 来源标识\n\n' + literal_json(metadata)
            text += '\n## 原始内容\n\n' + literal_json(packet['payload'])
            files[name.removesuffix('.json') + '.md'] = text.encode('utf-8')
    roles = materials.automation.review_orders_audit.ROLES
    for role in roles:
        packet = packets['roles/' + role + '.json']
        metadata = {key: value for key, value in packet.items() if key != 'orders'}
        text = '# 角色阅读索引（PENDING_UNASSIGNED）\n\n' + literal_json(metadata) + '\n'
        for order in packet['orders']:
            identity = [order['asset_kind'], order['asset_id'], order['version']]
            path = order['asset_path'].removesuffix('.json') + '.md'
            text += '- [阅读原始草稿](../' + path + ') ' + inline_identity(identity) + '\n'
        files['roles/' + role + '.md'] = text.encode('utf-8')
    readme = ('# BTPS 离线草稿阅读包\n\n材料仅供人工阅读准备；未分配审核人，未形成审批或发布许可。\n\n'
              '原始字段与内容保留在 JSON 代码块中；历史缺失字段未补造。解压后从以下角色索引阅读。\n\n')
    for role in roles:
        readme += '- [' + role + '](roles/' + role + '.md)\n'
    readme += '\n原生运行、人工签审与独立验证均为 NOT_RUN；release_gate=BLOCK，certification=NOT_CERTIFIED。\n'
    files['README.md'] = readme.encode('utf-8')
    report = {key: value for key, value in checked.items()
              if key not in {'status', 'scope', 'bundle_sha256', 'bundle_byte_count'}}
    report.update(status='PREPARED_UNASSIGNED_READING_COMPANION',
                  scope='LOCAL_LITERAL_READING_ONLY_NOT_REVIEW_ASSIGNMENT_OR_APPROVAL',
                  source_bundle_sha256=source_digest, source_bundle_byte_count=len(captured),
                  pending_review_slots=checked['verified_review_slots'])
    manifest = dict(report, files=[{'path': name, 'sha256': hashlib.sha256(raw).hexdigest(),
                                   'byte_count': len(raw)} for name, raw in sorted(files.items())])
    files['manifest.json'] = materials._json(manifest)
    materials.core.require(len(files) == 834 and sum(map(len, files.values())) <= materials.MAX_BUNDLE_BYTES,
                           'READING_MEMBER_OR_BYTE_LIMIT')
    fd, temporary = tempfile.mkstemp(prefix='.btps-reading-bundle-', dir=output.parent)
    try:
        with os.fdopen(fd, 'w+b') as stream:
            with zipfile.ZipFile(stream, 'w') as destination:
                for name, raw in sorted(files.items()):
                    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    info.external_attr = 0o100600 << 16
                    destination.writestr(info, raw, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0)
            data = stream.read(materials.MAX_BUNDLE_BYTES + 1)
            materials.core.require(len(data) <= materials.MAX_BUNDLE_BYTES, 'READING_BUNDLE_BYTE_LIMIT')
        os.link(temporary, output, follow_symlinks=False)
        return dict(report, bundle_path=str(output), bundle_sha256=hashlib.sha256(data).hexdigest(),
                    bundle_byte_count=len(data), artifact_members=len(files))
    finally:
        Path(temporary).unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--recovered-export', type=Path, required=True)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--candidate-commit', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        report = render(args.archive, args.recovered_export, args.bundle, args.output, args.candidate_commit)
    except (ValueError, OSError, KeyError, TypeError, RecursionError, zipfile.BadZipFile):
        print(json.dumps({'status': 'REJECTED', 'release_gate': 'BLOCK', 'human_approved_slots': 0}), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

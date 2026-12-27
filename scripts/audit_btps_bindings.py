"""Join supplied BTPS snapshot metadata to pinned source identities and bytes.

This read-only CLI authenticates neither the submitted snapshot nor execution.
An optional pinned inert source archive enables corpus text-hash recomputation.
Neither path proves theological support or grants review/publication authority.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile

import audit_btps_sources as source
import audit_btps_scripture as scripture

require = source.require
SOURCE_COMMIT = '1c85c2d02cc23d50815d7e09f04a81a78d1fe41f'
FINGERPRINT_SOURCE_BYTES = 364647
FINGERPRINT_SOURCE_SHA256 = '048a9fc65c2a48a062be95172cd86a96b186fab999d22c4c7c0ae8bf62f06dcc'
FINGERPRINT_SOURCE_MEMBER = 'btps-kae-nic-v1.2.0/src/qualification.py'
FINGERPRINT_PROGRAM_SHA256 = 'c708e87e6c1cbdac8b90924fb2ad10b649975e0664f391d64d729b418950f111'
SCOPE = {'project_id': 'empty-frog-24172101', 'branch_id': 'br-restless-dream-aod5j4na',
         'database_name': 'btps_kae_nic02_test'}
ENVELOPE_FIELDS = {'scope', 'observation', 'rows', 'totalRowCount', 'truncated', 'assurance'}
OBSERVATION_FIELDS = {'database_name', 'backend_pid', 'transaction_read_only',
                      'transaction_isolation', 'observed_at'}
CORPUS_FIELDS = {'translation', 'source_commit', 'source_path', 'git_blob_sha1', 'corpus_sha256',
                 'byte_count', 'verse_rows', 'blank_coordinates', 'readback_pid'}
FINGERPRINT_FIELDS = {'reference', 'translation', 'git_blob_sha1', 'corpus_sha256', 'text_sha256',
                      'verse_count', 'first_coordinate', 'last_coordinate', 'readback_pid'}
BINDING_FIELDS = {'asset_kind', 'asset_id', 'version', 'asset_sha256', 'reference', 'translation',
                  'git_blob_sha1', 'text_sha256', 'binding_kind', 'via_topic',
                  'theological_support', 'readback_pid'}
DIGEST_FIELDS = ('asset_kind', 'asset_id', 'version', 'asset_sha256', 'reference', 'translation',
                 'git_blob_sha1', 'text_sha256', 'binding_kind', 'via_topic')


def exact_fields(value, fields, label):
    require(isinstance(value, dict) and set(value) == fields, 'Invalid ' + label + ' schema')


def positive_int(value, label):
    require(type(value) is int and value > 0, 'Invalid integer ' + label)
    return value


def text(value, label):
    require(isinstance(value, str) and bool(value.strip()), 'Invalid string ' + label)
    return value


def sha256_text(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def historical_assets(archive):
    # Validate inert archive first; independently pin the exact bytes used below.
    source.load_source(archive)
    raw = source.read_bytes(archive)
    require(len(raw) == 557522 and source.digest(raw) == source.ARCHIVE_SHA256, 'Pinned archive mismatch')
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        receipt = source.parse_json(package.read(source.ASSETS + 'nic02b-native-receipt.json'))
        recipe = package.read(source.ASSETS + 'verify-readback.sql')
    require(receipt['source']['backend_commit'] == SOURCE_COMMIT, 'Historical source revision mismatch')
    require({k: receipt['target'][k] for k in ('project_id', 'branch_id')} ==
            {k: SCOPE[k] for k in ('project_id', 'branch_id')} and
            receipt['target']['database'] == SCOPE['database_name'], 'Historical target mismatch')
    return receipt, source.digest(recipe)


def build_context(archive, payload_export, corpus_root):
    payloads = scripture.load_payloads(archive, payload_export)
    manifest, _ = source.load_source(archive)
    corpora = {name: scripture.validate_corpus(Path(corpus_root) / (name.lower() + '_bible.csv'), name)
               for name in scripture.PINS}
    index = scripture.load_reference_index(archive, corpora)
    links = scripture.expected_links(payloads, index)
    require(len(payloads) == 857 and len(index) == 275 and len(links) == 3580, 'Source denominator mismatch')
    require({link[:3] for link in links} == set(payloads) and {link[3] for link in links} == set(index),
            'Source identity coverage mismatch')
    direct = Counter(link[0] for link in links if link[4] == 'ESV' and link[5] == 'direct')
    require(direct == Counter(scripture.DIRECT_COUNTS) and
            sum(link[4] == 'ESV' and link[5] == 'via-topic' for link in links) == 200,
            'Source reference denominator mismatch')
    expected = {(*link[:5], 'DIRECT' if link[5] == 'direct' else 'VIA_COURSE_TOPIC',
                 '' if link[6] is None else link[6]) for link in links}
    receipt, recipe_sha256 = historical_assets(archive)
    return {'manifest': manifest, 'corpora': corpora, 'index': index, 'expected': expected,
            'receipt': receipt, 'recipe_sha256': recipe_sha256}


def validate_envelope(envelope, count, row_fields):
    exact_fields(envelope, ENVELOPE_FIELDS, 'envelope')
    exact_fields(envelope['scope'], set(SCOPE), 'scope')
    require(envelope['scope'] == SCOPE, 'Unknown supplied snapshot scope')
    observation = envelope['observation']
    exact_fields(observation, OBSERVATION_FIELDS, 'observation')
    positive_int(observation['backend_pid'], 'backend_pid')
    require(observation['database_name'] == SCOPE['database_name'] and
            observation['transaction_read_only'] == 'on' and
            observation['transaction_isolation'] == 'repeatable read', 'Invalid snapshot observation')
    observed_at = text(observation['observed_at'], 'observed_at')
    require(len(observed_at) == 24 and observed_at.isascii() and observed_at.endswith('Z'),
            'Invalid observation timestamp')
    require(datetime.strptime(observed_at, '%Y-%m-%dT%H:%M:%S.%fZ').isoformat(timespec='milliseconds') + 'Z'
            == observed_at, 'Noncanonical observation timestamp')
    require(type(envelope['totalRowCount']) is int and envelope['totalRowCount'] == count and
            envelope['truncated'] is False, 'Incomplete export denominator')
    require(envelope['assurance'] == 'CONNECTED_READ_ONLY_SNAPSHOT_NOT_INDEPENDENT_CERTIFICATION',
            'Invalid export assurance label')
    rows = envelope['rows']
    require(isinstance(rows, list) and len(rows) == count, 'Export row denominator mismatch')
    for row in rows:
        exact_fields(row, row_fields, 'row')
        require(positive_int(row['readback_pid'], 'readback_pid') == observation['backend_pid'],
                'Cross-snapshot row PID')
    return observation


def validate_corpora(context, rows):
    seen = set()
    historical = {row['translation']: row for row in context['receipt']['scripture']['corpora']}
    for row in rows:
        translation = text(row['translation'], 'translation')
        require(translation in context['corpora'] and translation not in seen, 'Unknown/duplicate corpus')
        seen.add(translation)
        native = context['corpora'][translation]['metadata']
        expected_blank = [':'.join(map(str, coordinate)) for coordinate in native['blank_coordinates']]
        require(row['source_commit'] == SOURCE_COMMIT and
                row['source_path'] == 'bible/' + translation.lower() + '_bible.csv', 'Corpus source mismatch')
        require(row['git_blob_sha1'] == native['git_blob_sha1'] and
                row['corpus_sha256'] == native['sha256'], 'Corpus hash mismatch')
        require(scripture.positive_integer(row['byte_count']) == native['bytes'], 'Corpus byte count mismatch')
        require(positive_int(row['verse_rows'], 'verse_rows') == native['coordinates'] and
                isinstance(row['blank_coordinates'], list) and row['blank_coordinates'] == expected_blank,
                'Corpus coordinate metadata mismatch')
        pin = historical[translation]
        require((pin['git_blob_sha1'], pin['corpus_sha256'], pin['bytes'], pin['rows'], pin['path'],
                 pin['blank_coordinates']) == (native['git_blob_sha1'], native['sha256'], native['bytes'],
                 native['coordinates'], row['source_path'], expected_blank), 'Historical corpus mismatch')
    require(seen == set(context['corpora']), 'Missing corpus translation')


def coordinate_string(coordinate, book_names):
    names = {number: name for name, number in book_names.items()}
    book, chapter, verse = coordinate
    return names[book] + ':' + str(chapter) + ':' + str(verse)


def validate_fingerprints(context, rows):
    fingerprints = {}
    expected = {(reference, translation) for reference in context['index'] for translation in context['corpora']}
    for row in rows:
        key = (text(row['reference'], 'reference'), text(row['translation'], 'translation'))
        require(key in expected and key not in fingerprints, 'Unknown/duplicate fingerprint')
        coordinates = context['index'][key[0]]
        corpus = context['corpora'][key[1]]['metadata']
        require(row['git_blob_sha1'] == corpus['git_blob_sha1'] and
                row['corpus_sha256'] == corpus['sha256'], 'Fingerprint corpus mismatch')
        require(source.valid_digest(row['text_sha256']), 'Invalid fingerprint text hash')
        require(positive_int(row['verse_count'], 'verse_count') == len(coordinates), 'Fingerprint verse count mismatch')
        book_names = context['corpora']['ESV']['book_names']
        require(row['first_coordinate'] == coordinate_string(coordinates[0], book_names) and
                row['last_coordinate'] == coordinate_string(coordinates[-1], book_names),
                'Fingerprint endpoint mismatch')
        fingerprints[key] = row
    require(set(fingerprints) == expected, 'Fingerprint set mismatch')
    digests = {}
    for translation in context['corpora']:
        ordered = sorted((row for row in fingerprints.values() if row['translation'] == translation),
                         key=lambda row: row['reference'].encode('utf-8'))
        digests[translation] = sha256_text('\n'.join(row['reference'] + ':' + row['text_sha256'] for row in ordered))
    pins = {row['translation']: row['fingerprint_set_sha256']
            for row in context['receipt']['scripture']['corpora']}
    require(digests == pins, 'Historical fingerprint aggregate mismatch')
    return fingerprints, digests


def validate_bindings(context, rows, fingerprints):
    seen = set()
    for row in rows:
        version = positive_int(row['version'], 'version')
        key = source.identity(row['asset_kind'], row['asset_id'], version)
        require(key in context['manifest'] and row['asset_sha256'] == context['manifest'][key],
                'Binding asset hash/identity mismatch')
        ref = text(row['reference'], 'reference')
        translation = text(row['translation'], 'translation')
        kind = text(row['binding_kind'], 'binding_kind')
        via_topic = row['via_topic']
        require(isinstance(via_topic, str), 'Invalid via-topic scalar')
        identity = (*key, ref, translation, kind, via_topic)
        require(identity in context['expected'] and identity not in seen, 'Unknown/duplicate binding identity')
        seen.add(identity)
        fingerprint = fingerprints[(ref, translation)]
        require(row['git_blob_sha1'] == fingerprint['git_blob_sha1'] and
                row['text_sha256'] == fingerprint['text_sha256'], 'Binding fingerprint join mismatch')
        require(row['theological_support'] == 'NOT_REVIEWED', 'Unsupported theological claim')
    require(seen == context['expected'], 'Binding identity set mismatch')
    ordered = sorted(rows, key=lambda row: (row['asset_kind'].encode('utf-8'), row['asset_id'].encode('utf-8'),
                     row['version'], row['reference'].encode('utf-8'), row['translation'].encode('utf-8'),
                     row['binding_kind'].encode('utf-8'), row['via_topic'].encode('utf-8')))
    digest = sha256_text('\n'.join('|'.join(str(row[field]) for field in DIGEST_FIELDS) for row in ordered))
    require(digest == context['receipt']['scripture']['binding_set_sha256'], 'Historical binding aggregate mismatch')
    return digest


def recompute_text_hashes(context, fingerprints, fingerprint_source_archive):
    """Replay the pinned source's data formula without importing archive code."""
    raw = source.read_bytes(fingerprint_source_archive)
    require(len(raw) == FINGERPRINT_SOURCE_BYTES and source.digest(raw) == FINGERPRINT_SOURCE_SHA256,
            'Pinned fingerprint source archive mismatch')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        program = archive.read(FINGERPRINT_SOURCE_MEMBER)
    require(source.digest(program) == FINGERPRINT_PROGRAM_SHA256, 'Fingerprint source member mismatch')
    expected = {(ref, translation) for ref in context['index'] for translation in context['corpora']}
    require(len(expected) == 550 and set(fingerprints) == expected, 'Recomputed fingerprint set mismatch')
    names = {number: name for name, number in context['corpora']['ESV']['book_names'].items()}
    for reference, translation in sorted(expected):
        coordinates = context['index'][reference]
        verses = context['corpora'][translation]['verses']
        payload = [[names[book], chapter, verse, verses[(book, chapter, verse)]]
                   for book, chapter, verse in coordinates]
        # qualification.Canon.resolve uses the original text verbatim, ordered by
        # expanded coordinate, with canonical English book names in both versions.
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        require(sha256_text(serialized) == fingerprints[(reference, translation)]['text_sha256'],
                'Recomputed text hash mismatch: ' + translation + ' ' + reference)
    return {'text_hash_recomputation': 'LOCAL_PINNED_CORPUS_MATCH',
            'text_hashes_recomputed': len(expected),
            'range_text_serialization': 'PINNED_V1_2_COORDINATE_TEXT_JSON_UTF8_SHA256',
            'fingerprint_source': {'archive_sha256': FINGERPRINT_SOURCE_SHA256,
                                   'source_member': FINGERPRINT_SOURCE_MEMBER,
                                   'qualification_sha256': FINGERPRINT_PROGRAM_SHA256}}


def validate_snapshot(context, bindings, fingerprints, corpora, *, fingerprint_source_archive=None):
    observations = [validate_envelope(bindings, 3580, BINDING_FIELDS),
                    validate_envelope(fingerprints, 550, FINGERPRINT_FIELDS),
                    validate_envelope(corpora, 2, CORPUS_FIELDS)]
    require(all(observation == observations[0] for observation in observations), 'Cross-snapshot envelopes')
    validate_corpora(context, corpora['rows'])
    by_reference, fingerprint_digests = validate_fingerprints(context, fingerprints['rows'])
    binding_digest = validate_bindings(context, bindings['rows'], by_reference)
    result = {'status': 'LOCAL_SUPPLIED_SNAPSHOT_METADATA_JOIN_PASS',
            'scope': 'SUPPLIED_SNAPSHOT_METADATA_JOIN_AND_HISTORICAL_AGGREGATE_BYTES_ONLY',
            'supplied_scope': dict(SCOPE), 'supplied_observation': dict(observations[0]),
            'bindings_matched': len(bindings['rows']), 'fingerprints_matched': len(by_reference),
            'corpora_matched': len(corpora['rows']),
            'asset_versions_bound': len({(row['asset_kind'], row['asset_id'], row['version']) for row in bindings['rows']}),
            'binding_set_sha256': binding_digest, 'fingerprint_set_sha256': fingerprint_digests,
            'archive_sha256': source.ARCHIVE_SHA256, 'historical_sql_recipe_sha256': context['recipe_sha256'],
            'snapshot_authentication': 'NOT_ESTABLISHED', 'text_hash_recomputation': 'NOT_RUN',
            'range_text_serialization': 'UNKNOWN', 'theological_support': 'NOT_ESTABLISHED',
            'database_connection_performed': False, 'source_programs_executed': False,
            'publication_authority': False, 'independent_verification': 'NOT_RUN',
            'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED'}
    if fingerprint_source_archive is not None:
        result.update(recompute_text_hashes(context, by_reference, fingerprint_source_archive))
        result['status'] = 'LOCAL_SUPPLIED_SNAPSHOT_AND_CORPUS_HASH_MATCH'
        result['scope'] = 'SUPPLIED_SNAPSHOT_JOIN_AND_PINNED_CORPUS_TEXT_HASHES_ONLY'
    return result


def audit(archive, payload_export, corpus_root, bindings_export, fingerprints_export, corpora_export,
          *, fingerprint_source_archive=None):
    envelopes = [source.parse_json(source.read_bytes(path))
                 for path in (bindings_export, fingerprints_export, corpora_export)]
    return validate_snapshot(build_context(archive, payload_export, corpus_root), *envelopes,
                             fingerprint_source_archive=fingerprint_source_archive)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('archive', 'payload-export', 'corpus-root', 'bindings-export', 'fingerprints-export', 'corpora-export'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--fingerprint-source-archive', type=Path,
                        help='Exact inert v1.2.0 ZIP; recompute text hashes without executing its programs')
    args = parser.parse_args()
    try:
        result = audit(args.archive, args.payload_export, args.corpus_root, args.bindings_export,
                       args.fingerprints_export, args.corpora_export,
                       fingerprint_source_archive=args.fingerprint_source_archive)
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        print(json.dumps({'status': 'REJECTED', 'error': str(exc), 'release_gate': 'BLOCK'}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())

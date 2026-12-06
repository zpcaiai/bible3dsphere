"""Read-only BTPS corpus bytes, expanded coordinates and expected-link audit.

This compares explicit exports and pinned source data. It does not observe database
bindings, recompute unknown range-text serialization, or establish theology.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import zipfile

import audit_btps_sources as source

HEADER = ['testament', 'verse id', 'book number', 'book', 'chapter', 'verse', 'text']
INDEX_HEADER = ['reference', 'occurrences', 'coordinate_status', 'first', 'last',
                'verse_count', 'ESV', 'CUV', 'theological_support']
PINS = {
    'CUV': (5139123, '7a0520fdaeea8c4168ea3d61e893f583852fca44c39f099003b428af3684d16f',
            'c49607eec017c46c1db0d8f5b95abde0ec3be281'),
    'ESV': (4801113, 'e68b669d1a5f04de0bd03a199c75057dd0649ef5ec8ab48407a770e32416c3d2',
            'ec80d89093dbf893bcdd08a0286567067662a56b'),
}
DIRECT_COUNTS = {'cases': 698, 'character-events': 100, 'concepts': 97,
                 'conflicts': 100, 'legacy-character-profiles': 15, 'misuses': 200,
                 'principles': 180, 'topics': 200}
MAX_CORPUS_BYTES = 6 * 1024 * 1024
require = source.require


def positive_integer(value):
    require(isinstance(value, str) and value.isascii() and value.isdecimal(), 'Invalid positive integer')
    number = int(value)
    require(number > 0, 'Invalid positive integer')
    return number


def csv_rows(raw, header):
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
    require(reader.fieldnames == header, 'Unexpected CSV header')
    rows = list(reader)
    require(all(set(row) == set(header) and all(v is not None for v in row.values()) for row in rows),
            'Invalid CSV row width')
    return rows


def parse_corpus(raw):
    """Parse bytes without conferring pinned-corpus status on synthetic input."""
    verses, book_names, book_numbers, verse_ids = {}, {}, {}, set()
    for row in csv_rows(raw, HEADER):
        verse_id = positive_integer(row['verse id'])
        book = positive_integer(row['book number'])
        coordinate = (book, positive_integer(row['chapter']), positive_integer(row['verse']))
        require(book <= 66 and row['testament'] == ('OT' if book <= 39 else 'NT'), 'Invalid testament/book')
        require(bool(row['book'].strip()), 'Empty book name')
        require(coordinate not in verses, 'Duplicate coordinate')
        require(verse_id not in verse_ids, 'Duplicate verse id')
        require(book_names.get(row['book'], book) == book and book_numbers.get(book, row['book']) == row['book'],
                'Ambiguous book identity')
        verses[coordinate] = row['text']
        verse_ids.add(verse_id)
        book_names[row['book']] = book
        book_numbers[book] = row['book']
    require(bool(verses), 'Empty corpus')
    return {'verses': verses, 'book_names': book_names}


def validate_corpus(path, translation):
    require(translation in PINS, 'Unknown translation')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_size <= MAX_CORPUS_BYTES, 'Unsafe corpus size/type')
        raw = stream.read(MAX_CORPUS_BYTES + 1)
        after = os.fstat(stream.fileno())
    require(len(raw) <= MAX_CORPUS_BYTES and (before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
            (after.st_size, after.st_mtime_ns, after.st_ctime_ns), 'Corpus changed while reading')
    sha256 = hashlib.sha256(raw).hexdigest()
    blob = hashlib.sha1(b'blob ' + str(len(raw)).encode('ascii') + b'\0' + raw).hexdigest()
    require((len(raw), sha256, blob) == PINS[translation], 'Corpus pin mismatch')
    result = parse_corpus(raw)
    verses = result['verses']
    books = {c[0] for c in verses}
    chapters = {c[:2] for c in verses}
    require(len(verses) == 31102 and books == set(range(1, 67)) and len(chapters) == 1189,
            'Corpus coordinate denominator mismatch')
    blanks = sorted(c for c, text in verses.items() if not text.strip())
    require(blanks == ([(43, 7, 53)] if translation == 'CUV' else []), 'Unexpected blank corpus text')
    result['metadata'] = {'bytes': len(raw), 'sha256': sha256, 'git_blob_sha1': blob,
                          'coordinates': len(verses), 'books': len(books), 'chapters': len(chapters),
                          'blank_coordinates': blanks}
    return result


def endpoint(value, book_names):
    book_name, space, numbers = value.rpartition(' ')
    require(bool(space) and book_name in book_names, 'Unknown endpoint book')
    parts = numbers.split(':')
    require(len(parts) == 2, 'Malformed expanded endpoint')
    return book_names[book_name], positive_integer(parts[0]), positive_integer(parts[1])


def parse_reference_index(raw, corpora):
    require(set(corpora) == {'ESV', 'CUV'}, 'Both corpora required')
    require(set(corpora['ESV']['verses']) == set(corpora['CUV']['verses']), 'Translation coordinate mismatch')
    chapter_map = {}
    for book, chapter, verse in corpora['ESV']['verses']:
        chapter_map.setdefault((book, chapter), []).append(verse)
    for values in chapter_map.values():
        values.sort()
    index = {}
    for row in csv_rows(raw, INDEX_HEADER):
        ref = row['reference']
        require(bool(ref.strip()) and ref not in index, 'Duplicate/empty reference')
        positive_integer(row['occurrences'])
        count = positive_integer(row['verse_count'])
        first = endpoint(row['first'], corpora['ESV']['book_names'])
        last = endpoint(row['last'], corpora['ESV']['book_names'])
        require(first[0] == last[0] and first <= last, 'Invalid range direction/book')
        coordinates = corpora['ESV']['verses']
        require(first in coordinates and last in coordinates, 'Missing range endpoint')
        expanded = []
        for chapter in range(first[1], last[1] + 1):
            chapter_verses = chapter_map.get((first[0], chapter), [])
            require(bool(chapter_verses) and chapter_verses == list(range(1, chapter_verses[-1] + 1)),
                    'Coordinate chapter gap')
            start = first[2] if chapter == first[1] else 1
            end = last[2] if chapter == last[1] else chapter_verses[-1]
            expanded.extend((first[0], chapter, verse) for verse in range(start, end + 1))
        require(len(expanded) == count, 'Range verse count mismatch')
        for name in ['ESV', 'CUV']:
            require(all(c in corpora[name]['verses'] and corpora[name]['verses'][c].strip() for c in expanded),
                    'Missing coordinate or blank referenced text')
        index[ref] = expanded
    return index


def reference_index_bytes(archive):
    # SOURCE01 owns archive pinning, member safety, checksums and manifest validation.
    source.load_source(archive)
    raw = source.read_bytes(archive)
    require(len(raw) == 557522 and source.digest(raw) == source.ARCHIVE_SHA256, 'Pinned archive mismatch')
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        return package.read(source.ASSETS + 'reference-index.csv')


def load_reference_index(archive, corpora):
    return parse_reference_index(reference_index_bytes(archive), corpora)


def load_payloads(archive, export):
    manifest, _ = source.load_source(archive)
    payloads = {}
    for row in source.export_rows(export, 857):
        require(isinstance(row, dict), 'Invalid full-payload row')
        key = source.identity(row.get('asset_kind'), row.get('asset_id'), row.get('version'))
        require(key in manifest and key not in payloads, 'Unknown/duplicate full-payload identity')
        require(row.get('content_sha256') == manifest[key], 'Full-payload hash field mismatch')
        source.check_payload(key, row.get('payload'), manifest[key])
        require(source.valid_digest(row.get('source_package_sha256')), 'Missing payload provenance digest')
        require(type(row.get('readback_pid')) is int and row['readback_pid'] > 0, 'Missing submitted readback PID')
        payloads[key] = row['payload']
    require(set(payloads) == set(manifest), 'Full-payload identity denominator mismatch')
    return payloads


def expected_links(payloads, index):
    """Return expected audit identities, not observed persisted binding records."""
    topics = {}
    for key, payload in payloads.items():
        if key[0] == 'topics':
            require(key[1] not in topics, 'Ambiguous topic versions')
            topics[key[1]] = payload
    links = set()

    def add(key, refs, link_class, via_topic):
        require(isinstance(refs, list) and bool(refs), 'Missing reference list')
        seen = set()
        for ref in refs:
            require(isinstance(ref, str) and ref in index, 'Unknown reference')
            require(ref not in seen, 'Duplicate asset reference')
            seen.add(ref)
            for translation in ['ESV', 'CUV']:
                link = (*key, ref, translation, link_class, via_topic)
                require(link not in links, 'Duplicate expected link identity')
                links.add(link)

    for key, payload in payloads.items():
        require(key[0] in source.KINDS and isinstance(payload, dict), 'Unknown asset kind/payload')
        kind = key[0]
        if kind == 'courses':
            modules = payload.get('modules')
            require(isinstance(modules, list) and bool(modules), 'Missing course modules')
            seen_topics = set()
            for item in modules:
                require(isinstance(item, dict), 'Invalid course module')
                topic = item.get('topic_id')
                require(isinstance(topic, str) and topic in topics and topic not in seen_topics,
                        'Unknown/duplicate topic')
                seen_topics.add(topic)
                add(key, topics[topic].get('evidence_refs'), 'via-topic', topic)
        elif kind == 'character-events':
            add(key, [payload.get('reference')], 'direct', None)
        elif kind in {'concepts', 'legacy-character-profiles'}:
            add(key, payload.get('references'), 'direct', None)
        elif kind == 'principles':
            refs = payload.get('references')
            require(isinstance(refs, list) and all(isinstance(r, dict) for r in refs), 'Invalid principle references')
            add(key, [r.get('canonical') for r in refs], 'direct', None)
        else:
            add(key, payload.get('evidence_refs'), 'direct', None)
    return links


def validate_links(actual, expected):
    """Validate an explicit identity sequence against the derived expected set.

    This pure identity check cannot authenticate persisted bindings or provenance.
    """
    require(isinstance(actual, list) and all(isinstance(row, tuple) and len(row) == 7 for row in actual),
            'Invalid link identity shape')
    for row in actual:
        require(type(row[2]) is int and row[2] > 0, 'Link version must be a positive integer')
        require(all(isinstance(row[i], str) and bool(row[i].strip()) for i in (0, 1, 3, 4, 5)),
                'Link dimensions must be nonempty strings')
        require(row[6] is None or (isinstance(row[6], str) and bool(row[6].strip())),
                'Invalid via-topic identity')
    require(len(actual) == len(set(actual)) and set(actual) == expected, 'Duplicate/missing/unexpected link identity')


def audit(archive, payload_export, corpus_root, expected_link_identities=None):
    payloads = load_payloads(archive, payload_export)
    corpora = {name: validate_corpus(corpus_root / (name.lower() + '_bible.csv'), name) for name in PINS}
    raw_index = reference_index_bytes(archive)
    index = parse_reference_index(raw_index, corpora)
    links = expected_links(payloads, index)
    if expected_link_identities is not None:
        supplied = source.parse_json(source.read_bytes(expected_link_identities))
        require(isinstance(supplied, list) and all(isinstance(row, list) and len(row) == 7 for row in supplied),
                'Expected link identities must be a JSON array of seven-value arrays')
        validate_links([tuple(row) for row in supplied], links)
    direct = Counter(link[0] for link in links if link[4] == 'ESV' and link[5] == 'direct')
    derived = sum(link[4] == 'ESV' and link[5] == 'via-topic' for link in links)
    require(direct == Counter(DIRECT_COUNTS), 'Direct reference denominator mismatch')
    require(derived == 200 and len(links) == 3580, 'Expected link denominator mismatch')
    require({link[:3] for link in links} == set(payloads), 'Asset coverage mismatch')
    require({link[3] for link in links} == set(index) and len(index) == 275, 'Reference coverage mismatch')
    occurrences = sum(positive_integer(row['occurrences']) for row in csv_rows(raw_index, INDEX_HEADER))
    return {'status': 'LOCAL_CORPUS_COORDINATE_LINK_AUDIT_PASS',
            'scope': 'PINNED_CORPUS_BYTES_EXPANDED_COORDINATES_EXPECTED_LINK_IDENTITIES_ONLY',
            'archive_sha256': source.ARCHIVE_SHA256,
            'corpora': {name: corpus['metadata'] for name, corpus in corpora.items()},
            'payloads_checked': len(payloads), 'references_checked': len(index),
            'direct_references': sum(direct.values()), 'direct_references_by_kind': dict(direct),
            'derived_references': derived, 'expected_translation_links': len(links),
            'source_occurrences': occurrences, 'source_occurrences_scope': 'HISTORICAL_INDEX_EDITION',
            'expected_link_class_scope': 'AUDIT_LOCAL_LABELS_NOT_PERSISTED_BINDING_KIND',
            'supplied_expected_link_identities': 'MATCHED' if expected_link_identities is not None else 'NOT_PROVIDED',
            'persisted_bindings': 'NOT_RUN', 'text_hash_recomputation': 'NOT_RUN',
            'theological_support': 'NOT_ESTABLISHED', 'publication_authority': False,
            'database_connection_performed': False, 'source_programs_executed': False,
            'independent_verification': 'NOT_RUN', 'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--payload-export', type=Path, required=True)
    parser.add_argument('--corpus-root', type=Path, required=True)
    parser.add_argument('--expected-link-identities', type=Path,
                        help='Optional normalized EXPECTED identity projection; not persisted binding evidence')
    args = parser.parse_args()
    try:
        result = audit(args.archive, args.payload_export, args.corpus_root, args.expected_link_identities)
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile, csv.Error) as exc:
        print(json.dumps({'status': 'REJECTED', 'error': str(exc), 'release_gate': 'BLOCK'}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())

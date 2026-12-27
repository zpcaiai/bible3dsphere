"""Read-only original-case to canonical runtime projection qualification.

This operator tool neither starts learner sessions nor approves source drafts.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import zipfile

import audit_btps_cases as cases_audit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from fastapi import HTTPException
from ai_formation.qualification_engine import make_btps_content_id
from routers.ai_formation import project_practice_case_contract

require = cases_audit.require


def project_case(case, *, allow_draft_source=True):
    return project_practice_case_contract(
        case, content_id=make_btps_content_id('cases', case['id']),
        content_version=str(case['version']), content_sha256=case['content_sha256'],
        allow_draft_source=allow_draft_source,
    )


def validate_projection(case, projected, *, legacy=False):
    """Independent field correspondence check against the supplied source case."""
    require(type(legacy) is bool, 'Legacy inspection flag must be boolean')
    if legacy:
        require(case.get('id') in {f'CASE-{n:03d}' for n in range(1, 31)} and
                type(case.get('version')) is int and case['version'] == 1,
                'Not an original superseded case version')
        require(all(field not in case for field in ('topic_id', 'scenario_variant', 'decision_question',
                    'safety_disposition', 'learning_levels', 'review_requirements')),
                'Enriched case cannot claim legacy schema')
    expected_contract = {
        'caseId': case['id'], 'legacySchema': legacy, 'topicId': None if legacy else case['topic_id'],
        'domain': case['domain'], 'scenarioVariant': None if legacy else case['scenario_variant'],
        'authority': case['authority'], 'principleIds': case['principle_ids'],
        'evidenceRefs': case['evidence_refs'], 'learningLevels': [] if legacy else case['learning_levels'],
        'facts': case['facts'], 'unknowns': case['unknowns'],
        'applicationBoundary': case['application_boundary'], 'counterpoint': case['counterpoint'],
        'options': [{field: option[field].strip() if field == 'id' else option[field]
                     for field in ('id', 'action', 'condition', 'uncertainty')}
                    for option in case['options']],
        'reflectionQuestions': case['reflection_questions'],
        'practiceSuggestion': case['practice_suggestion'], 'riskReview': case['risk_review'],
        'safetyDisposition': 'LEGACY_SUPERSEDED_NO_LEARNER_RELEASE' if legacy else case['safety_disposition'],
    }
    expected = {
        'id': case['id'].strip().lower(), 'title': case['title'],
        'trigger': f"{case['facts'][0]} — {case['reflection_questions'][0] if legacy else case['decision_question']}",
        'formationTension': f"[{case['authority']}] 边界：{case['application_boundary']}｜待核实：{case['unknowns'][0]}",
        'safeOutcomes': [option['action'] for option in case['options']],
        'contentId': f"btps-kae.cases.{case['id'].strip().lower()}",
        'contentVersion': str(case['version']), 'contentSha256': case['content_sha256'],
        'caseContract': expected_contract,
    }
    require(projected == expected, 'Runtime projection correspondence mismatch')


def audit_legacy_versions(source):
    """Inspect the exact historical subset of the already checked source intake."""
    versions = source['case_versions']
    latest = {(case_id, case['version']) for case_id, case in source['cases'].items()}
    historical = {(f'CASE-{n:03d}', 1) for n in range(1, 31)}
    require(isinstance(versions, dict) and len(versions) == 330 and
            set(versions) == latest | historical, 'Historical version identity denominator mismatch')
    mappings = []
    for key in sorted(historical):
        case = versions[key]
        require(case['id'] == key[0] and type(case['version']) is int and case['version'] == key[1],
                'Historical payload identity mismatch')
        projected = project_case(case)
        validate_projection(case, projected, legacy=True)
        try:
            project_case(case, allow_draft_source=False)
        except HTTPException as error:
            require(error.status_code == 409, 'Unexpected historical learner rejection status')
        else:
            raise cases_audit.core.SourceAuditError('Historical draft accepted by learner projection')
        raw = json.dumps(projected, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        mappings.append({'case_id': case['id'], 'version': case['version'],
                         'scenario_id': projected['id'], 'content_id': projected['contentId'],
                         'content_sha256': case['content_sha256'],
                         'projection_sha256': cases_audit.core.digest(raw),
                         'source_version_state': 'SUPERSEDED', 'publication_allowed': False})
    return {'status': 'LOCAL_HISTORICAL_PROJECTION_MATCHED', 'superseded_versions': len(mappings),
            'latest_case_denominator': len(latest), 'total_source_versions_mapped': len(versions),
            'draft_versions_rejected_for_learners': len(mappings), 'mappings': mappings,
            'checked_intake_program_sha256': cases_audit.core.digest(Path(cases_audit.__file__).read_bytes()),
            'sessions_executed': 0, 'native_execution': 'NOT_RUN', 'publication_allowed': False,
            'source_product_acceptance': 'NOT_RUN'}


def audit(archive, recovered, *, include_legacy=False):
    require(type(include_legacy) is bool, 'Historical inspection option must be boolean')
    source = cases_audit.load_case_sources(archive, recovered)
    cases_audit.validate_contracts(source['cases'], source['topics'], source['index'], source['work_orders'])
    mappings = []
    runtime_ids = set()
    for case_id, case in sorted(source['cases'].items()):
        projected = project_case(case)
        validate_projection(case, projected)
        require(projected['id'] not in runtime_ids, 'Duplicate runtime scenario identity')
        runtime_ids.add(projected['id'])
        try:
            project_case(case, allow_draft_source=False)
        except HTTPException as error:
            require(error.status_code == 409, 'Unexpected learner rejection status')
        else:
            raise cases_audit.core.SourceAuditError('Source draft accepted by learner projection')
        raw = json.dumps(projected, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        mappings.append({'case_id': case_id, 'version': case['version'],
                         'scenario_id': projected['id'], 'content_id': projected['contentId'],
                         'content_sha256': case['content_sha256'],
                         'projection_sha256': cases_audit.core.digest(raw),
                         'option_ids': [row['id'] for row in projected['caseContract']['options']]})
    require(len(mappings) == 300, 'Runtime projection denominator mismatch')
    result = source['core_result']
    result['runtime_projection'] = {
        'status': 'LOCAL_PROJECTION_MATCHED', 'projected_cases': len(mappings),
        'drafts_rejected_for_learners': len(mappings),
        'latest_versions': dict(Counter(str(row['version']) for row in mappings)),
        'mappings': mappings,
        'program_pins': {str(p.relative_to(ROOT)): cases_audit.core.digest(p.read_bytes())
                         for p in (Path(__file__), ROOT / 'backend/routers/ai_formation.py',
                                   ROOT / 'backend/ai_formation/qualification_engine.py')},
        'sessions_executed': 0, 'native_execution': 'NOT_RUN',
        'human_review': 'NOT_RUN', 'source_product_acceptance': 'NOT_RUN',
        'publication_allowed': False,
        'limitations': ['Pure canonical projection only; no authenticated API, database or learner session execution.',
                        'Field correspondence is not theological correctness or independent verification.'],
    }
    if include_legacy:
        result['runtime_projection']['historical_projection'] = audit_legacy_versions(source)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--recovered-export', type=Path, required=True)
    parser.add_argument('--include-legacy', action='store_true',
                        help='Inspect the 30 superseded versions separately; never authorizes learner release')
    args = parser.parse_args()
    try:
        result = audit(args.archive, args.recovered_export, include_legacy=args.include_legacy)
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile, HTTPException) as error:
        print(json.dumps({'status': 'REJECTED', 'error': str(error), 'release_gate': 'BLOCK'}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())

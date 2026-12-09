"""Offline replay of publisher-scoped procurement evidence."""
from collections import defaultdict
from datetime import date
from pathlib import Path
from itertools import groupby
import json
import io
import zipfile
import sys

from award_finance import release_finance
from evidence_reference import evidence_reference
from watch_identity import digest
from watch_journal import utc
from brief_verify import LEGACY_RENDERER_VERSION, RENDERER_VERSION, verify_brief
from linkage_assessment import (
    ASSESSMENT_VERSION, FINANCIAL_COVERAGE_VERSION, LEGACY_ASSESSMENT_VERSION,
    LEGACY_FINANCIAL_COVERAGE_VERSION, assess_linkage, require_institutional_verification,
)
from financial_observation import PopulationError

SCHEMA = 'sunlight.case-history.v1'
RULE = 'reported-award-before-reported-deadline.v1'

RECEIPT_SCHEMA = 'sunlight.institutional-receipt.v1'
RECEIPT_VERSION = '1.0'
ARCHIVE_PROFILES = {
    LEGACY_ASSESSMENT_VERSION: (LEGACY_RENDERER_VERSION, LEGACY_FINANCIAL_COVERAGE_VERSION),
    ASSESSMENT_VERSION: (RENDERER_VERSION, FINANCIAL_COVERAGE_VERSION),
}


def observation(source, record, captured_at, *, retention='canonical_record', original_sha256=None):
    ref = evidence_reference(source, record.get('id'), retention, digest(record),
                             published_at=record.get('date'), captured_at=captured_at,
                             original_sha256=original_sha256)
    return {'reference': ref, 'record': record}


def case_history(observations, *, published_by=None, known_by=None, reviews=()):
    """Replay one source/process. A missing clock cannot satisfy a cutoff on that clock."""
    for limit in (published_by, known_by):
        if limit is not None:
            utc(limit)
    # Group observations by release identifier to handle duplicate publications
    release_groups = defaultdict(list)
    scope = None
    for item in observations:
        record, ref = item['record'], item['reference']
        if ref['schema'] != 'sunlight.evidence-reference.v1' or ref['retained_sha256'] != digest(record):
            raise ValueError('Retained evidence mismatch')
        if ref['published_at'] != record.get('date') or ref['identifier'] != record.get('id'):
            raise ValueError('Release metadata mismatch')
        identity = (ref['source'], record['ocid'])
        if not all(isinstance(v, str) and v.strip() for v in identity) or scope and scope != identity:
            raise ValueError('Expected one publisher namespace and contracting process')
        scope = identity
        release_id = ref['identifier']
        release_groups[release_id].append(item)
    
    # First apply cutoffs to all observations, THEN deduplicate among those that pass
    # This ensures earlier valid observations aren't discarded because a later recapture fails the cutoff
    timeline = {}
    for release_id, items in release_groups.items():
        # First filter items by cutoffs
        cutoff_items = []
        for item in items:
            record, ref = item['record'], item['reference']
            clocks = (ref['published_at'], ref['captured_at'])
            if any(limit and (not value or utc(value) > utc(limit))
                   for value, limit in zip(clocks, (published_by, known_by))):
                continue
            cutoff_items.append(item)
        
        # Among items that pass cutoffs, keep the latest captured_at
        if cutoff_items:
            def captured(item):
                value = item['reference']['captured_at']
                return utc(value) if value else ''
            latest = max(map(captured, cutoff_items))
            winners = [item for item in cutoff_items if captured(item) == latest]
            if len({item['reference']['retained_sha256'] for item in winners}) != 1:
                raise ValueError(f'Conflicting captures for release {release_id}')
            latest_item = min(winners, key=digest)
            record, ref = latest_item['record'], latest_item['reference']
            timeline[digest(latest_item)] = latest_item

    def order(key):
        ref = timeline[key]['reference']
        return (utc(ref['published_at']) if ref['published_at'] else '',
                utc(ref['captured_at']) if ref['captured_at'] else '', key)

    versions = sorted(timeline, key=order)
    findings, changes = _timing_history(timeline, versions, order)
    award_sources = defaultdict(list)
    award_status_by_id = {}  # Track award status by (evidence, award_id)
    # Track latest award status per award_id (by publication date)
    latest_award_status = {}
    award_pub_dates = {}
    contract_events = []
    for key in versions:
        trace = release_finance(timeline[key]['record'])
        ref = timeline[key]['reference']
        pub_date = ref.get('published_at', '')
        # Get original awards from record to check for explicit status field
        record = timeline[key]['record']
        original_awards = {a.get('id'): a for a in record.get('awards', []) if isinstance(a, dict) and isinstance(a.get('id'), str)}
        for award in trace['awards']:
            aid = award['award_id']
            if isinstance(aid, str) and aid.strip():
                award_sources[aid].append({'evidence': key, 'path': award['award_path']})
                # Track award status for cancellation checking
                # The trace from release_finance uses 'award_status' field
                award_status_by_id[(key, aid)] = award.get('award_status')
                # Track latest award status by publication date
                # Only update if there's an EXPLICIT status field in the original record
                # Missing status should NOT override previous explicit status
                orig_award = original_awards.get(aid)
                if orig_award and 'status' in orig_award:
                    current_pub = award_pub_dates.get(aid, '')
                    if not current_pub or (pub_date and pub_date > current_pub):
                        award_pub_dates[aid] = pub_date
                        latest_award_status[aid] = orig_award.get('status')
            contract_events.extend((key, aid, c) for c in award['linked_contracts'])
        contract_events.extend((key, c['award_reference'], c) for c in trace['unresolved_contracts'])
    contract_refs = defaultdict(lambda: defaultdict(list))
    for evidence_id, aid, contract in contract_events:
        if isinstance(contract['id'], str) and isinstance(aid, str) and aid:
            contract_refs[contract['id']][aid].append({'evidence': evidence_id, 'path': contract['path'] + '/awardID'})
    def _contract_link_status(contract, aid, matches, candidates, inferred, evidence_key, award_status_by_id, latest_award_status):
        """Determine the linkage status for a contract, considering cancellation."""
        contract_status = contract.get('status')
        # Cancelled contracts are not actively linked
        if contract_status == 'cancelled':
            return 'cancelled'
        # Cancelled awards are not valid active endpoints
        # Check the LATEST award status across all releases
        if aid:
            # Use latest known status of the award
            award_status = latest_award_status.get(aid)
            # If no explicit status in any release, check the same-release status as fallback
            if award_status is None:
                award_status = award_status_by_id.get((evidence_key, aid))
            if award_status == 'cancelled':
                return 'cancelled'
        if ambiguous or len(candidates) > 1:
            return 'ambiguous'
        elif matches:
            return 'linked'
        else:
            return 'unresolved'

    links = []
    for key, aid, contract in contract_events:
        inferred = False
        candidates = {}
        if aid is None and isinstance(contract['id'], str):
            candidates = contract_refs[contract['id']]
            if len(candidates) == 1:
                aid = next(iter(candidates))
                inferred = True
        matches = award_sources.get(aid, []) if isinstance(aid, str) else []
        ambiguous = len({m['evidence'] for m in matches}) != len(matches)
        status = _contract_link_status(contract, aid, matches, candidates, inferred, key, award_status_by_id, latest_award_status)
        links.append({'contract_evidence': key, 'contract': contract, 'award_id': aid,
                      'status': status,
                      'basis': 'same_contract_id' if inferred else 'published_award_reference',
                      'contract_award_references': dict(candidates), 'award_observations': matches})
    visible = {f['id'] for f in findings}
    visible_reviews = {}
    for review in reviews:
        reviewed_at = utc(review['decided_at'])
        if known_by and reviewed_at > utc(known_by):
            continue
        if review['finding_id'] not in visible:
            if published_by or known_by:
                continue
            raise ValueError('Review refers to an unknown finding')
        if not all(isinstance(review.get(k), str) and review[k].strip() for k in ('decision', 'reason')):
            raise ValueError('Decision and rationale required')
        visible_reviews[digest(review)] = review
    return {'schema': SCHEMA, 'reviews': sorted(visible_reviews.values(), key=lambda r: (utc(r['decided_at']), digest(r))), 'published_by': published_by, 'known_by': known_by,
            'observations': [timeline[k] for k in versions], 'financial_links': links,
            'findings': findings, 'changed_findings': changes}


def _timing_history(timeline, versions, order):
    """Apply explicit date updates. Equal-time conflicting values stay unassessable."""
    previous, state = {}, {}
    findings, changes = [], []
    for timestamp, members in groupby(versions, key=lambda k: order(k)[0]):
        updates = defaultdict(list)
        for key in members:
            record = timeline[key]['record']
            period = (record.get('tender') or {}).get('tenderPeriod') or {}
            if 'endDate' in period:
                updates[None].append((key, '/tender/tenderPeriod/endDate', period['endDate']))
            for i, award in enumerate(record.get('awards') or []):
                if isinstance(award, dict) and isinstance(award.get('id'), str) and award['id'] and 'date' in award:
                    updates[award['id']].append((key, f'/awards/{i}/date', award['date']))
        for field, values in updates.items():
            valid = all(isinstance(v[2], str) and v[2] == values[0][2] for v in values)
            state[field] = values if valid else []
        affected = state.keys() if None in updates else updates.keys()
        for aid in sorted(a for a in affected if a is not None):
            dates, deadlines = state.get(aid, []), state.get(None, [])
            before = None
            if dates and deadlines:
                try:
                    before = date.fromisoformat(dates[0][2][:10]) < date.fromisoformat(deadlines[0][2][:10])
                except ValueError:
                    pass
            finding = {'rule': RULE, 'award_id': aid, 'before_deadline': before,
                       'dependencies': [{'evidence': key, 'path': path} for key, path, _ in
                                        (dates or updates.get(aid, [])) + (deadlines or updates.get(None, []))]}
            finding['id'] = digest(finding)
            findings.append(finding)
            earlier = previous.get(aid)
            if earlier and earlier['before_deadline'] != before:
                changes.append({'previous_finding': earlier['id'], 'revised_finding': finding['id']})
            previous[aid] = finding
        if not timestamp:
            state.clear()
            previous.clear()
    return findings, changes


def verify_packet(packet):
    replay = case_history(packet['observations'], published_by=packet['published_by'], known_by=packet['known_by'], reviews=packet['reviews'])
    # Strip assessment_version from both for comparison (it's metadata, not part of case history)
    replay_for_compare = {k: v for k, v in replay.items() if k != 'assessment_version'}
    packet_for_compare = {k: v for k, v in packet.items() if k != 'assessment_version'}
    if replay_for_compare != packet_for_compare:
        raise ValueError('Case history replay mismatch')
    return digest(packet)



class BriefVerificationError(ValueError):
    """The brief disagrees with the canonical case evidence."""

    def __init__(self, errors):
        super().__init__(f'Brief verification failed: {errors}')


def _evidence_manifest(packet):
    return {
        'observation_count': len(packet['observations']),
        'observation_identifiers': [
            {key: obs['reference'][key] for key in ('source', 'identifier', 'retained_sha256')}
            for obs in packet['observations']
        ],
        'financial_links_count': len(packet['financial_links']),
    }


def offline_bundle(packet, brief: str | None = None, *, require_institutional_valid: bool = True):
    """Package a verified replay and optional canonical brief.

    Institutional export requires the current policy decision. A diagnostic
    replay can include a brief without an institutional receipt. Accounting
    population failures prevent export in either mode.
    """
    packet_with_assessment = dict(packet, assessment_version=ASSESSMENT_VERSION)
    checksum = verify_packet(packet_with_assessment)
    linkage = assess_linkage(packet_with_assessment)
    if not linkage['coverage']['invariants_passed']:
        raise PopulationError('Financial population or accounting invariant failed')
    if require_institutional_valid:
        require_institutional_verification(linkage)

    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('case.json', json.dumps(packet_with_assessment, indent=2, ensure_ascii=False))
        archive.writestr('case.sha256', checksum + '\n')
        if brief is not None:
            brief_result = verify_brief(brief, packet_with_assessment, assessment_override=linkage)
            if not brief_result.verified:
                raise BriefVerificationError(brief_result.errors)
            archive.writestr('CASE_PACKET.md', brief)
            if require_institutional_valid:
                receipt = {
                    'receipt_schema': RECEIPT_SCHEMA,
                    'receipt_version': RECEIPT_VERSION,
                    'case_schema': SCHEMA,
                    'case_version': SCHEMA.split('.')[-1],
                    'renderer_version': RENDERER_VERSION,
                    'assessment_version': ASSESSMENT_VERSION,
                    'financial_coverage_version': FINANCIAL_COVERAGE_VERSION,
                    'packet_sha256': checksum,
                    'assessment_sha256': digest(linkage),
                    'brief_sha256': digest(brief),
                    'evidence_manifest_sha256': digest(_evidence_manifest(packet_with_assessment)),
                    'verification_level': 'institutional',
                    'published_by': packet_with_assessment['published_by'],
                    'known_by': packet_with_assessment['known_by'],
                    'verified': brief_result.verified,
                    'claims_verified': len(brief_result.claims),
                    'errors': brief_result.errors,
                    'warnings': brief_result.warnings,
                }
                archive.writestr('brief_verification.json', json.dumps(receipt, indent=2))
        archive.writestr(
            'README.txt',
            'For evidence replay, run python3 case_history.py case.json and compare the printed digest with case.sha256.\n'
            'For institutional verification, run a separately trusted Sunlight case_history.py on the original ZIP '
            'with --institutional. This requires a verified brief and an institutional receipt.\n'
            'Keep a separately trusted copy of the digest to detect replacement of the entire bundle.\n',
        )
        for name in ('case_history.py', 'award_finance.py', 'evidence_reference.py', 'watch_identity.py', 'watch_journal.py', 'brief_verify.py', 'linkage_assessment.py', 'monetary.py', 'economic_state.py', 'financial_observation.py'):
            archive.write(Path(__file__).with_name(name), name)
    return output.getvalue()


def _receipt_profile(packet, receipt):
    assessment_version = receipt.get('assessment_version')
    renderer_version = receipt.get('renderer_version')
    coverage_version = receipt.get('financial_coverage_version')
    if renderer_version not in {profile[0] for profile in ARCHIVE_PROFILES.values()}:
        raise ValueError(f'unsupported renderer_version: {renderer_version}')
    if assessment_version not in ARCHIVE_PROFILES:
        raise ValueError(f'unsupported assessment_version: {assessment_version}')
    if assessment_version != packet.get('assessment_version'):
        raise ValueError('assessment_version mismatch between packet and receipt')
    if (renderer_version, coverage_version) != ARCHIVE_PROFILES[assessment_version]:
        raise ValueError('renderer_version or financial_coverage_version incompatible with assessment_version')
    return renderer_version, assessment_version == LEGACY_ASSESSMENT_VERSION


def _verify_receipt(packet, receipt, checksum, brief, assessment):
    expected = {
        'receipt_schema': RECEIPT_SCHEMA,
        'receipt_version': RECEIPT_VERSION,
        'case_schema': SCHEMA,
        'case_version': SCHEMA.split('.')[-1],
        'packet_sha256': checksum,
        'assessment_sha256': digest(assessment),
        'brief_sha256': digest(brief),
        'evidence_manifest_sha256': digest(_evidence_manifest(packet)),
        'verification_level': 'institutional',
        'published_by': packet['published_by'],
        'known_by': packet['known_by'],
    }
    for key, value in expected.items():
        if key not in receipt:
            raise ValueError(f'brief_verification.json missing {key}')
        if receipt[key] != value:
            raise ValueError(f'{key} mismatch in brief_verification.json')
    if receipt.get('verified') is not True:
        raise ValueError('brief_verification.json indicates brief verification failed')


def _verify_archive(path, *, institutional, require_brief):
    with zipfile.ZipFile(path) as archive:
        entries = set(archive.namelist())
        packet = json.loads(archive.read('case.json'))
        checksum = verify_packet(packet)
        if 'case.sha256' not in entries:
            raise ValueError('case.sha256 missing from bundle')
        if archive.read('case.sha256').decode('utf-8').strip() != checksum:
            raise ValueError('case.sha256 mismatch')
        print(f'Case replay verified: {checksum}')
        print(f'Checksum verified: {checksum}')

        current = None
        if institutional:
            current = assess_linkage(packet)
            require_institutional_verification(current)

        if 'CASE_PACKET.md' not in entries:
            if institutional or require_brief:
                raise ValueError('Brief required but not found in bundle')
            print('No brief found in bundle')
            return

        receipt = None
        if institutional or require_brief:
            if 'brief_verification.json' not in entries:
                raise ValueError('brief_verification.json required but not found in bundle')
            receipt = json.loads(archive.read('brief_verification.json'))
            if not isinstance(receipt, dict):
                raise ValueError('brief_verification.json is malformed')
            renderer, legacy = _receipt_profile(packet, receipt)
        else:
            legacy = packet.get('assessment_version') == LEGACY_ASSESSMENT_VERSION
            renderer = LEGACY_RENDERER_VERSION if legacy else RENDERER_VERSION

        # Current policy controls approval. The historical assessment only
        # reconstructs the bytes a legacy receipt and brief originally bound.
        archived_assessment = assess_linkage(packet, legacy=True) if legacy else current
        brief = archive.read('CASE_PACKET.md').decode('utf-8')
        brief_result = verify_brief(
            brief, packet, renderer_version=renderer, assessment_override=archived_assessment,
        )
        print(f'Brief verified: {brief_result.verified}')
        if not brief_result.verified:
            if institutional or require_brief:
                raise BriefVerificationError(brief_result.errors)
            print(f'Errors: {brief_result.errors}')

        if institutional:
            _verify_receipt(packet, receipt, checksum, brief, archived_assessment)
            print('All institutional verification checks passed')


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Replay and verify an exported case history offline')
    parser.add_argument('packet', type=Path)
    parser.add_argument('--require-brief', action='store_true', help='Require a verified brief in the bundle')
    parser.add_argument('--institutional', action='store_true', help='Verify institutional approval and receipt integrity')
    args = parser.parse_args()

    try:
        if args.packet.suffix == '.zip':
            _verify_archive(args.packet, institutional=args.institutional, require_brief=args.require_brief)
        elif args.require_brief or args.institutional:
            print('ERROR: --require-brief/--institutional requires a bundle (ZIP file) containing a verified brief. '
                  'Bare case.json is not supported for institutional review.', file=sys.stderr)
            return 1
        else:
            print(verify_packet(json.loads(args.packet.read_text())))
    except (KeyError, OSError, TypeError, ValueError, zipfile.BadZipFile) as error:
        print(f'ERROR: {error}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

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
from brief_verify import verify_brief, VerificationResult
from linkage_assessment import assess_linkage

SCHEMA = 'sunlight.case-history.v1'
RULE = 'reported-award-before-reported-deadline.v1'

# Supported renderer versions for institutional review
SUPPORTED_RENDERER_VERSIONS = {'sunlight.brief-renderer.v1'}
RENDERER_VERSION = 'sunlight.brief-renderer.v1'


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
    timeline = {}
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
        clocks = (ref['published_at'], ref['captured_at'])
        if any(limit and (not value or utc(value) > utc(limit))
               for value, limit in zip(clocks, (published_by, known_by))):
            continue
        timeline[digest(item)] = item

    def order(key):
        ref = timeline[key]['reference']
        return (utc(ref['published_at']) if ref['published_at'] else '',
                utc(ref['captured_at']) if ref['captured_at'] else '', key)

    versions = sorted(timeline, key=order)
    findings, changes = _timing_history(timeline, versions, order)
    award_sources = defaultdict(list)
    contract_events = []
    for key in versions:
        trace = release_finance(timeline[key]['record'])
        for award in trace['awards']:
            aid = award['award_id']
            if isinstance(aid, str) and aid.strip():
                award_sources[aid].append({'evidence': key, 'path': award['award_path']})
            contract_events.extend((key, aid, c) for c in award['linked_contracts'])
        contract_events.extend((key, c['award_reference'], c) for c in trace['unresolved_contracts'])
    contract_refs = defaultdict(lambda: defaultdict(list))
    for evidence_id, aid, contract in contract_events:
        if isinstance(contract['id'], str) and isinstance(aid, str) and aid:
            contract_refs[contract['id']][aid].append({'evidence': evidence_id, 'path': contract['path'] + '/awardID'})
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
        links.append({'contract_evidence': key, 'contract': contract, 'award_id': aid,
                      'status': 'ambiguous' if ambiguous or len(candidates) > 1 else 'linked' if matches else 'unresolved',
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
    if replay != packet:
        raise ValueError('Case history replay mismatch')
    return digest(packet)


def assess_linkage(packet: dict) -> dict:
    """
    Produce a structured linkage assessment from the case packet.
    
    This is the single authoritative source for award-to-contract linkage conclusions.
    All consumers (renderer, verifier, API, offline replay) must consume this assessment.
    
    Returns a dict with:
    - link_status: NOT_APPLICABLE | UNRESOLVED | AMBIGUOUS | RESOLVED
    - link_desc: Human-readable description
    - link_evidence: Evidence string citing core financial_links
    - trace_status: NOT_APPLICABLE | INCOMPLETE | COMPLETE
    - trace_desc: Description of trace status
    - overall_verdict: Overall structural verdict string
    - cross_release_status: NOT_APPLICABLE | UNRESOLVED | AMBIGUOUS | RESOLVED
    - cross_release_desc: Description of cross-release status
    - details: Additional detail dict with supporting evidence
    """
    financial_links = packet.get('financial_links', [])
    observations = packet.get('observations', [])
    
    has_contracts = any(obs.get('record', {}).get('contracts') for obs in observations)
    has_unresolved = any(fl.get('status') == 'unresolved' for fl in financial_links)
    has_linked = any(fl.get('status') == 'linked' for fl in financial_links)
    has_ambiguous = any(fl.get('status') == 'ambiguous' for fl in financial_links)
    has_cross_release = len(observations) > 1
    
    # Check for cross-release unresolved: multiple releases with different award IDs
    # and contract in later release references different award ID than first release
    cross_release_unresolved = False
    if has_cross_release:
        # Collect all award IDs across releases
        all_award_ids = []
        for obs in observations:
            for award in obs.get('record', {}).get('awards', []):
                aid = award.get('id')
                if aid:
                    all_award_ids.append(aid)
        unique_award_ids = list(set(all_award_ids))
        if len(unique_award_ids) > 1:
            cross_release_unresolved = True
        
        # Also check if contracts reference awards from different releases
        contract_award_ids = []
        for obs in observations:
            for contract in obs.get('record', {}).get('contracts', []):
                aid = contract.get('awardID')
                if aid:
                    contract_award_ids.append(aid)
        
        for caid in contract_award_ids:
            if caid not in [a for a in all_award_ids]:
                cross_release_unresolved = True
    
    if not has_contracts:
        # No contracts captured at all
        return {
            'link_status': 'NOT_APPLICABLE',
            'link_desc': 'No contract observed in captured releases',
            'link_evidence': 'No contract notices in captured releases',
            'trace_status': 'NOT_APPLICABLE',
            'trace_desc': 'No contract observed',
            'overall_verdict': 'NOT_APPLICABLE — No contract observed in captured releases',
            'cross_release_status': 'NOT_APPLICABLE',
            'cross_release_desc': 'No contract observed in captured releases',
            'details': {}
        }
    
    # Cross-release unresolved takes precedence (detected from award ID mismatch across releases)
    if has_cross_release and cross_release_unresolved:
        return {
            'link_status': 'UNRESOLVED',
            'link_desc': 'Cross-release award-contract link unresolved',
            'link_evidence': 'Core financial_links: award ID mismatch across releases',
            'trace_status': 'INCOMPLETE',
            'trace_desc': 'No cross-release link',
            'overall_verdict': 'UNRESOLVED — Cross-release award ID mismatch prevents verifiable chain',
            'cross_release_status': 'UNRESOLVED',
            'cross_release_desc': 'Cross-release award ID mismatch prevents verifiable chain',
            'details': {'cross_release_unresolved': True}
        }
    
    if has_unresolved := any(fl.get('status') == 'unresolved' for fl in financial_links):
        if any(len(obs.get('record', {}).get('contracts', [])) > 0 for obs in observations):
            return {
                'link_status': 'UNRESOLVED',
                'link_desc': 'Cross-release award-contract link unresolved',
                'link_evidence': f"Core financial_links: {sum(1 for fl in financial_links if fl.get('status') == 'unresolved')} unresolved cross-release link(s)",
                'trace_status': 'INCOMPLETE',
                'trace_desc': 'No cross-release link',
                'overall_verdict': 'UNRESOLVED — Cross-release link unresolved',
                'cross_release_status': 'UNRESOLVED',
                'cross_release_desc': 'Cross-release award-contract link unresolved per core financial_links',
                'details': {'unresolved_count': sum(1 for fl in financial_links if fl.get('status') == 'unresolved')}
            }
    
    if any(fl.get('status') == 'ambiguous' for fl in financial_links):
        return {
            'link_status': 'AMBIGUOUS',
            'link_desc': 'Ambiguous award-contract link (multiple candidate awards)',
            'link_evidence': f"Core financial_links: {sum(1 for fl in financial_links if fl.get('status') == 'ambiguous')} ambiguous link(s)",
            'trace_status': 'INCOMPLETE',
            'trace_desc': 'Ambiguous match',
            'overall_verdict': 'AMBIGUOUS — Ambiguous award-contract linkage',
            'cross_release_status': 'AMBIGUOUS',
            'cross_release_desc': 'Ambiguous award-contract match per core financial_links',
            'details': {'ambiguous_count': sum(1 for fl in financial_links if fl.get('status') == 'ambiguous')}
        }
    
    if any(fl.get('status') == 'linked' for fl in financial_links):
        has_cross_release = len(observations) > 1
        if has_cross_release:
            return {
                'link_status': 'RESOLVED',
                'link_desc': 'Cross-release award-contract link resolved',
                'link_evidence': f"Core financial_links: {sum(1 for fl in financial_links if fl.get('status') == 'linked')} linked cross-release contract(s)",
                'trace_status': 'COMPLETE',
                'trace_desc': 'Cross-release link resolved',
                'overall_verdict': 'RESOLVED — Cross-release award-contract chain established',
                'cross_release_status': 'RESOLVED',
                'cross_release_desc': 'Cross-release award-contract link resolved per core financial_links',
                'details': {'linked_count': sum(1 for fl in financial_links if fl.get('status') == 'linked')}
            }
        else:
            return {
                'link_status': 'RESOLVED',
                'link_desc': 'Within-release award-contract link resolved',
                'link_evidence': 'Core financial_links: linked within-release contract(s)',
                'trace_status': 'COMPLETE',
                'trace_desc': 'Within-release link resolved',
                'overall_verdict': 'RESOLVED — Within-release award-contract chain established',
                'cross_release_status': 'RESOLVED',
                'cross_release_desc': 'Within-release award-contract link resolved per core financial_links',
                'details': {'linked_count': sum(1 for fl in financial_links if fl.get('status') == 'linked')}
            }
    
    # Has contracts but no links at all
    return {
        'link_status': 'UNRESOLVED',
        'link_desc': 'Contract(s) present but no award link established',
        'link_evidence': 'Core financial_links: no links established for contract(s)',
        'trace_status': 'INCOMPLETE',
        'trace_desc': 'No link established',
        'overall_verdict': 'UNRESOLVED — Contract(s) present but no award link established',
        'cross_release_status': 'UNRESOLVED',
        'cross_release_desc': 'No award link established per core financial_links',
        'details': {}
    }


# Supported renderer versions
SUPPORTED_RENDERER_VERSIONS = {'sunlight.brief-renderer.v1'}
RENDERER_VERSION = 'sunlight.brief-renderer.v1'

def offline_bundle(packet, brief: str | None = None):
    """Package the replay inputs, matching Python verifier, and optional brief together.
    
    If a brief is provided, it is verified against the packet evidence and included
    in the bundle. The bundle verification will fail if the brief contains claims
    not supported by the evidence.
    """
    checksum = verify_packet(packet)
    
    # Verify brief if provided
    if brief is not None:
        brief_result = verify_brief(brief, packet)
        if not brief_result.verified:
            raise ValueError(f'Brief verification failed: {brief_result.errors}')
    
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('case.json', json.dumps(packet, indent=2, ensure_ascii=False))
        archive.writestr('case.sha256', checksum + '\n')
        if brief is not None:
            archive.writestr('CASE_PACKET.md', brief)
            # Store brief verification result with renderer version
            brief_result = verify_brief(brief, packet)
            archive.writestr('brief_verification.json', json.dumps({
                'verified': brief_result.verified,
                'claims_verified': len(brief_result.claims),
                'errors': brief_result.errors,
                'warnings': brief_result.warnings,
                'renderer_version': RENDERER_VERSION
            }, indent=2))
        archive.writestr('README.txt', 'Run python3 case_history.py case.json and compare the printed digest with case.sha256. '
                         'Keep a separately trusted copy of the digest to detect replacement of the entire bundle.\n')
        for name in ('case_history.py', 'award_finance.py', 'evidence_reference.py', 'watch_identity.py', 'watch_journal.py', 'brief_verify.py', 'linkage_assessment.py'):
            archive.write(Path(__file__).with_name(name), name)
    return output.getvalue()


if __name__ == '__main__':
    import argparse
    import zipfile
    import shutil
    parser = argparse.ArgumentParser(description='Replay and verify an exported case history offline')
    parser.add_argument('packet', type=Path)
    parser.add_argument('--require-brief', action='store_true', help='Require a verified brief in the bundle; exit non-zero if missing or invalid')
    args = parser.parse_args()
    
    # If the packet is a ZIP file, extract and verify both case.json and brief
    if args.packet.suffix == '.zip':
        # Copy the ZIP to a temp directory first so we can reference it by path
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = Path(tmpdir) / args.packet.name
            shutil.copy2(args.packet, zip_path)
            
            with zipfile.ZipFile(zip_path, 'r') as z:
                z.extractall(tmpdir)
                case_path = Path(tmpdir) / 'case.json'
                brief_path = Path(tmpdir) / 'CASE_PACKET.md'
                brief_verification_path = Path(tmpdir) / 'brief_verification.json'
                
                # Verify case.json replay
                case_digest = verify_packet(json.loads(case_path.read_text()))
                print(f'Case replay verified: {case_digest}')
                
                # Verify brief if present
                brief_exists = brief_path.exists()
                brief_verification_exists = brief_verification_path.exists()
                if brief_exists:
                    from brief_verify import verify_brief
                    brief_text = brief_path.read_text()
                    with open(case_path, 'r') as f:
                        packet = json.load(f)
                    brief_result = verify_brief(brief_text, packet)
                    if brief_result.verified:
                        print('Brief verified: True')
                    else:
                        print(f'Brief verified: False')
                        print(f'Errors: {brief_result.errors}')
                        exit(1)
                else:
                    print('No brief found in bundle')
                
                # If --require-brief is set, enforce institutional review requirements
                if args.require_brief:
                    if not brief_exists:
                        print('ERROR: --require-brief set but no brief found in bundle')
                        exit(1)
                    if not brief_verification_exists:
                        print('ERROR: --require-brief set but brief_verification.json missing from bundle')
                        exit(1)
                    # Check renderer version
                    try:
                        with open(brief_verification_path, 'r') as f:
                            brief_verification = json.load(f)
                        renderer_version = brief_verification.get('renderer_version')
                        if not renderer_version:
                            print('ERROR: --require-brief set but brief_verification.json missing renderer_version')
                            exit(1)
                        if renderer_version not in SUPPORTED_RENDERER_VERSIONS:
                            print(f'ERROR: --require-brief set but unsupported renderer_version: {renderer_version}')
                            exit(1)
                    except (json.JSONDecodeError, KeyError):
                        print('ERROR: --require-brief set but brief_verification.json is malformed')
                        exit(1)
                    if not brief_result.verified:
                        print('ERROR: --require-brief set but brief verification failed')
                        exit(1)
    else:
        # Original behavior: verify case.json file directly
        if args.require_brief:
            print('ERROR: --require-brief requires a bundle (ZIP file) containing a verified brief. Bare case.json is not supported for institutional review.', file=sys.stderr)
            exit(1)
        else:
            case_digest = verify_packet(json.loads(args.packet.read_text()))
            print(case_digest)

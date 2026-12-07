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
from financial_observation import PopulationError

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


# Supported renderer versions
SUPPORTED_RENDERER_VERSIONS = {'sunlight.brief-renderer.v1'}
RENDERER_VERSION = 'sunlight.brief-renderer.v1'

def offline_bundle(packet, brief: str | None = None, *, require_institutional_valid: bool = True):
    """Package the replay inputs, matching Python verifier, and optional brief together.
    
    If a brief is provided, it is verified against the packet evidence and included
    in the bundle. The bundle verification will fail if the brief contains claims
    not supported by the evidence.
    
    Produces an institutional receipt with full cryptographic binding.
    
    Args:
        packet: The case history packet
        brief: Optional human-readable brief to verify against evidence
        require_institutional_valid: If True (default), raise ValueError if institutional
            verification fails. This prevents exporting invalid accounting.
    """
    # Run linkage assessment and add version to packet
    from linkage_assessment import assess_linkage, ASSESSMENT_VERSION
    linkage = assess_linkage(packet)
    if not linkage['coverage']['invariants_passed']:
        raise PopulationError('Financial population or accounting invariant failed')
    packet_with_assessment = dict(packet, assessment_version=ASSESSMENT_VERSION)
    assessment_digest = digest(linkage)
    
    # Check institutional verification - prevent export of invalid accounting
    institutional_verification = linkage.get('institutional_verification', {})
    if require_institutional_valid and not institutional_verification.get('institutional_valid', False):
        failed = institutional_verification.get('failed_conditions', [])
        raise ValueError(f'Institutional verification failed: {"; ".join(failed)}')
    
    # Verify brief if provided
    if brief is not None:
        brief_result = verify_brief(brief, packet_with_assessment)
        if not brief_result.verified:
            raise ValueError(f'Brief verification failed: {brief_result.errors}')
    
    # Compute checksum on the packet that will be serialized (with assessment_version)
    checksum = verify_packet(packet_with_assessment)
    
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('case.json', json.dumps(packet_with_assessment, indent=2, ensure_ascii=False))
        archive.writestr('case.sha256', checksum + '\n')
        if brief is not None:
            archive.writestr('CASE_PACKET.md', brief)
            # Store comprehensive institutional receipt
            brief_result = verify_brief(brief, packet_with_assessment)
            brief_digest = digest(brief)
            
            # Build evidence manifest digest
            evidence_manifest = {
                'observation_count': len(packet_with_assessment.get('observations', [])),
                'observation_identifiers': [
                    {
                        'source': obs['reference']['source'],
                        'identifier': obs['reference']['identifier'],
                        'retained_sha256': obs['reference']['retained_sha256']
                    }
                    for obs in packet_with_assessment.get('observations', [])
                ],
                'financial_links_count': len(packet_with_assessment.get('financial_links', []))
            }
            evidence_manifest_digest = digest(evidence_manifest)
            
            from linkage_assessment import FINANCIAL_COVERAGE_VERSION
            receipt = {
                'receipt_schema': 'sunlight.institutional-receipt.v1',
                'receipt_version': '1.0',
                'case_schema': packet_with_assessment.get('schema', 'sunlight.case-history.v1'),
                'case_version': packet_with_assessment.get('schema', 'sunlight.case-history.v1').split('.')[-1],
                'renderer_version': RENDERER_VERSION,
                'assessment_version': ASSESSMENT_VERSION,
                'financial_coverage_version': FINANCIAL_COVERAGE_VERSION,
                'packet_sha256': checksum,
                'assessment_sha256': assessment_digest,
                'brief_sha256': brief_digest,
                'evidence_manifest_sha256': evidence_manifest_digest,
                'verification_level': 'institutional',
                'published_by': packet_with_assessment.get('published_by'),
                'known_by': packet_with_assessment.get('known_by'),
                'verified': brief_result.verified,
                'claims_verified': len(brief_result.claims),
                'errors': brief_result.errors,
                'warnings': brief_result.warnings
            }
            archive.writestr('brief_verification.json', json.dumps(receipt, indent=2))
        archive.writestr('README.txt', 'Run python3 case_history.py case.json and compare the printed digest with case.sha256. '
                         'Keep a separately trusted copy of the digest to detect replacement of the entire bundle.\n')
        for name in ('case_history.py', 'award_finance.py', 'evidence_reference.py', 'watch_identity.py', 'watch_journal.py', 'brief_verify.py', 'linkage_assessment.py', 'monetary.py', 'economic_state.py', 'financial_observation.py'):
            archive.write(Path(__file__).with_name(name), name)
    return output.getvalue()


if __name__ == '__main__':
    import argparse
    import zipfile
    import shutil
    import sys
    parser = argparse.ArgumentParser(description='Replay and verify an exported case history offline')
    parser.add_argument('packet', type=Path)
    parser.add_argument('--require-brief', action='store_true', help='Require a verified brief in the bundle; exit non-zero if missing or invalid')
    parser.add_argument('--institutional', action='store_true', help='Enable full institutional verification mode with cryptographic integrity checks')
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
                sha256_path = Path(tmpdir) / 'case.sha256'
                
                # Load case packet
                with open(case_path, 'r') as f:
                    packet = json.load(f)
                
                # 1. Verify case.json replay (canonical packet digest)
                case_digest = verify_packet(packet)
                
                # 2. Verify declared case.sha256 matches computed digest
                if not sha256_path.exists():
                    print('ERROR: case.sha256 missing from bundle')
                    exit(1)
                declared_sha256 = sha256_path.read_text().strip()
                if declared_sha256 != case_digest:
                    print(f'ERROR: case.sha256 mismatch: declared={declared_sha256} computed={case_digest}')
                    exit(1)
                
                print(f'Case replay verified: {case_digest}')
                print(f'Checksum verified: {declared_sha256}')
                
                # Verify brief if present
                brief_exists = brief_path.exists()
                brief_verification_exists = brief_verification_path.exists()
                brief_result = None
                if brief_exists:
                    from brief_verify import verify_brief
                    brief_text = brief_path.read_text()
                    brief_result = verify_brief(brief_text, packet)
                    if brief_result.verified:
                        print('Brief verified: True')
                    else:
                        print(f'Brief verified: False')
                        print(f'Errors: {brief_result.errors}')
                        if args.require_brief or args.institutional:
                            exit(1)
                else:
                    print('No brief found in bundle')
                    if args.require_brief or args.institutional:
                        print('ERROR: Brief required but not found in bundle')
                        exit(1)
                
                # Institutional verification mode: comprehensive cryptographic integrity checks
                if args.institutional:
                    # 3. Verify brief_verification.json exists and matches
                    if not brief_verification_exists:
                        print('ERROR: --institutional requires brief_verification.json in bundle')
                        exit(1)
                    try:
                        with open(brief_verification_path, 'r') as f:
                            brief_verification = json.load(f)
                    except (json.JSONDecodeError, KeyError):
                        print('ERROR: brief_verification.json is malformed')
                        exit(1)
                    
                    # 4. Verify receipt schema and version
                    receipt_schema = brief_verification.get('receipt_schema')
                    if not receipt_schema:
                        print('ERROR: brief_verification.json missing receipt_schema')
                        exit(1)
                    if receipt_schema != 'sunlight.institutional-receipt.v1':
                        print(f'ERROR: unsupported receipt_schema: {receipt_schema}')
                        exit(1)
                    
                    receipt_version = brief_verification.get('receipt_version')
                    if not receipt_version:
                        print('ERROR: brief_verification.json missing receipt_version')
                        exit(1)
                    print(f'Receipt schema verified: {receipt_schema} v{receipt_version}')
                    
                    # 5. Verify case schema and version
                    case_schema = brief_verification.get('case_schema')
                    if not case_schema:
                        print('ERROR: brief_verification.json missing case_schema')
                        exit(1)
                    if case_schema != 'sunlight.case-history.v1':
                        print(f'ERROR: unsupported case_schema: {case_schema}')
                        exit(1)
                    
                    case_version = brief_verification.get('case_version')
                    if not case_version:
                        print('ERROR: brief_verification.json missing case_version')
                        exit(1)
                    print(f'Case schema verified: {case_schema} v{case_version}')
                    
                    # 6. Verify renderer version
                    renderer_version = brief_verification.get('renderer_version')
                    if not renderer_version:
                        print('ERROR: brief_verification.json missing renderer_version')
                        exit(1)
                    if renderer_version not in SUPPORTED_RENDERER_VERSIONS:
                        print(f'ERROR: unsupported renderer_version: {renderer_version}')
                        exit(1)
                    print(f'Renderer version verified: {renderer_version}')
                    
                    # 7. Verify assessment version
                    assessment_version = brief_verification.get('assessment_version')
                    if not assessment_version:
                        print('ERROR: brief_verification.json missing assessment_version')
                        exit(1)
                    supported_assessment_versions = {'sunlight.linkage-assessment.v1', 'sunlight.linkage-assessment.v2'}
                    if assessment_version not in supported_assessment_versions:
                        print(f'ERROR: unsupported assessment_version: {assessment_version}')
                        exit(1)
                    print(f'Assessment version verified: {assessment_version}')
                    
                    # 8. Verify packet SHA-256
                    packet_sha256 = brief_verification.get('packet_sha256')
                    if not packet_sha256:
                        print('ERROR: brief_verification.json missing packet_sha256')
                        exit(1)
                    if packet_sha256 != case_digest:
                        print('ERROR: packet_sha256 mismatch: declared=' + packet_sha256 + ' computed=' + case_digest)
                        exit(1)
                    print(f'Packet digest verified: {packet_sha256}')
                    
                    # 9. Verify assessment SHA-256
                    assessment_sha256 = brief_verification.get('assessment_sha256')
                    if not assessment_sha256:
                        print('ERROR: brief_verification.json missing assessment_sha256')
                        exit(1)
                    # Recompute assessment digest
                    from linkage_assessment import assess_linkage
                    linkage = assess_linkage(packet)
                    computed_assessment_digest = digest(linkage)
                    if assessment_sha256 != computed_assessment_digest:
                        print('ERROR: assessment_sha256 mismatch: declared=' + assessment_sha256 + ' computed=' + computed_assessment_digest)
                        exit(1)
                    print('Assessment digest verified: ' + assessment_sha256)
                    
                    # 9b. Verify institutional verification decision
                    institutional_verification = linkage.get('institutional_verification')
                    if not institutional_verification:
                        print('ERROR: assessment missing institutional_verification decision')
                        exit(1)
                    if not institutional_verification.get('institutional_valid', False):
                        failed = institutional_verification.get('failed_conditions', [])
                        print('ERROR: Institutional verification failed: ' + '; '.join(failed))
                        for cond in institutional_verification.get('conditions', []):
                            if not cond.get('success', True):
                                print('  Failed condition: ' + cond.get('condition') + ' - ' + cond.get('diagnostic'))
                        exit(1)
                    print('Institutional verification decision verified: VALID')
                    
                    # 10. Verify brief SHA-256
                    brief_sha256 = brief_verification.get('brief_sha256')
                    if not brief_sha256:
                        print('ERROR: brief_verification.json missing brief_sha256')
                        exit(1)
                    brief_digest = digest(brief_text)
                    if brief_sha256 != brief_digest:
                        print('ERROR: brief_sha256 mismatch: declared=' + brief_sha256 + ' computed=' + brief_digest)
                        exit(1)
                    print(f'Brief digest verified: {brief_digest}')
                    
                    # 11. Verify evidence manifest SHA-256
                    evidence_manifest_sha256 = brief_verification.get('evidence_manifest_sha256')
                    if not evidence_manifest_sha256:
                        print('ERROR: brief_verification.json missing evidence_manifest_sha256')
                        exit(1)
                    # Recompute evidence manifest digest
                    evidence_manifest = {
                        'observation_count': len(packet.get('observations', [])),
                        'observation_identifiers': [
                            {
                                'source': obs['reference']['source'],
                                'identifier': obs['reference']['identifier'],
                                'retained_sha256': obs['reference']['retained_sha256']
                            }
                            for obs in packet.get('observations', [])
                        ],
                        'financial_links_count': len(packet.get('financial_links', []))
                    }
                    computed_evidence_manifest_digest = digest(evidence_manifest)
                    if evidence_manifest_sha256 != computed_evidence_manifest_digest:
                        print('ERROR: evidence_manifest_sha256 mismatch: declared=' + evidence_manifest_sha256 + ' computed=' + computed_evidence_manifest_digest)
                        exit(1)
                    print(f'Evidence manifest digest verified: {evidence_manifest_sha256}')
                    
                    # 12. Verify financial coverage version
                    financial_coverage_version = brief_verification.get('financial_coverage_version')
                    if not financial_coverage_version:
                        print('ERROR: brief_verification.json missing financial_coverage_version')
                        exit(1)
                    supported_coverage_versions = {'sunlight.financial-coverage.v1'}
                    if financial_coverage_version not in supported_coverage_versions:
                        print(f'ERROR: unsupported financial_coverage_version: {financial_coverage_version}')
                        exit(1)
                    print(f'Financial coverage version verified: {financial_coverage_version}')
                    
                    # 13. Verify verification level
                    verification_level = brief_verification.get('verification_level')
                    if not verification_level or verification_level != 'institutional':
                        print('ERROR: brief_verification.json missing or invalid verification_level')
                        exit(1)
                    
                    # 13. Verify published_by and known_by match
                    receipt_published_by = brief_verification.get('published_by')
                    receipt_known_by = brief_verification.get('known_by')
                    if receipt_published_by != packet.get('published_by'):
                        print('ERROR: published_by mismatch in receipt')
                        exit(1)
                    if receipt_known_by != packet.get('known_by'):
                        print('ERROR: known_by mismatch in receipt')
                        exit(1)
                    print(f'Cutoff bindings verified: published_by={receipt_published_by}, known_by={receipt_known_by}')
                    
                    # 14. Verify receipt-to-packet bindings (brief_verification.json verified field)
                    if not brief_verification.get('verified'):
                        print('ERROR: brief_verification.json indicates brief verification failed')
                        exit(1)
                    print('Receipt-to-packet binding verified')
                    
                    # 15. Verify receipt-to-brief bindings (brief matches canonical rendering)
                    from brief_verify import render_canonical_brief
                    canonical_brief = render_canonical_brief(packet)
                    if brief_text.strip() != canonical_brief.strip():
                        print('ERROR: Brief does not match canonical rendering (receipt-to-brief binding failed)')
                        exit(1)
                    print('Receipt-to-brief binding verified')
                    
                    print('All institutional verification checks passed')
                
                # If --require-brief is set (legacy mode), enforce basic institutional review requirements
                elif args.require_brief:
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
        # Original behavior: verify case.json file directly (legacy replay compatibility)
        if args.require_brief or args.institutional:
            print('ERROR: --require-brief/--institutional requires a bundle (ZIP file) containing a verified brief. Bare case.json is not supported for institutional review.', file=sys.stderr)
            exit(1)
        else:
            case_digest = verify_packet(json.loads(args.packet.read_text()))
            print(case_digest)

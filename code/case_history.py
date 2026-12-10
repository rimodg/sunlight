"""Offline replay of publisher-scoped procurement evidence."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from itertools import groupby
import json
import io
import zipfile
import sys

from award_finance import release_finance
from evidence_reference import (
    DuplicateEvidenceField, WATCH_PROVENANCE_FILENAME, WATCH_PROVENANCE_SCHEMA,
    evidence_order, observation, select_evidence, unique_evidence_fields,
)
from watch_identity import canonical, digest
from watch_journal import utc
from brief_verify import ARCHIVED_RENDERER_VERSION, LEGACY_RENDERER_VERSION, RENDERER_VERSION, verify_brief
from linkage_assessment import (
    ARCHIVED_ASSESSMENT_VERSION, ARCHIVED_FINANCIAL_COVERAGE_VERSION, ASSESSMENT_VERSION,
    FINANCIAL_COVERAGE_VERSION, LEGACY_ASSESSMENT_VERSION,
    LEGACY_FINANCIAL_COVERAGE_VERSION, PHASE1A_ASSESSMENT_VERSION, InstitutionalVerificationError,
    assess_linkage, institutional_verdict, require_economic_eligibility,
)
from financial_observation import PopulationError
from monetary import RoundedJSONNumber, checked_json_number

SCHEMA = 'sunlight.case-history.v1'
RULE = 'reported-award-before-reported-deadline.v1'

LEGACY_RECEIPT_PROFILE = ('sunlight.institutional-receipt.v1', '1.0')
RECEIPT_SCHEMA = 'sunlight.institutional-receipt.v2'
RECEIPT_VERSION = '2.0'
WATCH_RECEIPT_VERSION = '2.1'
QUALIFIED_RECEIPT_VERSION = '2.2'
ARCHIVE_PROFILES = {
    LEGACY_ASSESSMENT_VERSION: (LEGACY_RENDERER_VERSION, LEGACY_FINANCIAL_COVERAGE_VERSION),
    ARCHIVED_ASSESSMENT_VERSION: (ARCHIVED_RENDERER_VERSION, ARCHIVED_FINANCIAL_COVERAGE_VERSION),
    PHASE1A_ASSESSMENT_VERSION: (ARCHIVED_RENDERER_VERSION, FINANCIAL_COVERAGE_VERSION),
    ASSESSMENT_VERSION: (RENDERER_VERSION, FINANCIAL_COVERAGE_VERSION),
}


def case_history(observations, *, published_by=None, known_by=None, reviews=()):
    """Replay one source/process. A missing clock cannot satisfy a cutoff on that clock."""
    _, timeline = select_evidence(observations, published_by=published_by, known_by=known_by)

    def order(key):
        return evidence_order(timeline[key], key)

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
    if canonical(replay_for_compare) != canonical(packet_for_compare):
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


def offline_bundle(packet, brief: str | None = None, *, require_institutional_valid: bool = True,
                   watch_provenance=None):
    """Package a verified replay and optional canonical brief.

    A brief and completed verification enable receipt issuance. A diagnostic
    replay can include a brief. Accounting population failures prevent export.
    """
    packet_with_assessment = dict(packet, assessment_version=ASSESSMENT_VERSION)
    checksum = verify_packet(packet_with_assessment)
    linkage = assess_linkage(packet_with_assessment)
    if not linkage['coverage']['invariants_passed']:
        raise PopulationError('Financial population or accounting invariant failed')
    if require_institutional_valid:
        require_economic_eligibility(linkage)
    if watch_provenance is not None and (brief is None or not require_institutional_valid):
        raise ValueError('Watch provenance requires an institutional brief and receipt')

    case_json = json.dumps(packet_with_assessment, indent=2, ensure_ascii=False, allow_nan=False)
    manifest_json = None if watch_provenance is None else canonical(watch_provenance)
    receipt = None
    if brief is not None:
        brief_result = _verify_canonical_brief(brief, packet_with_assessment, RENDERER_VERSION, linkage)
        if require_institutional_valid:
            draft = _receipt_fields(packet_with_assessment, checksum, brief, linkage, brief_result,
                                    watch_provenance=watch_provenance)
            # Validate the exact artifact inputs. Reload the outgoing data and
            # recompute both replay and assessment independently of the draft.
            outgoing_packet = _read_json_object(case_json, 'case.json')
            outgoing_receipt = _read_json_object(json.dumps(draft), 'brief_verification.json')
            outgoing_brief = brief.encode('utf-8').decode('utf-8')
            checks = _ExecutedChecks()
            replayed = checks.run('replay_valid', verify_packet, outgoing_packet)
            checks.run('integrity_valid', _verify_checksum, replayed, checksum)
            current = assess_linkage(outgoing_packet)
            verdict = _complete_verification(
                outgoing_packet, replayed, outgoing_brief, outgoing_receipt, current, checks, issuing=True,
                watch_provenance=(None if manifest_json is None else
                                  _read_json_object(manifest_json, WATCH_PROVENANCE_FILENAME)),
            )
            draft['institutional_verification'] = verdict
            receipt = json.dumps(draft, indent=2, allow_nan=False)

    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('case.json', case_json)
        archive.writestr('case.sha256', checksum + '\n')
        if brief is not None:
            archive.writestr('CASE_PACKET.md', brief)
            if receipt is not None:
                archive.writestr('brief_verification.json', receipt)
        if manifest_json is not None:
            archive.writestr(WATCH_PROVENANCE_FILENAME, manifest_json)
        archive.writestr(
            'README.txt',
            'For evidence replay, run python3 case_history.py case.json and compare the printed digest with case.sha256.\n'
            'For institutional verification, run a separately trusted Sunlight case_history.py on the original ZIP '
            'with --institutional. This requires a verified brief and an institutional receipt.\n'
            'Keep a separately trusted copy of the digest to detect replacement of the entire bundle.\n',
        )
        for name in (
            'case_history.py', 'award_finance.py', 'evidence_reference.py', 'watch_identity.py',
            'watch_journal.py', 'brief_verify.py', 'linkage_assessment.py', 'monetary.py',
            'economic_state.py', 'financial_observation.py', 'watch_provenance.py',
            'watch_capture.py', 'watch_projection.py',
        ):
            archive.write(Path(__file__).with_name(name), name)
    return output.getvalue()


def _receipt_profile(packet, receipt):
    assessment_version = receipt.get('assessment_version')
    renderer_version = receipt.get('renderer_version')
    coverage_version = receipt.get('financial_coverage_version')
    if renderer_version not in (LEGACY_RENDERER_VERSION, ARCHIVED_RENDERER_VERSION, RENDERER_VERSION):
        raise ValueError(f'unsupported renderer_version: {renderer_version}')
    if assessment_version not in ARCHIVE_PROFILES:
        raise ValueError(f'unsupported assessment_version: {assessment_version}')
    if assessment_version != packet.get('assessment_version'):
        raise ValueError('assessment_version mismatch between packet and receipt')
    expected_renderer, expected_coverage = ARCHIVE_PROFILES[assessment_version]
    compatible_renderer = renderer_version == expected_renderer or (
        assessment_version == ASSESSMENT_VERSION and renderer_version == ARCHIVED_RENDERER_VERSION
    )
    if not compatible_renderer or coverage_version != expected_coverage:
        raise ValueError('renderer_version or financial_coverage_version incompatible with assessment_version')
    return assessment_version, renderer_version


def _financial_qualification(assessment):
    coverage = assessment['coverage']
    unknown_current = {group: coverage[f'{group}_with_unknown_value'] for group in ('awards', 'contracts')}
    unknown_observed = {
        group: sum(row['amount'] is None or row['currency'] is None
                   for row in coverage['observations'][group]['occurrences'])
        for group in unknown_current
    }
    trace_status = assessment['trace_status']
    if coverage['fully_assessable'] and trace_status != 'INCOMPLETE' and not any(unknown_observed.values()):
        return None
    return {
        'scope': 'selected_evidence',
        'financial_position': 'QUALIFIED',
        'trace_status': trace_status,
        'unknown_current_values': unknown_current,
        'unknown_observed_values': unknown_observed,
    }


def _receipt_fields(packet, checksum, brief, assessment, brief_result, *, renderer=None, watch_provenance=None):
    version = assessment['assessment_version']
    default_renderer, coverage_version = ARCHIVE_PROFILES[version]
    renderer = renderer if renderer is not None else default_renderer
    schema, receipt_version = ((RECEIPT_SCHEMA, RECEIPT_VERSION) if version == ASSESSMENT_VERSION
                               else LEGACY_RECEIPT_PROFILE)
    fields = {
        'receipt_schema': schema,
        'receipt_version': receipt_version,
        'case_schema': SCHEMA,
        'case_version': SCHEMA.split('.')[-1],
        'renderer_version': renderer,
        'assessment_version': version,
        'financial_coverage_version': coverage_version,
        'packet_sha256': checksum,
        'assessment_sha256': digest(assessment),
        'brief_sha256': digest(brief),
        'evidence_manifest_sha256': digest(_evidence_manifest(packet)),
        'verification_level': 'institutional',
        'published_by': packet['published_by'],
        'known_by': packet['known_by'],
        'verified': brief_result.verified,
        'claims_verified': len(brief_result.claims),
        'errors': brief_result.errors,
        'warnings': brief_result.warnings,
    }
    if watch_provenance is not None:
        if version != ASSESSMENT_VERSION or watch_provenance.get('schema') != WATCH_PROVENANCE_SCHEMA:
            raise ValueError('Unsupported Watch provenance profile')
        fields['receipt_version'] = WATCH_RECEIPT_VERSION
        fields['watch_provenance_sha256'] = digest(watch_provenance)
    if renderer == RENDERER_VERSION and (qualification := _financial_qualification(assessment)) is not None:
        fields['receipt_version'] = QUALIFIED_RECEIPT_VERSION
        fields['financial_assurance'] = qualification
    return fields


def _check_receipt_field(receipt, key, expected):
    if key not in receipt:
        raise ValueError(f'brief_verification.json missing {key}')
    if canonical(receipt[key]) != canonical(expected):
        raise ValueError(f'{key} mismatch in brief_verification.json')


def _verify_receipt(receipt, expected, *, expects_verdict):
    for key, value in expected.items():
        _check_receipt_field(receipt, key, value)
    extra = receipt.keys() - expected.keys()
    if expects_verdict:
        extra.discard('institutional_verification')
    if extra:
        raise ValueError(f'brief_verification.json unexpected fields: {sorted(extra)!r}')


def _financial_position(assessment):
    coverage = assessment['coverage']
    positions = [
        (
            {currency: Decimal(value) for currency, value in coverage[f'raw_{name}_values'].items()},
            {currency: tuple(Decimal(values[key]) for key in ('gross', 'identified', 'unidentified'))
             for currency, values in coverage['observations'][f'{name}s']['currencies'].items()},
            coverage[f'{name}s_with_unknown_value'],
        )
        for name in ('award', 'contract')
    ]
    return positions, tuple(assessment[key] for key in ('link_status', 'trace_status', 'cross_release_status'))


class _ExecutedChecks:
    """Record an outcome only after its production comparison runs."""

    def __init__(self):
        self.results = {}

    def run(self, name, operation, *args, **kwargs):
        try:
            result = operation(*args, **kwargs)
        except (KeyError, TypeError, ValueError) as error:
            self.results[name] = False
            raise ValueError(f'{name}: {error}') from error
        self.results[name] = True
        return result


def _read_json_object(contents, filename):
    def reject_constant(token):
        raise ValueError(f'{filename} has an invalid JSON number {token}')

    def verify_number(token):
        try:
            number = checked_json_number(token)
        except ArithmeticError:
            raise ValueError(f'{filename} has a JSON number outside the supported range') from None
        if isinstance(number, RoundedJSONNumber):
            raise ValueError(f'{filename} has a JSON number that loses precision when decoded')
        return number

    try:
        result = json.loads(contents, object_pairs_hook=unique_evidence_fields,
                            parse_constant=reject_constant, parse_float=verify_number)
    except DuplicateEvidenceField as error:
        raise ValueError(f'{filename} has duplicate JSON keys') from error
    if not isinstance(result, dict):
        raise ValueError(f'{filename} is malformed')
    return result


def _verify_checksum(checksum, reference):
    if reference.strip() != checksum:
        raise ValueError('case.sha256 mismatch')


def _assessment_for_profile(packet, version, current=None):
    if version == ASSESSMENT_VERSION:
        return current if current is not None else assess_linkage(packet)
    return assess_linkage(
        packet,
        legacy=version == LEGACY_ASSESSMENT_VERSION,
        historical=version == ARCHIVED_ASSESSMENT_VERSION,
        phase1a_profile=version == PHASE1A_ASSESSMENT_VERSION,
    )


def _verify_assessment(packet, receipt, current):
    version, renderer = _receipt_profile(packet, receipt)
    assessment = _assessment_for_profile(packet, version, current)
    _check_receipt_field(receipt, 'assessment_sha256', digest(assessment))
    if (version == ARCHIVED_ASSESSMENT_VERSION and
            _financial_position(assessment) != _financial_position(current)):
        raise ValueError('historical_financial_position_changed')
    return assessment, renderer


def _verify_canonical_brief(brief, packet, renderer, assessment):
    result = verify_brief(brief, packet, renderer_version=renderer, assessment_override=assessment)
    if not result.verified:
        raise BriefVerificationError(result.errors)
    return result


def _complete_verification(packet, checksum, brief, receipt, current, checks, *, issuing=False,
                           watch_provenance=None):
    # Hash the deterministic assessment. The artifact-specific verdict is
    # carried by the receipt after the underlying bindings have been checked.
    assessment, renderer = checks.run('assessment_consistent', _verify_assessment, packet, receipt, current)
    version = assessment['assessment_version']
    result = checks.run(
        'brief_valid', _verify_canonical_brief, brief, packet, renderer, assessment,
    )
    requires_watch = receipt.get('receipt_version') == WATCH_RECEIPT_VERSION or 'watch_provenance_sha256' in receipt
    if requires_watch and watch_provenance is None:
        raise ValueError(f'{WATCH_PROVENANCE_FILENAME} required by the receipt')
    expected = _receipt_fields(packet, checksum, brief, assessment, result, renderer=renderer,
                               watch_provenance=watch_provenance)
    has_verdict = version == ASSESSMENT_VERSION and not issuing
    checks.run('receipt_valid', _verify_receipt, receipt, expected, expects_verdict=has_verdict)

    verdict = institutional_verdict(current['economic_eligibility'], checks.results)
    if has_verdict:
        checks.run('receipt_valid', _check_receipt_field, receipt, 'institutional_verification', verdict)
    if not verdict['institutional_valid']:
        raise InstitutionalVerificationError(verdict)
    return verdict


def _verify_archive(path, *, institutional, require_brief, trusted_watch=None):
    with zipfile.ZipFile(path) as archive:
        entries = {}
        for member in archive.infolist():
            if member.filename in ('case.json', 'case.sha256', 'CASE_PACKET.md', 'brief_verification.json',
                                    WATCH_PROVENANCE_FILENAME):
                if member.filename in entries:
                    raise ValueError(f'Bundle has duplicate member {member.filename}')
                entries[member.filename] = member
        packet = _read_json_object(archive.read(entries['case.json']), 'case.json')
        checks = _ExecutedChecks()
        checksum = checks.run('replay_valid', verify_packet, packet)
        if 'case.sha256' not in entries:
            raise ValueError('case.sha256 missing from bundle')
        checks.run('integrity_valid', _verify_checksum, checksum,
                   archive.read(entries['case.sha256']).decode('utf-8'))
        print(f'Case replay verified: {checksum}')
        print(f'Checksum verified: {checksum}')

        if institutional:
            current = assess_linkage(packet)
            require_economic_eligibility(current)

        if 'CASE_PACKET.md' not in entries:
            if institutional or require_brief:
                raise ValueError('Brief required but not found in bundle')
            print('No brief found in bundle')
            return

        brief = archive.read(entries['CASE_PACKET.md']).decode('utf-8')
        if institutional or require_brief:
            if 'brief_verification.json' not in entries:
                raise ValueError('brief_verification.json required but not found in bundle')
            receipt = _read_json_object(archive.read(entries['brief_verification.json']),
                                        'brief_verification.json')
            if institutional:
                manifest = None
                if WATCH_PROVENANCE_FILENAME in entries:
                    manifest = _read_json_object(archive.read(entries[WATCH_PROVENANCE_FILENAME]),
                                                 WATCH_PROVENANCE_FILENAME)
                _complete_verification(packet, checksum, brief, receipt, current, checks, watch_provenance=manifest)
                if trusted_watch is not None:
                    if manifest is None:
                        raise ValueError(f'{WATCH_PROVENANCE_FILENAME} required for trusted Watch verification')
                    from watch_provenance import verify_manifest

                    verify_manifest(packet, manifest, *trusted_watch)
                    print(f'Watch provenance verified at trusted journal head {manifest["journal_head"]}')
                else:
                    print('Watch provenance: UNVERIFIED')
                print('Brief verified: True')
                if _financial_qualification(current) is not None:
                    print('Financial assurance: QUALIFIED (selected evidence)')
                print('All institutional verification checks passed')
                return
            version, renderer = _receipt_profile(packet, receipt)
        else:
            version = packet.get('assessment_version', ASSESSMENT_VERSION)
            if version not in ARCHIVE_PROFILES:
                raise ValueError(f'unsupported assessment_version: {version}')

            renderer = ARCHIVE_PROFILES[version][0]
        assessment = _assessment_for_profile(packet, version)
        brief_result = verify_brief(
            brief, packet, renderer_version=renderer, assessment_override=assessment,
        )
        if not require_brief and version == ASSESSMENT_VERSION and not brief_result.verified:
            # Earlier v5 packets did not identify a renderer without a receipt.
            brief_result = verify_brief(
                brief, packet, renderer_version=ARCHIVED_RENDERER_VERSION, assessment_override=assessment,
            )
        print(f'Brief verified: {brief_result.verified}')
        if not brief_result.verified:
            if require_brief:
                raise BriefVerificationError(brief_result.errors)
            print(f'Errors: {brief_result.errors}')


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Replay and verify an exported case history offline')
    parser.add_argument('packet', type=Path)
    parser.add_argument('--require-brief', action='store_true', help='Require a verified brief in the bundle')
    parser.add_argument('--institutional', action='store_true', help='Verify institutional approval and receipt integrity')
    parser.add_argument('--trusted-watch-journal', type=Path, help='Use a separately trusted Watch journal')
    parser.add_argument('--trusted-watch-head', help='SHA-256 checkpoint obtained independently of the ZIP')
    args = parser.parse_args()
    trusted_watch = None
    if args.trusted_watch_journal is not None or args.trusted_watch_head is not None:
        if args.trusted_watch_journal is None or args.trusted_watch_head is None or not args.institutional:
            parser.error('Watch provenance requires --institutional, --trusted-watch-journal and --trusted-watch-head')
        trusted_watch = (args.trusted_watch_journal, args.trusted_watch_head)

    try:
        if args.packet.suffix == '.zip':
            _verify_archive(args.packet, institutional=args.institutional, require_brief=args.require_brief,
                            trusted_watch=trusted_watch)
        elif args.require_brief or args.institutional:
            print('ERROR: --require-brief/--institutional requires a bundle (ZIP file) containing a verified brief. '
                  'Bare case.json is not supported for institutional review.', file=sys.stderr)
            return 1
        else:
            print(verify_packet(_read_json_object(args.packet.read_text(), 'case.json')))
    except (KeyError, OSError, TypeError, ValueError, zipfile.BadZipFile) as error:
        print(f'ERROR: {error}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

"""Release-local financial evidence for canonical OCDS inputs from any publisher."""
from collections import defaultdict


def _objects(parent, key, prefix, gaps):
    values = parent.get(key)
    if values is None:
        return
    if not isinstance(values, list):
        gaps.append({'path': prefix, 'reason': 'expected_array'})
        return
    for i, value in enumerate(values):
        path = f'{prefix}/{i}'
        if isinstance(value, dict):
            yield path, value
        else:
            gaps.append({'path': path, 'reason': 'expected_object'})


def _identified(value):
    return isinstance(value, str) and bool(value.strip())


def release_finance(record):
    """Resolve explicit award references within this release. Retain unresolved contracts."""
    awards, unresolved, gaps = [], [], []
    by_id = defaultdict(list)
    for path, award in _objects(record, 'awards', '/awards', gaps):
        award_id = award.get('id')
        trace = {'ocid': record.get('ocid'), 'release_id': record.get('id'),
                 'award_id': award_id, 'award_path': path, 'award_value': award.get('value'),
                 'award_status': award.get('status'),
                 'linked_contracts': [], 'transaction_evidence': 'unobserved_in_record'}
        awards.append(trace)
        if _identified(award_id):
            by_id[award_id].append(trace)
        else:
            gaps.append({'path': path, 'reason': 'missing_or_invalid_award_id'})

    for matches in by_id.values():
        if len(matches) > 1:
            gaps.extend({'path': t['award_path'], 'reason': 'duplicate_award_id'} for t in matches)

    for path, contract in _objects(record, 'contracts', '/contracts', gaps):
        payments = []
        impl = contract.get('implementation')
        if isinstance(impl, dict):
            for pointer, payment in _objects(impl, 'transactions', path + '/implementation/transactions', gaps):
                payments.append({'path': pointer, 'id': payment.get('id'), 'date': payment.get('date'),
                                 'value': payment.get('value'), 'source': payment.get('source')})
        elif impl is not None:
            gaps.append({'path': path + '/implementation', 'reason': 'expected_object'})
        linked = {'path': path, 'id': contract.get('id'), 'status': contract.get('status'),
                  'value': contract.get('value'), 'reported_transactions': payments}
        ref = contract.get('awardID')
        matches = by_id.get(ref, []) if _identified(ref) else []
        if len(matches) == 1:
            trace = matches[0]
            trace['linked_contracts'].append(linked)
            if payments:
                trace['transaction_evidence'] = 'entries_in_record'
        else:
            reason = 'missing_or_invalid_award_reference'
            if _identified(ref):
                reason = 'ambiguous_award_reference' if matches else 'award_absent_from_release'
            unresolved.append({**linked, 'award_reference': ref, 'reason': reason})
    return {'schema': 'sunlight.release-finance.v1', 'ocid': record.get('ocid'), 'release_id': record.get('id'),
            'awards': awards, 'unresolved_contracts': unresolved, 'gaps': gaps}


def award_finance(record, award_id):
    """Select an identified award for callers reviewing an individual case."""
    matches = [t for t in release_finance(record)['awards'] if t['award_id'] == award_id]
    if not _identified(award_id) or len(matches) != 1:
        raise ValueError('Financial trace requires one identified award')
    return matches[0]

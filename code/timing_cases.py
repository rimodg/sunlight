"""Match timing observations, captures and source reviews across publishers."""
from datetime import date


def assemble_timing_cases(inbox, pairs, reviews, validate_source):
    observations = {row['result_sha256']: row for row in inbox['items']}
    indexed = {}
    for review in reviews:
        key = review['sunlight_result_sha256']
        if key in indexed or key not in observations:
            raise ValueError('Duplicate or unmatched review')
        row = observations[key]['row']
        for source, field in [('ocid', 'ocid'), ('award_id', 'award_id'),
                              ('reported_award_date', 'award_date'), ('reported_tender_end_date', 'tender_end_date'),
                              ('procurement_method', 'procurement_method')]:
            if review[source] != row[field]:
                raise ValueError('Review disagrees with sealed observation: ' + field)
        validate_source(review, row)
        indexed[key] = review

    cases = []
    for key, item in observations.items():
        row = item['row']
        pair = pairs[item['position']]
        if (row['ocid'], row['award_id'], row['award_date'], row['tender_end_date']) != (
                pair['ocid'], pair['award_id'], pair['award_date'], pair['tender_end_date']):
            raise ValueError('Capture pair disagrees with review inbox')
        review = indexed.get(key)
        case = {'item_sha256': item['item_sha256'], 'result_sha256': key, 'ocid': row['ocid'],
                'award_id': row['award_id'], 'custody': row['custody'], 'award': row['award_date'],
                'deadline': row['tender_end_date'], 'published': pair['publication_date'],
                'award_days_before_deadline': -row['days_award_after_deadline'],
                'question': 'Did the recorded deadline govern a competition for this specific award?',
                'verification_needed': 'Obtain the invitation and amendments or a publisher explanation of the field.',
                'stage': 'awaiting_source_review', 'compiled_source': review}
        if review:
            case['stage'] = 'awaiting_primary_confirmation'
            case['days_from_deadline_to_start'] = (
                date.fromisoformat(review['reported_contract_start_date'][:10]) -
                date.fromisoformat(row['tender_end_date'][:10])).days
        cases.append(case)
    return cases

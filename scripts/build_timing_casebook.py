"""Build an offline investigative casebook from a verified timing inbox."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'code'), str(ROOT / 'scripts')]
from actionlog import check_log, load_log
from award_finance import award_finance
from case_history import case_history, observation
from custody import check_results
from inbox import check_inbox, load_inbox
from measure_events_in_order import current_rule_version
from timing_cases import assemble_timing_cases
from roster import check_reference, load_roster, ROSTER_FILE

DIRECTORY = ROOT / 'research/events_in_order_2026-11-18'


def read_compiled(reference, directory):
    ocid = reference['ocid']
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', ocid):
        raise ValueError('Invalid contracting process identifier')
    raw = (directory / (ocid + '.json')).read_bytes()
    if hashlib.sha256(raw).hexdigest() != reference['mirror_response_sha256']:
        raise ValueError('Compiled record digest mismatch')
    record = json.loads(raw, parse_float=str)
    awards = [a for a in record['awards'] if a['id'] == reference['award_id']]
    if record['ocid'] != ocid or len(awards) != 1:
        raise ValueError('Compiled record does not identify a unique matching award')
    award, = awards
    tender = record['tender']
    notices = [d['url'] for d in award['documents'] if d.get('documentType') == 'awardNotice']
    if len(notices) != 1 or award['value']['currency'] != 'GBP':
        raise ValueError('Expected one UK award notice and a GBP value')
    history = case_history([observation('contracts-finder-via-d3', record, None,
        retention='parsed_compiled_record', original_sha256=reference['mirror_response_sha256'])])
    return {**reference, 'history': history, 'financial_trace': award_finance(record, award['id']),
            'title': tender['title'], 'award_value_gbp': str(award['value']['amount']),
            'reported_award_date': award['date'], 'reported_tender_end_date': tender['tenderPeriod']['endDate'],
            'reported_contract_start_date': award['contractPeriod']['startDate'],
            'procurement_method': tender['procurementMethod'], 'procurement_method_details': tender['procurementMethodDetails'],
            'published_notice': notices[0], 'compiled_record_url': f'https://d3tenders.com/contract/{ocid}.json'}


def validate_source(review, row):
    if (review['compiled_record_url'] != f"https://d3tenders.com/contract/{row['ocid']}.json"
            or not re.fullmatch(r'https://www\.contractsfinder\.service\.gov\.uk/Notice/[a-f0-9-]{36}', review['published_notice'])
            or not re.fullmatch('[0-9a-f]{64}', review['mirror_response_sha256'])):
        raise ValueError('Unexpected source reference')


def assemble(inbox, pairs, reviews):
    return assemble_timing_cases(inbox, pairs, reviews, validate_source)


def build():
    inbox = load_inbox(DIRECTORY / 'inbox.json')
    pairs_bytes = (DIRECTORY / 'pairs.json').read_bytes()
    pairs = json.loads(pairs_bytes)
    results = json.loads((DIRECTORY / 'results.json').read_bytes())
    problems = check_inbox(inbox, ROOT)
    problems += check_results(results, rule=current_rule_version(), pairs=pairs, pairs_bytes=pairs_bytes)
    problems += check_reference(results, ROOT, load_roster(ROOT, ROSTER_FILE), ROSTER_FILE)
    log = load_log(DIRECTORY / 'action-log.json')
    problems += check_log(log, ROOT)
    if log['inbox_sha256'] != inbox['inbox_sha256']:
        problems.append('Decision log references another inbox')
    if problems:
        raise ValueError('Evidence verification failed: ' + ', '.join(problems))
    review = json.loads((DIRECTORY / 'compiled-source-review.json').read_text())
    sources = [read_compiled(r, DIRECTORY / 'compiled-records') for r in review['records']]
    cases = assemble(inbox, pairs['pairs'], sources)
    standings = {item['item_sha256']: item['standing'] for item in log['items']}
    for case in cases:
        case['reviewer_decision'] = standings[case['item_sha256']]
        case['review_entries'] = [entry for entry in log['entries'] if entry['item_sha256'] == case['item_sha256']]
        if case['compiled_source']:
            case['finding_ids'] = [finding['id'] for finding in case['compiled_source']['history']['findings']
                                   if finding['award_id'] == case['award_id']]
            history = case['compiled_source']['history']
            reviews = [{**entry, 'finding_id': fid} for fid in case['finding_ids'] for entry in case['review_entries']]
            if reviews:
                case['compiled_source']['history'] = case_history(history['observations'], reviews=reviews)
    return {'decision_log_head': log['head_sha256'], 'schema': 'sunlight.timing-casebook.v1', 'screened_pairs': results['population'],
            'outcomes': results['states'], 'review_date': review['review_date'],
            'source_lineage': 'D3 Tenders republishes Contracts Finder data. Agreement checks transcription. Both share a publisher.',
            'cases': cases}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    print(json.dumps(build(), indent=2))

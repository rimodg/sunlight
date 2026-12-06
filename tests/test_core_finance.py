from decimal import Decimal
from itertools import permutations

import pytest
from fastapi.testclient import TestClient

from api import app
from award_finance import release_finance
from case_history import case_history, observation
from linkage_assessment import assess_linkage
from sunlight_core import ExecutionMode, SunlightPipeline


def test_linked_award_value_is_independent_of_award_and_contract_order():
    awards = [
        {'id': 'A', 'value': {'amount': 100, 'currency': 'GBP'}},
        {'id': 'B', 'value': {'amount': 150, 'currency': 'GBP'}},
    ]
    contracts = [
        {'id': 'X', 'awardID': 'A', 'value': {'amount': 50, 'currency': 'GBP'}},
        {'id': 'Y', 'awardID': 'B', 'value': {'amount': 50, 'currency': 'GBP'}},
    ]
    for award_order in permutations(awards):
        for contract_order in permutations(contracts):
            record = {
                'ocid': 'test-process', 'id': 'release-1', 'date': '2026-01-01T00:00:00Z',
                'awards': list(award_order), 'contracts': list(contract_order),
            }
            packet = case_history([observation('test-publisher', record, record['date'])])
            coverage = assess_linkage(packet)['coverage']
            value = coverage['value_coverage']['GBP']
            assert Decimal(value['numerator']) == Decimal(value['denominator']) == 250
            assert Decimal(value['ratio']) == 1
            assert Decimal(coverage['unlinked_award_value']['GBP']) == 0


@pytest.mark.parametrize(('profile', 'currency'), [
    ('france_pnf', 'EUR'), ('us_federal', 'USD'), ('uk_central_government', 'GBP')
])
def test_analysis_entry_points_use_the_same_core_trace(profile, currency):
    payment = {'amount': -12.5, 'currency': currency}
    record = {'ocid': 'test-process', 'id': 'release-1',
              'awards': [{'id': 'A'}, {'id': 'B'}],
              'contracts': [{'awardID': 'B', 'implementation': {'transactions': [{'value': payment}]}}]}
    expected = release_finance(record)
    for mode in ExecutionMode:
        dossier = SunlightPipeline().ingest(record, mode=mode)
        assert dossier.to_dict()['financial_trace'] == expected
    client = TestClient(app)
    single = client.post('/analyze', json={'profile': profile, 'contract': record})
    batch = client.post('/batch', json={'profile': profile, 'contracts': [record]})
    assert single.status_code == batch.status_code == 200
    assert single.json()['financial_trace'] == batch.json()['results'][0]['financial_trace'] == expected
    a, b = expected['awards']
    assert a['linked_contracts'] == []
    transaction, = b['linked_contracts'][0]['reported_transactions']
    assert transaction['value'] == payment
    assert transaction['path'] == '/contracts/0/implementation/transactions/0'


def test_partial_and_ambiguous_releases_preserve_unattributed_evidence():
    record = {'ocid': 'process', 'awards': [{'id': 'duplicate'}, {'id': 'duplicate'}, {}],
              'contracts': [{'awardID': 'duplicate'}, {'awardID': 'earlier', 'implementation': {
                  'transactions': [{'value': {'amount': 0}}, None]}}, {}]}
    trace = release_finance(record)
    assert all(not a['linked_contracts'] for a in trace['awards'])
    unresolved = trace['unresolved_contracts']
    assert [c['reason'] for c in unresolved] == [
        'ambiguous_award_reference', 'award_absent_from_release', 'missing_or_invalid_award_reference']
    assert unresolved[1]['reported_transactions'][0]['value'] == {'amount': 0}
    assert {g['path'] for g in trace['gaps']} == {
        '/awards/0', '/awards/1', '/awards/2', '/contracts/1/implementation/transactions/1'}

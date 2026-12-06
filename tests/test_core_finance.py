import pytest
from fastapi.testclient import TestClient

from api import app
from award_finance import release_finance
from sunlight_core import ExecutionMode, SunlightPipeline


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

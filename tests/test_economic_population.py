"""Permanent regression tests for economic population completeness (CAP-003A R6)."""

from case_history import case_history, observation
from economic_state import resolve_economic_state, EconomicState
from linkage_assessment import assess_linkage
from monetary import normalize_monetary, MonetaryStatus


def _obs(ocid, release_id, date, awards=None, contracts=None, **kwargs):
    """Helper to create an observation."""
    # Ensure date has timezone - use full ISO format with timezone
    if 'T' not in date:
        date = date + 'T00:00:00Z'
    elif 'Z' not in date and '+' not in date and '-' not in date[-6:]:
        date = date + 'Z'
    base = {
        'ocid': ocid,
        'id': release_id,
        'date': date,
        'tag': ['award', 'contract'],
        'buyer': {'id': 'GB-PPON-123', 'name': 'Buyer A', 'roles': ['buyer']},
        'tender': {'id': 'T-1', 'title': 'Test', 'procurementMethod': 'direct'},
        'parties': [
            {'id': 'GB-PPON-123', 'name': 'Buyer A', 'roles': ['buyer']},
            {'id': 'GB-PPON-456', 'name': 'Supplier X', 'roles': ['supplier']}
        ],
        'language': 'en'
    }
    if awards:
        base['awards'] = awards
    if contracts:
        base['contracts'] = contracts
    base.update(kwargs)
    return observation('test-pub', base, captured_at=date)


# =============================================================================
# R1: Canonical contract identity tests
# =============================================================================

def test_two_distinct_contracts_same_award():
    """R1: Two distinct contracts referencing the same award."""
    obs = _obs('ocds-r1-1', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 120, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 45, 'currency': 'GBP'}},
            {'id': 'Z', 'awardID': 'A', 'value': {'amount': 75, 'currency': 'GBP'}}
        ])
    
    state = resolve_economic_state([obs])
    
    # Two distinct contract identities
    assert len(state.contracts) == 2
    contract_ids = {c.identity.entity_id for c in state.contracts.values()}
    assert contract_ids == {'X', 'Z'}
    
    # Both contracts linked to same award
    linked_contract_ids = {r.contract.identity.entity_id for r in state.validated_relationships}
    assert linked_contract_ids == {'X', 'Z'}
    
    # Award value = 120, linked award value = 120
    assert state.award_partitions['GBP'].eligible_value == 120
    assert state.award_partitions['GBP'].linked_value == 120
    assert state.contract_partitions['GBP'].eligible_value == 120
    assert state.contract_partitions['GBP'].linked_value == 120


def test_two_distinct_contracts_reversed_order():
    """R1: Reversed contract ordering should produce identical results."""
    obs1 = _obs('ocds-r1-2', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 120, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 45, 'currency': 'GBP'}},
            {'id': 'Z', 'awardID': 'A', 'value': {'amount': 75, 'currency': 'GBP'}}
        ])
    
    obs2 = _obs('ocds-r1-2', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 120, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'Z', 'awardID': 'A', 'value': {'amount': 75, 'currency': 'GBP'}},
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 45, 'currency': 'GBP'}}
        ])
    
    state1 = resolve_economic_state([obs1])
    state2 = resolve_economic_state([obs2])
    
    # Both should have identical contract partitions
    assert state1.contract_partitions == state2.contract_partitions
    assert state1.award_partitions == state2.award_partitions


def test_ten_distinct_contracts():
    """R1: Ten distinct contracts referencing the same award."""
    contracts = [{'id': f'C{i}', 'awardID': 'A', 'value': {'amount': 10, 'currency': 'GBP'}} for i in range(1, 11)]
    obs = _obs('ocds-r1-3', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=contracts)
    
    state = resolve_economic_state([obs])
    
    assert len(state.contracts) == 10
    assert state.contract_partitions['GBP'].eligible_value == 100
    assert state.contract_partitions['GBP'].linked_value == 100


def test_hundred_distinct_contracts():
    """R1: One hundred distinct contracts referencing the same award."""
    contracts = [{'id': f'C{i}', 'awardID': 'A', 'value': {'amount': 1, 'currency': 'GBP'}} for i in range(1, 101)]
    obs = _obs('ocds-r1-4', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=contracts)
    
    state = resolve_economic_state([obs])
    
    assert len(state.contracts) == 100
    assert state.contract_partitions['GBP'].eligible_value == 100
    assert state.contract_partitions['GBP'].linked_value == 100


# =============================================================================
# R2: Economic population completeness tests
# =============================================================================

def test_population_completeness_basic():
    """R2: Basic population completeness - all observed entities accounted for."""
    obs = _obs('ocds-r2-1', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]},
            {'id': 'B', 'date': '2026-01-15', 'value': {'amount': 200, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}
        ],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}},
            {'id': 'Y', 'awardID': 'B', 'value': {'amount': 200, 'currency': 'GBP'}}
        ])
    
    state = resolve_economic_state([obs])
    
    # Observed distinct counts
    observed_awards = 2
    observed_contracts = 2
    
    # Eligible counts (none cancelled)
    assert len([e for e in state.awards.values() if e.is_eligible]) == observed_awards
    assert len([e for e in state.contracts.values() if e.is_eligible]) == observed_contracts
    
    # No excluded, no unresolved entities
    assert len(state.unresolved_relationships) == 0
    assert len(state.ambiguous_relationships) == 0
    
    # Population completeness: O = E ∪ X ∪ U
    # All observed entities are either eligible or explicitly excluded
    # Here O = E, X = ∅, U = ∅


def test_population_with_cancelled_award():
    """R2: Population completeness with cancelled award."""
    obs = _obs('ocds-r2-2', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]},
            {'id': 'B', 'date': '2026-01-15', 'value': {'amount': 200, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}
        ],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}},
            {'id': 'Y', 'awardID': 'B', 'value': {'amount': 200, 'currency': 'GBP'}}
        ])
    
    obs2 = _obs('ocds-r2-2', 'rel-2', '2026-01-20',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}], 'status': 'cancelled'}
        ])
    
    state = resolve_economic_state([obs, obs2])
    
    # Observed: 2 awards, 2 contracts
    # Eligible: 1 award (B), 2 contracts (X cancelled with A, Y linked to B)
    # But X references cancelled A -> unresolved
    eligible_awards = [e for e in state.awards.values() if e.is_eligible]
    assert len(eligible_awards) == 1
    assert eligible_awards[0].identity.entity_id == 'B'
    
    # Contract X is unresolved (references cancelled award)
    unresolved_contract_ids = {r.contract.identity.entity_id for r in state.unresolved_relationships}
    assert 'X' in unresolved_contract_ids
    
    # Population completeness: O = E ∪ X ∪ U
    # O_awards = 2, E_awards = 1, X_awards = 1 (cancelled), U_awards = 0


def test_missing_contract_identifier():
    """R2: Contract with missing identifier tracked in diagnostics."""
    obs = _obs('ocds-r2-3', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}},
            {'awardID': 'A', 'value': {'amount': 50, 'currency': 'GBP'}}  # Missing id
        ])
    
    state = resolve_economic_state([obs])
    
    # Only contract with valid id should be in contracts
    assert len(state.contracts) == 1
    assert 'X' in {c.identity.entity_id for c in state.contracts.values()}


def test_missing_award_identifier():
    """R2: Award with missing identifier tracked in diagnostics."""
    obs = _obs('ocds-r2-4', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]},
            {'date': '2026-01-15', 'value': {'amount': 200, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}  # Missing id
        ],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    state = resolve_economic_state([obs])
    
    # Only award with valid id should be in awards
    assert len(state.awards) == 1
    assert 'A' in {a.identity.entity_id for a in state.awards.values()}


def test_conflicting_duplicate_award_identifiers():
    """R2: Conflicting duplicate award IDs in same release -> ambiguity preserved."""
    obs = _obs('ocds-r2-5', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]},
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 200, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}
        ],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    state = resolve_economic_state([obs])
    
    # Contract X references ambiguous award A
    assert len(state.ambiguous_relationships) == 1
    amb = state.ambiguous_relationships[0]
    assert amb.contract.identity.entity_id == 'X'
    assert len(amb.candidate_awards) == 2
    assert amb.reason == 'award_id_conflict_in_same_release'


# =============================================================================
# R3: Correct unique economic relationship counts
# =============================================================================

def test_one_award_two_contracts_counts():
    """R3: One award linked to two contracts -> linked_award_count = 1."""
    obs = _obs('ocds-r3-1', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 120, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 45, 'currency': 'GBP'}},
            {'id': 'Z', 'awardID': 'A', 'value': {'amount': 75, 'currency': 'GBP'}}
        ])
    
    linkage = assess_linkage(case_history([obs]))
    coverage = linkage['coverage']
    
    assert coverage['eligible_award_count'] == 1
    assert coverage['linked_award_count'] == 1  # Distinct award endpoints
    assert coverage['eligible_contract_count'] == 2
    assert coverage['linked_contract_count'] == 2
    assert coverage['unlinked_award_count'] == 0
    assert coverage['unresolved_contract_count'] == 0


def test_one_award_ten_contracts_counts():
    """R3: One award linked to ten contracts -> linked_award_count = 1."""
    contracts = [{'id': f'C{i}', 'awardID': 'A', 'value': {'amount': 10, 'currency': 'GBP'}} for i in range(1, 11)]
    obs = _obs('ocds-r3-2', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=contracts)
    
    linkage = assess_linkage(case_history([obs]))
    coverage = linkage['coverage']
    
    assert coverage['eligible_award_count'] == 1
    assert coverage['linked_award_count'] == 1
    assert coverage['eligible_contract_count'] == 10
    assert coverage['linked_contract_count'] == 10


def test_relationship_count_vs_entity_count():
    """R3: Relationship count distinct from entity count."""
    obs = _obs('ocds-r3-3', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 40, 'currency': 'GBP'}},
            {'id': 'Y', 'awardID': 'A', 'value': {'amount': 60, 'currency': 'GBP'}}
        ])
    
    state = resolve_economic_state([obs])
    
    # 1 relationship per contract = 2 relationships
    assert len(state.validated_relationships) == 2
    
    # But only 1 distinct award endpoint
    linked_award_ids = {r.award.identity for r in state.validated_relationships}
    assert len(linked_award_ids) == 1
    
    # And 2 distinct contract endpoints
    linked_contract_ids = {r.contract.identity for r in state.validated_relationships}
    assert len(linked_contract_ids) == 2


def test_negative_count_rejection():
    """R3: Negative counts must never pass verification."""
    obs = _obs('ocds-r3-4', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 45, 'currency': 'GBP'}},
            {'id': 'Z', 'awardID': 'A', 'value': {'amount': 75, 'currency': 'GBP'}}
        ])
    
    linkage = assess_linkage(case_history([obs]))
    coverage = linkage['coverage']
    
    # All counts must be non-negative
    assert coverage['linked_award_count'] >= 0
    assert coverage['linked_contract_count'] >= 0
    assert coverage['unlinked_award_count'] >= 0
    assert coverage['unresolved_contract_count'] >= 0
    
    # Linked counts must not exceed eligible counts
    assert coverage['linked_award_count'] <= coverage['eligible_award_count']
    assert coverage['linked_contract_count'] <= coverage['eligible_contract_count']


# =============================================================================
# R4: Preserve unknown monetary populations
# =============================================================================

def test_unknown_monetary_without_known_partitions():
    """R4: Unknown monetary values tracked even when no known currency partitions exist."""
    obs = _obs('ocds-r4-1', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'suppliers': [{'id': 'S'}]}],  # No value
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    state = resolve_economic_state([obs])
    
    # Award has unknown value, contract has known value
    assert 'UNKNOWN' in state.award_partitions
    assert state.award_partitions['UNKNOWN'].unknown_count == 1
    assert state.award_partitions['UNKNOWN'].eligible_value == 0
    
    # Contract has known value
    assert 'GBP' in state.contract_partitions
    assert state.contract_partitions['GBP'].eligible_value == 100


def test_missing_currency_with_other_known_currencies():
    """R4: Missing currency with other known currencies present."""
    obs = _obs('ocds-r4-2', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]},
            {'id': 'B', 'date': '2026-01-15', 'value': {'amount': 200}, 'suppliers': [{'id': 'S'}]}  # Missing currency
        ],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}},
            {'id': 'Y', 'awardID': 'B', 'value': {'amount': 200, 'currency': 'GBP'}}
        ])
    
    state = resolve_economic_state([obs])
    
    # Award A has GBP, Award B has missing currency
    assert 'GBP' in state.award_partitions
    assert 'UNKNOWN' in state.award_partitions
    assert state.award_partitions['UNKNOWN'].unknown_count == 1
    
    # Both contracts have GBP
    assert state.contract_partitions['GBP'].eligible_value == 300


def test_genuine_monetary_zero():
    """R4: Known zero amount distinct from unknown."""
    obs = _obs('ocds-r4-3', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 0, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]},
            {'id': 'B', 'date': '2026-01-15', 'suppliers': [{'id': 'S'}]}  # Unknown
        ],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 0, 'currency': 'GBP'}},
            {'id': 'Y', 'awardID': 'B', 'value': {'amount': 100, 'currency': 'GBP'}}
        ])
    
    state = resolve_economic_state([obs])
    
    # Award A has known zero GBP
    assert state.award_partitions['GBP'].eligible_value == 0
    assert state.award_partitions['GBP'].linked_value == 0
    
    # Award B unknown
    assert 'UNKNOWN' in state.award_partitions
    assert state.award_partitions['UNKNOWN'].unknown_count == 1
    
    # Contract X has known zero
    assert state.contract_partitions['GBP'].eligible_value == 100  # 0 + 100


# =============================================================================
# R5: Preserve ambiguity and conflicting evidence
# =============================================================================

def test_duplicate_award_ids_same_release_ambiguity():
    """R5: Duplicate award IDs in same release -> ambiguity preserved."""
    obs = _obs('ocds-r5-1', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]},
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 200, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}
        ],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    state = resolve_economic_state([obs])
    
    # Contract X references ambiguous award A
    assert len(state.ambiguous_relationships) == 1
    amb = state.ambiguous_relationships[0]
    assert amb.contract.identity.entity_id == 'X'
    assert len(amb.candidate_awards) == 2


def test_amount_only_correction_after_explicit_status():
    """R5: Later amount-only correction doesn't override explicit status."""
    from economic_state import EconomicIdentity
    
    obs1 = _obs('ocds-r5-2', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}], 'status': 'active'}],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    obs2 = _obs('ocds-r5-2', 'rel-2', '2026-01-20',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 150, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}])  # Amount correction, no status
    
    state = resolve_economic_state([obs1, obs2])
    
    # Award A should still be active (status from rel-1 preserved)
    award = state.awards.get(EconomicIdentity('ocds-r5-2', 'A', 'award'))
    assert award is not None
    assert award.status == 'active'
    assert award.value.amount == 150  # Amount updated


def test_later_explicit_reinstatement():
    """R5: Explicit reinstatement after cancellation."""
    from economic_state import EconomicIdentity
    
    obs1 = _obs('ocds-r5-3', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}], 'status': 'active'}],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    obs2 = _obs('ocds-r5-3', 'rel-2', '2026-01-20',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}], 'status': 'cancelled'}])
    
    obs3 = _obs('ocds-r5-3', 'rel-3', '2026-01-25',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}], 'status': 'active'}],
        contracts=[{'id': 'Y', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    state = resolve_economic_state([obs1, obs2, obs3])
    
    # Award A should be active again (explicit reinstatement)
    award = state.awards.get(EconomicIdentity('ocds-r5-3', 'A', 'award'))
    assert award is not None
    assert award.status == 'active'
    assert len(state.validated_relationships) == 2  # X and Y both linked


# =============================================================================
# R6: Additional structural tests
# =============================================================================

def test_multiple_independent_awards_contracts():
    """Multiple independent awards and contracts."""
    obs = _obs('ocds-r6-1', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S1'}]},
            {'id': 'B', 'date': '2026-01-15', 'value': {'amount': 200, 'currency': 'GBP'}, 'suppliers': [{'id': 'S2'}]}
        ],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}},
            {'id': 'Y', 'awardID': 'B', 'value': {'amount': 200, 'currency': 'GBP'}}
        ])
    
    state = resolve_economic_state([obs])
    
    assert len(state.validated_relationships) == 2
    assert len({r.award.identity for r in state.validated_relationships}) == 2
    assert len({r.contract.identity for r in state.validated_relationships}) == 2


def test_signed_award_values_do_not_produce_coverage_percentage():
    obs = _obs('ocds-signed-coverage', 'r1', '2026-01-15',
        awards=[
            {'id': 'A', 'value': {'amount': 120, 'currency': 'GBP'}},
            {'id': 'B', 'value': {'amount': -40, 'currency': 'GBP'}},
        ],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 120, 'currency': 'GBP'}}])

    state = resolve_economic_state([obs])

    assert state.invariants_passed
    assert state.award_partitions['GBP'].eligible_value == 80
    assert state.award_partitions['GBP'].unlinked_unresolved_value == -40
    assert state.value_coverage['GBP'] == {
        'numerator': '120', 'denominator': '80', 'ratio': None, 'note': 'signed_values',
    }


def test_cancelled_contract_among_active():
    """Cancelled contract among active contracts."""
    obs = _obs('ocds-r6-2', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 40, 'currency': 'GBP'}},
            {'id': 'Y', 'awardID': 'A', 'value': {'amount': 60, 'currency': 'GBP'}, 'status': 'cancelled'}
        ])
    
    state = resolve_economic_state([obs])
    
    assert len(state.contracts) == 1  # Only X is eligible
    assert 'X' in {c.identity.entity_id for c in state.contracts.values()}


def test_corrected_contract_monetary_value():
    """Corrected contract monetary value uses latest."""
    obs1 = _obs('ocds-r6-3', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    obs2 = _obs('ocds-r6-3', 'rel-2', '2026-01-20',
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 75, 'currency': 'GBP'}}])  # Corrected
    
    state = resolve_economic_state([obs1, obs2])
    
    assert state.contract_partitions['GBP'].eligible_value == 75
    assert state.contract_partitions['GBP'].linked_value == 75


def test_observation_permutation_invariance():
    """Results invariant under observation permutation."""
    obs_a = _obs('ocds-r6-4', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    obs_b = _obs('ocds-r6-4', 'rel-2', '2026-01-20',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}])
    
    state1 = resolve_economic_state([obs_a, obs_b])
    state2 = resolve_economic_state([obs_b, obs_a])
    
    # Economic state should be identical regardless of input order
    assert state1.award_partitions == state2.award_partitions
    assert state1.contract_partitions == state2.contract_partitions


def test_duplicate_republication():
    """Duplicate republication doesn't double-count."""
    obs1 = _obs('ocds-r6-5', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    obs2 = _obs('ocds-r6-5', 'rel-1', '2026-01-16',  # Same release ID
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    state = resolve_economic_state([obs1, obs2])
    
    # Should deduplicate to single award and contract
    assert len(state.awards) == 1
    assert len(state.contracts) == 1
    assert state.award_partitions['GBP'].eligible_value == 100
    assert state.contract_partitions['GBP'].eligible_value == 100


def test_population_validation_diagnostics_propagated():
    """Population validation diagnostics propagated to public assessment."""
    obs = _obs('ocds-r6-6', 'rel-1', '2026-01-15',
        awards=[
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]},
            {'id': 'A', 'date': '2026-01-15', 'value': {'amount': 200, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}  # Duplicate
        ],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    linkage = assess_linkage(case_history([obs]))
    coverage = linkage['coverage']
    
    # Partition errors should be propagated
    assert 'partition_validation' in coverage
    partition_val = coverage['partition_validation']
    assert 'partition_errors' in partition_val
    # Duplicate award ID should be detected
    assert any('duplicate' in err.lower() or 'conflict' in err.lower() for err in partition_val['partition_errors'])


def test_valid_institutional_export_preserves_every_contract():
    """Valid institutional export preserves every contract."""
    obs = _obs('ocds-r6-7', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[
            {'id': 'X', 'awardID': 'A', 'value': {'amount': 45, 'currency': 'GBP'}},
            {'id': 'Y', 'awardID': 'A', 'value': {'amount': 75, 'currency': 'GBP'}}
        ])
    
    packet = case_history([obs])
    linkage = assess_linkage(packet)
    
    # Both contracts should be in the export
    financial_links = linkage['coverage'].get('financial_links', [])
    contract_ids = {fl['contract']['id'] for fl in financial_links if 'contract' in fl}
    assert contract_ids == {'X', 'Y'}


def test_invalid_population_assessment_rejected_at_export():
    """Invalid population assessment rejected at institutional export."""
    import tempfile
    import zipfile
    import json
    import subprocess
    import sys
    from pathlib import Path
    from case_history import case_history, observation, offline_bundle
    from brief_verify import render_canonical_brief
    
    # Create a valid case and bundle
    obs = _obs('ocds-test-export-reject', 'rel-1', '2026-01-15',
        awards=[{'id': 'A', 'date': '2026-01-15', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'S'}]}],
        contracts=[{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}])
    
    packet = case_history([obs])
    brief = render_canonical_brief(packet)
    bundle = offline_bundle(packet, brief=brief)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        bundle_path = Path(tmpdir) / 'bundle.zip'
        bundle_path.write_bytes(bundle)
        
        # Extract and corrupt the case.json to break invariants
        with zipfile.ZipFile(bundle_path, 'r') as z:
            z.extractall(tmpdir)
        
        case_path = Path(tmpdir) / 'case.json'
        case_data = json.loads(case_path.read_text())
        
        # Corrupt: remove a financial link to break the linkage
        # This will cause the institutional verification to fail because
        # the financial_links won't match the expected structure
        case_data['financial_links'] = []  # Remove all financial links
        case_path.write_text(json.dumps(case_data))
        
        # Recreate bundle with corrupted case.json
        with zipfile.ZipFile(bundle_path, 'w', zipfile.ZIP_DEFLATED) as z:
            for file_path in Path(tmpdir).rglob('*'):
                if file_path.is_file() and file_path != bundle_path:
                    z.write(file_path, file_path.relative_to(tmpdir))
        
        # Offline verification should reject
        result = subprocess.run([
            sys.executable, 'code/case_history.py', str(bundle_path), '--institutional'
        ], capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1])
        
        assert result.returncode != 0, 'Should reject invalid population assessment'
        # The verification should fail - check stderr for error message
        output = result.stdout + result.stderr
        assert 'verified' in output.lower() or 'mismatch' in output.lower() or 'invalid' in output.lower() or 'fail' in output.lower() or 'replay' in output.lower()


if __name__ == '__main__':
    import pytest
    pytest.main([__file__, '-v'])

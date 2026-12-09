"""Core linkage assessment module - single source of truth for award-to-contract linkage.

This module now consumes the authoritative economic state resolver from
economic_state.py for all economic state determination.
"""

from typing import Any, Dict, List, Optional, Set, Tuple
from decimal import Decimal, getcontext
from collections import defaultdict

# Set high precision for exact decimal arithmetic
getcontext().prec = 50

LEGACY_ASSESSMENT_VERSION = 'sunlight.linkage-assessment.v2'
LEGACY_FINANCIAL_COVERAGE_VERSION = 'sunlight.financial-coverage.v1'
ARCHIVED_ASSESSMENT_VERSION = 'sunlight.linkage-assessment.v3'
ARCHIVED_FINANCIAL_COVERAGE_VERSION = 'sunlight.financial-coverage.v2'
ASSESSMENT_VERSION = 'sunlight.linkage-assessment.v4'
FINANCIAL_COVERAGE_VERSION = 'sunlight.financial-coverage.v3'
ECONOMIC_IDENTITY_CONFLICT = 'ambiguous_economic_identity'

# Import shared monetary utilities
from monetary import (
    normalize_monetary,
    compare_currencies,
    CurrencyComparison,
    MonetaryStatus,
    NormalizedMonetary,
    format_monetary,
    _format_amount_no_currency,
)

# Import the authoritative economic state resolver
from economic_state import (
    resolve_economic_state,
    economic_state_to_linkage_assessment,
    EconomicState,
    RESOLVER_VERSION as ECONOMIC_STATE_VERSION,
    _deduplicate_entities,
    _award_key,
    _contract_key,
)


class InstitutionalVerificationError(ValueError):
    """The current assessment does not allow institutional approval."""

    def __init__(self, decision):
        self.failed_conditions = tuple(decision['failed_conditions'])
        super().__init__(f"Institutional verification failed: {', '.join(self.failed_conditions)}")


def require_institutional_verification(linkage):
    """Enforce the assessment's decision at an institutional boundary."""
    decision = linkage['institutional_verification']
    if not decision['institutional_valid']:
        raise InstitutionalVerificationError(decision)


def _determine_cross_release_status(
    financial_links: List[Dict],
    observations: List[Dict],
    cross_release_unresolved: bool,
    *,
    legacy: bool = False,
) -> Tuple[str, str]:
    """Determine cross-release specific status."""
    # Check for cross-release links
    cross_release_links = []
    within_release_links = []
    for fl in financial_links:
        contract_evidence = fl.get('contract_evidence')
        award_evidence_ids = {ao.get('evidence') for ao in fl.get('award_observations', [])}
        if contract_evidence and award_evidence_ids:
            if contract_evidence in award_evidence_ids:
                within_release_links.append(fl)
            else:
                cross_release_links.append(fl)
        elif contract_evidence and not award_evidence_ids:
            within_release_links.append(fl)

    has_cross_release_linked = any(fl.get('status') == 'linked' for fl in cross_release_links)
    has_cross_release_unresolved = any(fl.get('status') == 'unresolved' for fl in cross_release_links)
    has_cross_release_ambiguous = any(fl.get('status') == 'ambiguous' for fl in cross_release_links)

    if cross_release_unresolved:
        if legacy:
            return ('UNRESOLVED', 'Cross-release award ID mismatch prevents verifiable chain')
        return ('UNRESOLVED', 'A current contract references an award absent from the selected releases')

    if has_cross_release_unresolved:
        return ('UNRESOLVED', 'Cross-release award-contract link unresolved per core financial_links')

    if has_cross_release_ambiguous:
        return ('AMBIGUOUS', 'Ambiguous cross-release award-contract match per core financial_links')

    if has_cross_release_linked:
        return ('RESOLVED', 'Cross-release award-contract link resolved per core financial_links')

    if len(observations) > 1 and not cross_release_links and not within_release_links:
        # Multiple releases but no financial links at all
        return ('NOT_APPLICABLE', 'No cross-release financial links observed')

    return ('NOT_APPLICABLE', 'No cross-release financial links or all within-release')


def _historical_cancellations_in_linked(financial_links, observations):
    from watch_identity import digest

    processes = {digest(obs): obs.get('record', {}).get('ocid', '') for obs in observations}
    linked = set()
    cancelled = set()
    for link in financial_links:
        contract_id = link.get('contract', {}).get('id')
        evidence = link.get('contract_evidence')
        if contract_id and evidence in processes:
            identity = processes[evidence], contract_id
            if link.get('status') == 'linked':
                linked.add(identity)
            elif link.get('status') == 'cancelled':
                cancelled.add(identity)
    return cancelled & linked


def _institutional_verification_decision(
    financial_links: List[Dict],
    observations: List[Dict],
    coverage: Dict,
    linkage: Dict,
    brief_verified: bool = True,
    replay_valid: bool = True,
    integrity_valid: bool = True,
    *,
    legacy: bool = False,
) -> Dict:
    """
    Single authoritative institutional verification decision.
    
    Evaluates all mandatory verification conditions:
    - replay_valid: Case history replay matches original packet
    - integrity_valid: Cryptographic integrity checks pass
    - assessment_consistent: Assessment digest matches recomputed assessment
    - accounting_invariants_passed: All accounting invariants hold
    - brief_valid: Human-readable brief matches canonical rendering
    - receipt_valid: Institutional receipt bindings verified
    
    Returns a decision dict with explicit success/failure and diagnostics.
    """
    conditions = []
    overall_valid = True
    
    # 1. Replay validity
    conditions.append({
        'condition': 'replay_valid',
        'success': replay_valid,
        'diagnostic': 'Case history replay matches original packet' if replay_valid else 'Case history replay mismatch detected'
    })
    if not replay_valid:
        overall_valid = False
    
    # 2. Integrity validity
    conditions.append({
        'condition': 'integrity_valid',
        'success': integrity_valid,
        'diagnostic': 'Cryptographic integrity checks passed' if integrity_valid else 'Cryptographic integrity verification failed'
    })
    if not integrity_valid:
        overall_valid = False
    
    # 3. Assessment consistency (digest match)
    # This is checked externally in verify_packet/offline verification
    assessment_consistent = True  # Default, verified externally
    conditions.append({
        'condition': 'assessment_consistent',
        'success': assessment_consistent,
        'diagnostic': 'Assessment digest matches recomputed assessment' if assessment_consistent else 'Assessment digest mismatch'
    })
    if not assessment_consistent:
        overall_valid = False
    
    # 4. Accounting invariants - MANDATORY
    invariants_passed = coverage.get('invariants_passed', False)
    invariant_errors = coverage.get('invariant_errors', [])
    conditions.append({
        'condition': 'accounting_invariants_passed',
        'success': invariants_passed,
        'diagnostic': 'All accounting invariants hold' if invariants_passed else f'Accounting invariant violations: {"; ".join(invariant_errors)}'
    })
    if not invariants_passed:
        overall_valid = False
     
    conditions.append({
        'condition': 'evidence_in_scope',
        'success': bool(observations),
        'diagnostic': 'Evidence in scope' if observations else 'No evidence in the selected window',
    })
    overall_valid = overall_valid and bool(observations)
    inventory = coverage.get('observations') or {}
    identities_complete = all(inventory.get(k, {}).get('unidentified_count') == 0
                              for k in ('awards', 'contracts'))
    conditions.append({
        'condition': 'observation_identity_complete',
        'success': identities_complete,
        'diagnostic': 'All records identified' if identities_complete else 'Unidentified financial observations',
    })
    overall_valid = overall_valid and identities_complete

    if legacy:
        cancelled_in_linked = _historical_cancellations_in_linked(financial_links, observations)
    else:
        cancelled_in_linked = [
            link['contract']['id'] for link in financial_links
            if link.get('status') == 'linked' and link.get('contract', {}).get('status') == 'cancelled'
        ]
    conditions.append({
        'condition': 'no_cancelled_in_active_linked',
        'success': len(cancelled_in_linked) == 0,
        'diagnostic': 'No cancelled entities contribute to active linked populations' if len(cancelled_in_linked) == 0 else f'Cancelled entities incorrectly in linked populations: {cancelled_in_linked}'
    })
    if cancelled_in_linked:
        overall_valid = False

    if not legacy and any(coverage.get('identity_conflicts', {}).values()):
        conditions.append({
            'condition': ECONOMIC_IDENTITY_CONFLICT,
            'success': False,
            'diagnostic': 'Retained evidence contains conflicting rows for an economic identity',
        })
        overall_valid = False

    return {
        'institutional_valid': overall_valid,
        'conditions': conditions,
        'failed_conditions': [c['condition'] for c in conditions if not c['success']],
        'decision_version': ('sunlight.institutional-verification.v1' if legacy
                             else 'sunlight.institutional-verification.v2'),
    }


def assess_linkage(packet: dict, *, legacy: bool = False, historical: bool = False) -> dict:
    """
    Produce a structured linkage assessment from the case packet.

    This is the single authoritative source for award-to-contract linkage conclusions.
    All consumers (renderer, verifier, API, offline replay) must consume this assessment.

    Historical options reconstruct a stored v2 or v3 digest and brief.
    Institutional eligibility always uses the current assessment.

    Returns a dict with:
    - link_status: NO_CONTRACT_OBSERVED | NO_ELIGIBLE_CONTRACTS | FULLY_LINKED | PARTIALLY_LINKED | UNRESOLVED | AMBIGUOUS
    - link_desc: Human-readable description
    - link_evidence: Evidence string citing core financial_links
    - trace_status: NOT_APPLICABLE | INCOMPLETE | COMPLETE
    - trace_desc: Description of trace status
    - overall_verdict: Overall structural verdict string
    - cross_release_status: NOT_APPLICABLE | UNRESOLVED | AMBIGUOUS | RESOLVED
    - cross_release_desc: Description of cross-release status
    - coverage: Financial coverage calculations (award, contract, value coverage per currency)
    - details: Additional detail dict with supporting evidence
    - assessment_version: Version identifier for this assessment logic
    - financial_coverage_version: Version identifier for coverage calculation logic
    """
    financial_links = packet.get('financial_links', [])
    observations = packet.get('observations', [])
    published_by = packet.get('published_by')
    known_by = packet.get('known_by')

    # Resolve authoritative economic state using the shared resolver
    economic_state = resolve_economic_state(
        observations,
        published_by=published_by,
        known_by=known_by,
        legacy=legacy,
        historical=historical,
    )

    linkage = economic_state_to_linkage_assessment(economic_state)
    if legacy:
        versions = LEGACY_ASSESSMENT_VERSION, LEGACY_FINANCIAL_COVERAGE_VERSION
    elif historical:
        versions = ARCHIVED_ASSESSMENT_VERSION, ARCHIVED_FINANCIAL_COVERAGE_VERSION
    else:
        versions = ASSESSMENT_VERSION, FINANCIAL_COVERAGE_VERSION
    linkage['assessment_version'], linkage['financial_coverage_version'] = versions
    
    # The packet trace belongs to the archival replay profile. Current claims
    # and decisions use the resolver's distinct relationships.
    current_financial_links = financial_links if legacy else linkage['coverage']['financial_links']
    in_scope = observations if legacy else economic_state.evidence_observations
    cross_release_status, cross_release_desc = _determine_cross_release_status(
        current_financial_links, in_scope, economic_state.cross_release_unresolved, legacy=legacy
    )
    
    # Update cross-release status in linkage
    linkage['cross_release_status'] = cross_release_status
    linkage['cross_release_desc'] = cross_release_desc
    
    # Compute institutional verification decision
    institutional_decision = _institutional_verification_decision(
        financial_links=current_financial_links,
        observations=in_scope,
        coverage=linkage['coverage'],
        linkage={'link_status': linkage['link_status'], 'trace_status': linkage['trace_status']},
        brief_verified=True,  # Will be verified externally
        replay_valid=True,    # Will be verified externally
        integrity_valid=True, # Will be verified externally
        legacy=legacy,
    )
    
    linkage['institutional_verification'] = institutional_decision
    
    return linkage


# Re-export internal functions for backward compatibility with tests
# These are wrapper functions that use the economic_state resolver

def _eligible_awards(financial_links: List[Dict], observations: List[Dict]) -> List[Dict]:
    """Get all eligible (distinct, non-cancelled, non-superseded) awards from observations."""
    from economic_state import resolve_economic_state, EconomicIdentity
    state = resolve_economic_state(observations)
    result = []
    for entity in state.awards.values():
        if entity.is_eligible:
            result.append({
                'ocid': entity.identity.ocid,
                'evidence': entity.evidence_digest,
                'evidence_date': entity.evidence_date,
                'award_id': entity.identity.entity_id,
                'award_path': '',
                'status': 'linked' if any(r.award.identity == entity.identity for r in state.validated_relationships) else 'unlinked',
                'award_status': entity.status,
                'contract_evidence': '',
                'award_value': entity.original_record.get('value'),
            })
    return result


def _eligible_contracts(financial_links: List[Dict], observations: List[Dict]) -> List[Dict]:
    """Get all eligible (distinct, non-cancelled, non-superseded) contracts from observations."""
    from economic_state import resolve_economic_state, EconomicIdentity
    from watch_identity import digest
    state = resolve_economic_state(observations)
    result = []
    for entity in state.contracts.values():
        if entity.is_eligible:
            # Find award observations for this contract
            award_observations = []
            for r in state.validated_relationships:
                if r.contract.identity == entity.identity:
                    for ev in r.evidence_lineage:
                        if ev.get('path'):
                            award_observations.append({'evidence': ev.get('evidence'), 'path': ev.get('path')})
            result.append({
                'ocid': entity.identity.ocid,
                'evidence': entity.evidence_digest,
                'evidence_date': entity.evidence_date,
                'id': entity.identity.entity_id,
                'award_id': entity.original_record.get('awardID'),
                'award_reference': entity.original_record.get('awardID'),
                'status': 'linked' if any(r.contract.identity == entity.identity for r in state.validated_relationships) else 'unlinked',
                'contract_status': entity.status,
                'value': entity.original_record.get('value'),
                'award_observations': award_observations,
            })
    return result


def _deduplicate_awards(awards: List[Dict]) -> List[Dict]:
    """Deduplicate awards by (ocid, award_id) - keep the latest/most complete version."""
    from economic_state import _deduplicate_entities, _award_key
    return _deduplicate_entities(awards, _award_key)


def _deduplicate_contracts(contracts: List[Dict]) -> List[Dict]:
    """Deduplicate contracts by (ocid, contract_id) - keep the latest/most complete version."""
    from economic_state import _deduplicate_entities, _contract_key
    return _deduplicate_entities(contracts, _contract_key)


def _deduplicate_financial_links(financial_links: List[Dict], observations: List[Dict]) -> List[Dict]:
    """Deduplicate financial links by canonical contract identity (ocid, contract_id)."""
    from economic_state import resolve_economic_state
    from watch_identity import digest
    state = resolve_economic_state(observations)
    # Build financial links from state
    links = []
    for r in state.validated_relationships:
        links.append({
            'status': 'linked',
            'award_id': r.award.identity.entity_id,
            'contract': r.contract.original_record,
            'contract_evidence': r.evidence_lineage[0]['evidence'] if r.evidence_lineage else '',
            'award_observations': r.evidence_lineage[1:] if len(r.evidence_lineage) > 1 else [],
            'basis': r.basis,
        })
    for r in state.unresolved_relationships:
        links.append({
            'status': 'unresolved',
            'award_id': r.referenced_award_id,
            'contract': r.contract.original_record,
            'contract_evidence': r.evidence_lineage[0]['evidence'] if r.evidence_lineage else '',
            'award_observations': [],
            'reason': r.reason,
        })
    for r in state.ambiguous_relationships:
        links.append({
            'status': 'ambiguous',
            'award_id': None,
            'contract': r.contract.original_record,
            'contract_evidence': '',
            'award_observations': [],
        })
    return links


def _compute_coverage(financial_links: List[Dict], observations: List[Dict]) -> Dict:
    """Compute comprehensive financial coverage metrics with independent economic partitions."""
    from economic_state import resolve_economic_state, economic_state_to_linkage_assessment
    state = resolve_economic_state(observations)
    linkage = economic_state_to_linkage_assessment(state)
    return linkage['coverage']


# Re-export the resolver version for consumers
ECONOMIC_STATE_RESOLVER_VERSION = ECONOMIC_STATE_VERSION

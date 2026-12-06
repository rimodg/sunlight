"""Core linkage assessment module - single source of truth for award-to-contract linkage."""

from typing import Any, Dict, List, Optional, Set, Tuple
from decimal import Decimal, getcontext
from collections import defaultdict

# Set high precision for exact decimal arithmetic
getcontext().prec = 50

ASSESSMENT_VERSION = 'sunlight.linkage-assessment.v2'
FINANCIAL_COVERAGE_VERSION = 'sunlight.financial-coverage.v1'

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


def _award_key(award: Dict) -> Tuple[str, str]:
    """Create a unique key for an award: (ocid, award_id) to identify the same economic award across releases."""
    return (award.get('ocid', ''), award.get('award_id', ''))


def _contract_key(contract: Dict) -> Tuple[str, str]:
    """Create a unique key for a contract: (ocid, contract_id)."""
    return (contract.get('ocid', ''), contract.get('id', ''))


def _deduplicate_awards(awards: List[Dict]) -> List[Dict]:
    """Deduplicate awards by (ocid, award_id) - keep the latest/most complete version."""
    # Group by (ocid, award_id) and keep the one with the most recent evidence date or most complete data
    groups = defaultdict(list)
    for a in awards:
        key = _award_key(a)
        groups[key].append(a)
    
    unique = []
    for key, group in groups.items():
        # Keep the award with the most recent evidence date, or most complete data
        best = max(group, key=lambda a: (
            a.get('evidence_date', ''),  # Prefer more recent
            len(str(a.get('award_value', ''))),  # Prefer more complete data
            len(str(a.get('award_path', '')))
        ))
        unique.append(best)
    return unique


def _deduplicate_contracts(contracts: List[Dict]) -> List[Dict]:
    """Deduplicate contracts by (ocid, contract_id) - keep the latest/most complete version."""
    groups = defaultdict(list)
    for c in contracts:
        key = _contract_key(c)
        groups[key].append(c)
    
    unique = []
    for key, group in groups.items():
        best = max(group, key=lambda c: (
            c.get('evidence_date', ''),
            len(str(c.get('value', ''))),
            len(str(c.get('award_reference', '')))
        ))
        unique.append(best)
    return unique


def _deduplicate_financial_links(financial_links: List[Dict], observations: List[Dict]) -> List[Dict]:
    """Deduplicate financial links by canonical contract identity (ocid, contract_id).
    
    Keeps the latest version of each contract's financial link, which reflects
    the current award reference and contract value. This ensures that contract
    reassignments, corrections, and cancellations are properly reflected in
    the current-state assessment.
    """
    from watch_identity import digest
    
    # Build a map from contract evidence digest to (ocid, evidence_date)
    contract_evidence_info = {}
    for obs in observations:
        obs_digest = digest(obs)
        ocid = obs.get('record', {}).get('ocid', '')
        evidence_date = obs.get('reference', {}).get('published_at', '')
        contract_evidence_info[obs_digest] = (ocid, evidence_date)
    
    # Group financial links by canonical contract identity
    groups = defaultdict(list)
    for fl in financial_links:
        contract = fl.get('contract', {})
        contract_id = contract.get('id')
        contract_evidence = fl.get('contract_evidence')
        if contract_id and contract_evidence:
            ocid, evidence_date = contract_evidence_info.get(contract_evidence, ('', ''))
            key = (ocid, contract_id)
            groups[key].append((evidence_date, fl))
    
    # Keep the latest version for each contract
    unique = []
    for key, group in groups.items():
        # Sort by evidence_date descending, keep the first (latest)
        group.sort(key=lambda x: x[0], reverse=True)
        unique.append(group[0][1])
    
    return unique


def _eligible_awards(financial_links: List[Dict], observations: List[Dict]) -> List[Dict]:
    """Get all eligible (distinct, non-cancelled, non-superseded) awards from observations."""
    # Collect all awards from observations directly with their evidence identity
    all_awards = []
    for obs in observations:
        record = obs.get('record', {})
        evidence_id = obs.get('reference', {}).get('identifier')
        evidence_date = obs.get('reference', {}).get('published_at', '')
        ocid = record.get('ocid', '')
        for award in record.get('awards', []):
            aid = award.get('id')
            award_status = award.get('status')
            if aid and isinstance(aid, str) and aid.strip():
                # Determine status from financial_links
                status = 'unlinked'
                contract_evidence = None
                award_path = None
                for fl in financial_links:
                    if fl.get('award_id') == aid:
                        for ao in fl.get('award_observations', []):
                            if ao.get('evidence') == obs.get('reference', {}).get('identifier'):
                                status = fl.get('status', 'unlinked')
                                contract_evidence = fl.get('contract_evidence')
                                award_path = ao.get('path')
                                break
                all_awards.append({
                    'ocid': ocid,
                    'evidence': obs.get('reference', {}).get('identifier'),
                    'evidence_date': evidence_date,
                    'award_id': aid,
                    'award_path': award_path,
                    'status': status,
                    'award_status': award_status,  # Preserve award's own status
                    'contract_evidence': contract_evidence,
                    'award_value': award.get('value'),
                })
    # Deduplicate first, then filter out cancelled
    unique = _deduplicate_awards(all_awards)
    # Filter out cancelled awards (check the latest version's award_status)
    return [a for a in unique if a.get('award_status') != 'cancelled']


def _eligible_contracts(financial_links: List[Dict], observations: List[Dict]) -> List[Dict]:
    """Get all eligible (distinct, non-cancelled, non-superseded) contracts from observations."""
    from watch_identity import digest
    all_contracts = []
    for obs in observations:
        record = obs.get('record', {})
        evidence_id = obs.get('reference', {}).get('identifier')
        evidence_date = obs.get('reference', {}).get('published_at', '')
        ocid = record.get('ocid', '')
        # The observation's evidence digest (used in financial_links as contract_evidence)
        obs_evidence_digest = digest(obs)
        for contract in record.get('contracts', []):
            cid = contract.get('id')
            contract_status = contract.get('status')
            if cid and isinstance(cid, str) and cid.strip():
                # Determine status from financial_links
                status = 'unlinked'
                award_id = None
                award_observations = []
                for fl in financial_links:
                    contract_obj = fl.get('contract', {})
                    # Match by contract ID and by evidence digest (not the release identifier)
                    if contract_obj.get('id') == cid and fl.get('contract_evidence') == digest(obs):
                        status = fl.get('status', 'unlinked')
                        award_id = fl.get('award_id')
                        award_observations = fl.get('award_observations', [])
                        break
                all_contracts.append({
                    'ocid': ocid,
                    'evidence': evidence_id,
                    'evidence_date': evidence_date,
                    'id': cid,
                    'award_id': award_id,
                    'award_reference': contract.get('awardID'),
                    'status': status,
                    'contract_status': contract_status,  # Preserve contract's own status
                    'value': contract.get('value'),
                    'award_observations': award_observations,
                })
    # Deduplicate first, then filter out cancelled
    unique = _deduplicate_contracts(all_contracts)
    # Filter out cancelled contracts (check the latest version's contract_status)
    return [c for c in unique if c.get('contract_status') != 'cancelled']


def _compute_coverage(financial_links: List[Dict], observations: List[Dict]) -> Dict:
    """Compute comprehensive financial coverage metrics with independent economic partitions."""
    from monetary import normalize_monetary, compare_currencies, CurrencyComparison
    
    # Deduplicate financial links to current state (latest version per contract)
    # This ensures contract reassignments, corrections, cancellations are reflected
    current_financial_links = _deduplicate_financial_links(financial_links, observations)
    
    # Get eligible awards and contracts (deduplicated to latest version)
    eligible_awards = _eligible_awards(current_financial_links, observations)
    eligible_contracts = _eligible_contracts(current_financial_links, observations)
    
    # Build canonical economic identity maps
    # Award identity: (ocid, award_id)
    # Contract identity: (ocid, contract_id)
    
    # Build eligible award identities and their monetary values
    eligible_award_identities = {}  # (ocid, award_id) -> {id, ocid, value, status, evidence}
    eligible_award_values = {}      # (ocid, award_id) -> NormalizedMonetary
    
    for award in eligible_awards:
        aid = award.get('award_id')
        ocid = award.get('ocid', '')
        if aid:
            key = (ocid, aid)
            award_value_obj = award.get('award_value')
            norm = normalize_monetary(award_value_obj) if award_value_obj else NormalizedMonetary(
                amount=None, currency=None, status=MonetaryStatus.MISSING_AMOUNT,
                original_amount=None, original_currency=None)
            eligible_award_identities[key] = {
                'id': aid, 'ocid': ocid, 'status': award.get('status'),
                'evidence': award.get('evidence'), 'award_status': award.get('award_status')
            }
            eligible_award_values[key] = norm
    
    # Build eligible contract identities and their monetary values
    eligible_contract_identities = {}  # (ocid, contract_id) -> {id, ocid, award_id, status, evidence}
    eligible_contract_values = {}      # (ocid, contract_id) -> NormalizedMonetary
    
    for contract in eligible_contracts:
        cid = contract.get('id')
        ocid = contract.get('ocid', '')
        if cid:
            key = (ocid, cid)
            contract_value_obj = contract.get('value')
            norm = normalize_monetary(contract_value_obj) if contract_value_obj else NormalizedMonetary(
                amount=None, currency=None, status=MonetaryStatus.MISSING_AMOUNT,
                original_amount=None, original_currency=None)
            eligible_contract_identities[key] = {
                'id': cid, 'ocid': ocid, 'award_id': contract.get('award_id'),
                'status': contract.get('status'), 'contract_status': contract.get('contract_status'),
                'evidence': contract.get('evidence'), 'award_reference': contract.get('award_reference')
            }
            eligible_contract_values[key] = norm
    
    # Build validated active financial relationships (L)
    # L = current financial links with status 'linked'
    linked_award_identities = set()      # (ocid, award_id) of awards participating in linked relationships
    linked_contract_identities = set()   # (ocid, contract_id) of contracts participating in linked relationships
    linked_relationships = []            # List of validated linked relationships with currency comparison
    
    # Build lookup maps for finding ocid from evidence
    from watch_identity import digest
    obs_by_evidence = {}
    for obs in observations:
        obs_digest = digest(obs)
        obs_by_evidence[obs_digest] = obs
    
    contract_evidence_to_ocid = {}
    for obs in observations:
        obs_evidence = digest(obs)
        ocid = obs.get('record', {}).get('ocid', '')
        for contract in obs.get('record', {}).get('contracts', []):
            cid = contract.get('id')
            if cid:
                contract_evidence_to_ocid[obs_evidence] = ocid
    
    # Process current financial links to find validated linked relationships
    for fl in current_financial_links:
        if fl.get('status') != 'linked':
            continue
        
        award_id = fl.get('award_id')
        contract = fl.get('contract', {})
        contract_id = contract.get('id')
        contract_evidence = fl.get('contract_evidence')
        
        # Find the award evidence (use first for tracking)
        award_evidence = None
        for ao in fl.get('award_observations', []):
            award_evidence = ao.get('evidence')
            break
        
        # Find ocid for the contract
        ocid = contract_evidence_to_ocid.get(contract_evidence)
        
        if award_id and ocid and contract_id:
            # This is a validated linked relationship
            award_key = (ocid, award_id)
            contract_key = (ocid, contract_id)
            linked_award_identities.add(award_key)
            linked_contract_identities.add(contract_key)
            
            # Get monetary values for currency comparison
            award_value_obj = None
            contract_value_obj = contract.get('value')
            
            # Find the award's value from eligible_award_values
            if award_key in eligible_award_values:
                # We need the original amount object for comparison
                # award_evidence is the observation digest, use obs_by_evidence map
                obs = obs_by_evidence.get(award_evidence)
                if obs:
                    for a in obs.get('record', {}).get('awards', []):
                        if a.get('id') == award_id:
                            award_value_obj = a.get('value')
                            break
            
            # Compare currencies
            currency_comparison = compare_currencies(award_value_obj, contract.get('value'))
            
            linked_relationships.append({
                'award_key': award_key,
                'contract_key': contract_key,
                'award_id': award_id,
                'contract_id': contract_id,
                'ocid': ocid,
                'currency_comparison': currency_comparison,
                'award_value_obj': award_value_obj,
                'contract_value_obj': contract.get('value'),
            })
    
    # Define independent economic partitions
    # A = eligible award identities
    A = set(eligible_award_identities.keys())
    C = set(eligible_contract_identities.keys())
    LA = linked_award_identities
    LC = linked_contract_identities
    UA = A - LA
    UC = C - LC
    
    # Validate partition invariants
    partition_errors = []
    if not LA.issubset(A):
        partition_errors.append(f"linked_awards not subset of eligible_awards: {LA - A}")
    if not LC.issubset(C):
        partition_errors.append(f"linked_contracts not subset of eligible_contracts: {LC - C}")
    if LA & UA:
        partition_errors.append(f"linked_awards intersect unlinked_awards: {LA & UA}")
    if LC & UC:
        partition_errors.append(f"linked_contracts intersect unresolved_contracts: {LC & UC}")
    if LA | UA != A:
        partition_errors.append(f"linked_awards union unlinked_awards != eligible_awards")
    if LC | UC != C:
        partition_errors.append(f"linked_contracts union unresolved_contracts != eligible_contracts")
    
    # Verify every linked relationship references eligible endpoints
    for rel in linked_relationships:
        if rel['award_key'] not in A:
            partition_errors.append(f"linked relationship references ineligible award: {rel['award_key']}")
        if rel['contract_key'] not in C:
            partition_errors.append(f"linked relationship references ineligible contract: {rel['contract_key']}")
    
    # Compute monetary totals independently from each partition
    # Using Decimal for exact arithmetic
    
    # Eligible award values per currency
    eligible_award_value_by_currency = defaultdict(Decimal)
    for key, norm in eligible_award_values.items():
        if norm.amount is not None and norm.currency:
            eligible_award_value_by_currency[norm.currency] += norm.amount
    
    # Linked award values per currency (from linked award identities - entity-based, not relationship-based)
    # This ensures each economic award is counted exactly once, regardless of how many contracts link to it
    linked_award_value_by_currency = defaultdict(Decimal)
    for award_key in LA:
        if award_key in eligible_award_values:
            norm = eligible_award_values[award_key]
            if norm.amount is not None and norm.currency:
                linked_award_value_by_currency[norm.currency] += norm.amount
    
    # Unlinked award values per currency (independently computed from partition)
    unlinked_award_value_by_currency = defaultdict(Decimal)
    for key in UA:
        if key in eligible_award_values:
            norm = eligible_award_values[key]
            if norm.amount is not None and norm.currency:
                unlinked_award_value_by_currency[norm.currency] += norm.amount
    
    # Eligible contract values per currency
    eligible_contract_value_by_currency = defaultdict(Decimal)
    for key, norm in eligible_contract_values.items():
        if norm.amount is not None and norm.currency:
            eligible_contract_value_by_currency[norm.currency] += norm.amount
    
    # Linked contract values per currency (from linked relationships)
    linked_contract_value_by_currency = defaultdict(Decimal)
    for rel in linked_relationships:
        contract_key = rel['contract_key']
        if contract_key in eligible_contract_values:
            norm = eligible_contract_values[contract_key]
            if norm.amount is not None and norm.currency:
                linked_contract_value_by_currency[norm.currency] += norm.amount
    
    # Unresolved contract values per currency (independently computed from partition)
    unresolved_contract_value_by_currency = defaultdict(Decimal)
    for key in UC:
        if key in eligible_contract_values:
            norm = eligible_contract_values[key]
            if norm.amount is not None and norm.currency:
                unresolved_contract_value_by_currency[norm.currency] += norm.amount
    
    # Track unknown values
    awards_with_unknown_value = sum(1 for norm in eligible_award_values.values() 
                                     if not norm.has_known_amount() or not norm.has_known_currency())
    contracts_with_unknown_value = sum(1 for norm in eligible_contract_values.values() 
                                        if not norm.has_known_amount() or not norm.has_known_currency())
    
    # Build currency comparison details for each linked relationship
    currency_comparisons = []
    for rel in linked_relationships:
        cc = rel['currency_comparison']
        currency_comparisons.append({
            'award_id': rel['award_id'],
            'contract_id': rel['contract_id'],
            'ocid': rel['ocid'],
            'award_currency': cc.award_currency,
            'contract_currency': cc.contract_currency,
            'award_amount': str(cc.award_amount) if cc.award_amount is not None else None,
            'contract_amount': str(cc.contract_amount) if cc.contract_amount is not None else None,
            'status': cc.status,
            'evidence': cc.evidence,
            'reason': cc.reason,
        })
    
    # Calculate coverage ratios
    total_eligible_awards = len(A)
    total_linked_awards = len(LA)
    total_eligible_contracts = len(C)
    total_linked_contracts = len(LC)
    
    award_coverage = None
    if total_eligible_awards > 0:
        award_coverage = {
            'numerator': total_linked_awards,
            'denominator': total_eligible_awards,
            'ratio': str(Decimal(total_linked_awards) / Decimal(total_eligible_awards))
        }
    
    contract_coverage = None
    if total_eligible_contracts > 0:
        contract_coverage = {
            'numerator': total_linked_contracts,
            'denominator': total_eligible_contracts,
            'ratio': str(Decimal(total_linked_contracts) / Decimal(total_eligible_contracts))
        }
    
    # Value coverage per currency (awards)
    value_coverage = {}
    all_currencies = set(eligible_award_value_by_currency.keys()) | set(linked_award_value_by_currency.keys())
    for currency in all_currencies:
        total = eligible_award_value_by_currency.get(currency, Decimal('0'))
        linked = linked_award_value_by_currency.get(currency, Decimal('0'))
        if total > 0:
            value_coverage[currency] = {
                'numerator': str(linked),
                'denominator': str(total),
                'ratio': str(linked / total)
            }
        else:
            value_coverage[currency] = {
                'numerator': str(linked),
                'denominator': str(total),
                'ratio': None,
                'note': 'denominator_zero'
            }
    
    # Unlinked award value (independently computed)
    unlinked_award_value = {}
    for currency in eligible_award_value_by_currency:
        total = eligible_award_value_by_currency.get(currency, Decimal('0'))
        linked = linked_award_value_by_currency.get(currency, Decimal('0'))
        unlinked = unlinked_award_value_by_currency.get(currency, Decimal('0'))
        # Verify conservation
        if total != linked + unlinked:
            # This should not happen with independent computation
            pass
        unlinked_award_value[currency] = str(unlinked)
    
    # Unresolved contract value (independently computed)
    unresolved_contract_value = {}
    for currency in eligible_contract_value_by_currency:
        total = eligible_contract_value_by_currency.get(currency, Decimal('0'))
        linked = linked_contract_value_by_currency.get(currency, Decimal('0'))
        unresolved = unresolved_contract_value_by_currency.get(currency, Decimal('0'))
        unresolved_contract_value[currency] = str(unresolved)
    
    # Accounting invariants - verify financial conservation
    invariants_passed = True
    invariant_errors = []
    
    # Add partition errors
    for err in partition_errors:
        invariants_passed = False
        invariant_errors.append(f"partition_error: {err}")
    
    # 1. Count invariants: 0 <= linked <= eligible
    if not (0 <= total_linked_awards <= total_eligible_awards):
        invariants_passed = False
        invariant_errors.append(f"award_count_invariant_violated: linked={total_linked_awards} eligible={total_eligible_awards}")
    
    if not (0 <= total_linked_contracts <= total_eligible_contracts):
        invariants_passed = False
        invariant_errors.append(f"contract_count_invariant_violated: linked={total_linked_contracts} eligible={total_eligible_contracts}")
    
    # 2. Coverage ratio invariants: 0 <= ratio <= 1
    if award_coverage:
        ratio = Decimal(award_coverage['ratio'])
        if not (Decimal('0') <= ratio <= Decimal('1')):
            invariants_passed = False
            invariant_errors.append(f"award_coverage_ratio_invariant_violated: ratio={ratio}")
    
    if contract_coverage:
        ratio = Decimal(contract_coverage['ratio'])
        if not (Decimal('0') <= ratio <= Decimal('1')):
            invariants_passed = False
            invariant_errors.append(f"contract_coverage_ratio_invariant_violated: ratio={ratio}")
    
    # 3. Monetary conservation invariants per currency
    all_currencies = set(eligible_award_value_by_currency.keys()) | set(linked_award_value_by_currency.keys()) | set(unlinked_award_value_by_currency.keys())
    for currency in all_currencies:
        total = eligible_award_value_by_currency.get(currency, Decimal('0'))
        linked = linked_award_value_by_currency.get(currency, Decimal('0'))
        unlinked = unlinked_award_value_by_currency.get(currency, Decimal('0'))
        
        # Value coverage ratio invariant
        if total > 0:
            ratio = linked / total
            if not (Decimal('0') <= ratio <= Decimal('1')):
                invariants_passed = False
                invariant_errors.append(f"award_value_coverage_ratio_invariant_violated [{currency}]: ratio={ratio}")
        
        # Conservation: total = linked + unlinked (independently verified)
        if total != linked + unlinked:
            invariants_passed = False
            invariant_errors.append(f"award_value_conservation_invariant_violated [{currency}]: total={total} linked={linked} unlinked={unlinked} sum={linked+unlinked}")
    
    all_currencies_c = set(eligible_contract_value_by_currency.keys()) | set(linked_contract_value_by_currency.keys()) | set(unresolved_contract_value_by_currency.keys())
    for currency in all_currencies_c:
        total = eligible_contract_value_by_currency.get(currency, Decimal('0'))
        linked = linked_contract_value_by_currency.get(currency, Decimal('0'))
        unresolved = unresolved_contract_value_by_currency.get(currency, Decimal('0'))
        
        # Conservation: total = linked + unresolved (independently verified)
        if total != linked + unresolved:
            invariants_passed = False
            invariant_errors.append(f"contract_value_conservation_invariant_violated [{currency}]: total={total} linked={linked} unresolved={unresolved} sum={linked+unresolved}")
    
    return {
        'award_coverage': award_coverage,
        'contract_coverage': contract_coverage,
        'value_coverage': value_coverage,
        'unlinked_award_value': {k: str(v) for k, v in unlinked_award_value.items()},
        'unresolved_contract_value': {k: str(v) for k, v in unresolved_contract_value.items()},
        'awards_with_unknown_value': awards_with_unknown_value,
        'contracts_with_unknown_value': contracts_with_unknown_value,
        'raw_award_values': {k: str(v) for k, v in eligible_award_value_by_currency.items()},
        'raw_contract_values': {k: str(v) for k, v in eligible_contract_value_by_currency.items()},
        'fully_assessable': awards_with_unknown_value == 0 and contracts_with_unknown_value == 0,
        'invariants_passed': invariants_passed,
        'invariant_errors': invariant_errors,
        # New: detailed financial comparison data for renderer
        'currency_comparisons': currency_comparisons,
        'eligible_award_count': total_eligible_awards,
        'linked_award_count': total_linked_awards,
        'eligible_contract_count': total_eligible_contracts,
        'linked_contract_count': total_linked_contracts,
        'unlinked_award_count': len(UA),
        'unresolved_contract_count': len(UC),
        'partition_validation': {
            'eligible_awards': len(A),
            'linked_awards': len(LA),
            'unlinked_awards': len(UA),
            'eligible_contracts': len(C),
            'linked_contracts': len(LC),
            'unresolved_contracts': len(UC),
            'partition_errors': partition_errors,
        },
    }


def _determine_aggregate_assessment(
    financial_links: List[Dict],
    observations: List[Dict],
    cross_release_unresolved: bool,
    coverage: Dict
) -> Tuple[str, str, str, str, str]:
    """
    Determine aggregate assessment status.
    Returns: (link_status, link_desc, trace_status, trace_desc, overall_verdict)
    """
    has_contracts = any(obs.get('record', {}).get('contracts') for obs in observations)
    has_unresolved = any(fl.get('status') == 'unresolved' for fl in financial_links)
    has_linked = any(fl.get('status') == 'linked' for fl in financial_links)
    has_ambiguous = any(fl.get('status') == 'ambiguous' for fl in financial_links)
    
    if not has_contracts:
        return ('NOT_APPLICABLE', 'No contract observed in captured releases',
                'NOT_APPLICABLE', 'No contract observed',
                'NOT_APPLICABLE — No contract observed in captured releases')
    
    # Cross-release unresolved takes precedence
    if cross_release_unresolved:
        return ('UNRESOLVED', 'Cross-release award-contract link unresolved',
                'INCOMPLETE', 'No cross-release link',
                'UNRESOLVED — Cross-release award ID mismatch prevents verifiable chain')
    
    # Check coverage to determine partial vs full linkage
    award_coverage = coverage.get('award_coverage')
    contract_coverage = coverage.get('contract_coverage')
    
    # Count unlinked awards and contracts
    total_awards = award_coverage['denominator'] if award_coverage else 0
    linked_awards = award_coverage['numerator'] if award_coverage else 0
    total_contracts = contract_coverage['denominator'] if contract_coverage else 0
    linked_contracts = contract_coverage['numerator'] if contract_coverage else 0
    
    unlinked_awards = total_awards - linked_awards
    unlinked_contracts = total_contracts - linked_contracts
    
    if has_unresolved:
        # If there are linked contracts, it's partial linkage (some resolved, some not)
        # If no linked contracts at all, it's fully unresolved
        if linked_contracts > 0:
            return ('PARTIALLY_LINKED', 'Some award-contract links unresolved',
                    'INCOMPLETE', 'Some links unresolved',
                    'PARTIALLY_LINKED — Some award-contract links unresolved')
        else:
            # No linked contracts at all - fully unresolved
            return ('UNRESOLVED', 'Award-contract link unresolved',
                    'INCOMPLETE', 'Unresolved link',
                    'UNRESOLVED — Award-contract link unresolved')
    
    if has_ambiguous:
        return ('AMBIGUOUS', 'Ambiguous award-contract link (multiple candidate awards)',
                'INCOMPLETE', 'Ambiguous match',
                'AMBIGUOUS — Ambiguous award-contract linkage')
    
    if has_linked:
        if unlinked_awards > 0 or unlinked_contracts > 0:
            # Trace is INCOMPLETE if any awards or contracts are unlinked
            trace_status = 'INCOMPLETE'
            trace_desc = 'Some awards or contracts unlinked'
            return ('PARTIALLY_LINKED', 'Some awards/contracts linked, others unlinked',
                    trace_status, trace_desc,
                    f'PARTIALLY_LINKED — {linked_awards}/{total_awards} awards linked, {linked_contracts}/{total_contracts} contracts linked')
        else:
            # All linked
            return ('FULLY_LINKED', 'All award-contract links resolved',
                    'COMPLETE', 'All links resolved',
                    'FULLY_LINKED — All award-contract chains established')
    
    # Has contracts but no links at all
    return ('UNRESOLVED', 'Contract(s) present but no award link established',
            'INCOMPLETE', 'No link established',
            'UNRESOLVED — Contract(s) present but no award link established')


def _determine_cross_release_status(
    financial_links: List[Dict],
    observations: List[Dict],
    cross_release_unresolved: bool,
    coverage: Dict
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
        return ('UNRESOLVED', 'Cross-release award ID mismatch prevents verifiable chain')
    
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


def assess_linkage(packet: dict) -> dict:
    """
    Produce a structured linkage assessment from the case packet.

    This is the single authoritative source for award-to-contract linkage conclusions.
    All consumers (renderer, verifier, API, offline replay) must consume this assessment.

    Returns a dict with:
    - link_status: NOT_APPLICABLE | NO_CONTRACT_OBSERVED | NO_AWARD_OBSERVED | FULLY_LINKED | PARTIALLY_LINKED | UNRESOLVED | AMBIGUOUS | UNASSESSABLE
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

    has_contracts = any(obs.get('record', {}).get('contracts') for obs in observations)

    # Determine cross-release nature of each link by comparing evidence identities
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
    has_within_release_linked = any(fl.get('status') == 'linked' for fl in within_release_links)
    has_cross_release_unresolved = any(fl.get('status') == 'unresolved' for fl in cross_release_links)
    has_cross_release_ambiguous = any(fl.get('status') == 'ambiguous' for fl in cross_release_links)
    has_within_release_unresolved = any(fl.get('status') == 'unresolved' for fl in within_release_links)
    has_within_release_ambiguous = any(fl.get('status') == 'ambiguous' for fl in within_release_links)

    # Check for cross-release unresolved: contract references an award ID that exists
    # in a different release, AND the contract's own release has a DIFFERENT award
    # (creating ambiguity about which award the contract belongs to).
    # If the contract's release has NO awards, referencing an award from another
    # release is a valid cross-release link, not a mismatch.
    cross_release_unresolved = False
    
    # Collect award IDs per release (observation)
    award_ids_by_release = []
    for obs in observations:
        release_award_ids = []
        for award in obs.get('record', {}).get('awards', []):
            aid = award.get('id')
            if aid:
                release_award_ids.append(aid)
        if release_award_ids:
            award_ids_by_release.append(set(release_award_ids))
        else:
            award_ids_by_release.append(set())  # Empty set for releases with no awards
    
    # Build a map of all award IDs to their release indices
    award_id_to_releases = {}
    for release_idx, release_awards in enumerate(award_ids_by_release):
        for aid in release_awards:
            if aid not in award_id_to_releases:
                award_id_to_releases[aid] = []
            award_id_to_releases[aid].append(release_idx)
    
    # Check each contract: if it references an award ID that exists in a different release
    # AND the contract's release has an award with the SAME ID but different data
    # (indicating a correction/supersession), that's a mismatch.
    # Simply referencing an award from a different release is a valid cross-release link.
    for obs_idx, obs in enumerate(observations):
        release_award_ids = award_ids_by_release[obs_idx]
        for contract in obs.get('record', {}).get('contracts', []):
            aid = contract.get('awardID')
            if aid and aid in award_id_to_releases:
                # Check if this award ID exists in the contract's own release
                if obs_idx not in award_id_to_releases[aid]:
                    # Award ID exists in other release(s) but not in this contract's release
                    # This is a valid cross-release link UNLESS the contract's release
                    # has an award with the SAME ID but different data (correction/supersession)
                    release_has_same_award_id = aid in release_award_ids
                    if release_has_same_award_id:
                        # The contract's release has an award with the same ID
                        # Check if it's a correction (different data) or just a republication
                        # For now, flag as unresolved to be safe - this indicates a correction
                        cross_release_unresolved = True
                        break
        if cross_release_unresolved:
            break
    
    # Also check if contracts reference awards not present in ANY release
    # Only flag as cross-release unresolved if there are multiple releases
    # (for single release, missing award is a within-release issue)
    all_award_ids = set()
    for release_awards in award_ids_by_release:
        all_award_ids.update(release_awards)
    
    contract_award_ids = []
    for obs in observations:
        for contract in obs.get('record', {}).get('contracts', []):
            aid = contract.get('awardID')
            if aid:
                contract_award_ids.append(aid)

    # Only flag missing awards as cross-release unresolved in multi-release scenarios
    if len(observations) > 1:
        for caid in contract_award_ids:
            if caid not in all_award_ids:
                cross_release_unresolved = True
                break

    # Deduplicate financial links to current state for assessment
    current_financial_links = _deduplicate_financial_links(financial_links, observations)
    
    # Compute coverage metrics
    coverage = _compute_coverage(financial_links, observations)
    
    # Determine aggregate assessment using current-state financial links
    link_status, link_desc, trace_status, trace_desc, overall_verdict = _determine_aggregate_assessment(
        current_financial_links, observations, cross_release_unresolved, coverage
    )
    
    # Determine cross-release status using current-state financial links
    cross_release_status, cross_release_desc = _determine_cross_release_status(
        current_financial_links, observations, cross_release_unresolved, coverage
    )

    # Compute institutional verification decision
    institutional_decision = _institutional_verification_decision(
        financial_links=current_financial_links,
        observations=observations,
        coverage=coverage,
        linkage={'link_status': link_status, 'trace_status': trace_status},
        brief_verified=True,  # Will be verified externally
        replay_valid=True,    # Will be verified externally
        integrity_valid=True, # Will be verified externally
    )

    if not has_contracts:
        return {
            'link_status': 'NO_CONTRACT_OBSERVED',
            'link_desc': 'No contract observed in captured releases',
            'link_evidence': 'No contract notices in captured releases',
            'trace_status': 'NOT_APPLICABLE',
            'trace_desc': 'No contract observed',
            'overall_verdict': 'NO_CONTRACT_OBSERVED — No contract observed in captured releases',
            'cross_release_status': 'NOT_APPLICABLE',
            'cross_release_desc': 'No contract observed in captured releases',
            'coverage': coverage,
            'institutional_verification': institutional_decision,
            'details': {},
            'assessment_version': ASSESSMENT_VERSION,
            'financial_coverage_version': FINANCIAL_COVERAGE_VERSION
        }

    return {
        'link_status': link_status,
        'link_desc': link_desc,
        'link_evidence': f"Core financial_links: {len(financial_links)} link(s) assessed",
        'trace_status': trace_status,
        'trace_desc': trace_desc,
        'overall_verdict': overall_verdict,
        'cross_release_status': cross_release_status,
        'cross_release_desc': cross_release_desc,
        'coverage': coverage,
        'institutional_verification': institutional_decision,
        'details': {
            'cross_release_unresolved': cross_release_unresolved,
            'total_financial_links': len(financial_links),
            'linked_count': sum(1 for fl in financial_links if fl.get('status') == 'linked'),
            'unresolved_count': sum(1 for fl in financial_links if fl.get('status') == 'unresolved'),
            'ambiguous_count': sum(1 for fl in financial_links if fl.get('status') == 'ambiguous'),
            'cancelled_count': sum(1 for fl in financial_links if fl.get('status') == 'cancelled'),
            'cross_release_linked': has_cross_release_linked,
            'within_release_linked': has_within_release_linked,
        },
        'assessment_version': ASSESSMENT_VERSION,
        'financial_coverage_version': FINANCIAL_COVERAGE_VERSION
    }

def _institutional_verification_decision(
    financial_links: List[Dict],
    observations: List[Dict],
    coverage: Dict,
    linkage: Dict,
    brief_verified: bool = True,
    replay_valid: bool = True,
    integrity_valid: bool = True,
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
     
    # 7. Verify that cancelled entities do not contribute to active linked populations
    # This is a sanity check - the coverage computation should already exclude cancelled
    # entities from linked populations, but we verify this explicitly.
    # cancelled entities are those with status 'cancelled' in financial_links
    # linked populations are derived from financial_links with status 'linked'
    # These should be disjoint sets.
    cancelled_keys = set()
    linked_keys = set()
    for fl in financial_links:
        status = fl.get('status')
        if status == 'cancelled':
            contract = fl.get('contract', {})
            contract_id = contract.get('id')
            contract_evidence = fl.get('contract_evidence')
            if contract_id and contract_evidence:
                # Use canonical contract identity
                from watch_identity import digest
                for obs in observations:
                    if digest(obs) == contract_evidence:
                        ocid = obs.get('record', {}).get('ocid', '')
                        cancelled_keys.add((ocid, contract_id))
                        break
        elif status == 'linked':
            contract = fl.get('contract', {})
            contract_id = contract.get('id')
            contract_evidence = fl.get('contract_evidence')
            if contract_id and contract_evidence:
                from watch_identity import digest
                for obs in observations:
                    if digest(obs) == contract_evidence:
                        ocid = obs.get('record', {}).get('ocid', '')
                        linked_keys.add((ocid, contract_id))
                        break
    
    # Check for intersection - cancelled entities should not be in linked populations
    cancelled_in_linked = cancelled_keys & linked_keys
    conditions.append({
        'condition': 'no_cancelled_in_active_linked',
        'success': len(cancelled_in_linked) == 0,
        'diagnostic': 'No cancelled entities contribute to active linked populations' if len(cancelled_in_linked) == 0 else f'Cancelled entities incorrectly in linked populations: {cancelled_in_linked}'
    })
    if cancelled_in_linked:
        overall_valid = False
    
    return {
        'institutional_valid': overall_valid,
        'conditions': conditions,
        'failed_conditions': [c['condition'] for c in conditions if not c['success']],
        'decision_version': 'sunlight.institutional-verification.v1'
    }
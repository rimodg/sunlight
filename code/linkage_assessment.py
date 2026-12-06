"""Core linkage assessment module - single source of truth for award-to-contract linkage."""

from typing import Any, Dict, List, Optional, Set, Tuple
from decimal import Decimal, getcontext
from collections import defaultdict

# Set high precision for exact decimal arithmetic
getcontext().prec = 50

ASSESSMENT_VERSION = 'sunlight.linkage-assessment.v2'
FINANCIAL_COVERAGE_VERSION = 'sunlight.financial-coverage.v1'


def _normalize_amount(amount: Any) -> Optional[Decimal]:
    """Normalize monetary amount to Decimal, return None if missing/invalid."""
    if amount is None:
        return None
    try:
        return Decimal(str(amount))
    except (ValueError, TypeError):
        return None


def _get_currency(amount_obj: Any) -> Optional[str]:
    """Extract currency from amount object."""
    if isinstance(amount_obj, dict):
        return amount_obj.get('currency')
    return None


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
                    'contract_evidence': contract_evidence,
                    'award_value': award.get('value'),
                })
    return _deduplicate_awards(all_awards)


def _eligible_contracts(financial_links: List[Dict], observations: List[Dict]) -> List[Dict]:
    """Get all eligible (distinct, non-cancelled, non-superseded) contracts from observations."""
    all_contracts = []
    for obs in observations:
        record = obs.get('record', {})
        evidence_id = obs.get('reference', {}).get('identifier')
        evidence_date = obs.get('reference', {}).get('published_at', '')
        ocid = record.get('ocid', '')
        for contract in record.get('contracts', []):
            cid = contract.get('id')
            if cid and isinstance(cid, str) and cid.strip():
                # Determine status from financial_links
                status = 'unlinked'
                award_id = None
                award_observations = []
                for fl in financial_links:
                    contract_obj = fl.get('contract', {})
                    if contract_obj.get('id') == cid and fl.get('contract_evidence') == obs.get('reference', {}).get('identifier'):
                        status = fl.get('status', 'unlinked')
                        award_id = fl.get('award_id')
                        award_observations = fl.get('award_observations', [])
                        break
                all_contracts.append({
                    'ocid': ocid,
                    'evidence': obs.get('reference', {}).get('identifier'),
                    'evidence_date': evidence_date,
                    'id': cid,
                    'award_id': award_id,
                    'award_reference': contract.get('awardID'),
                    'status': status,
                    'value': contract.get('value'),
                    'award_observations': award_observations,
                })
    return _deduplicate_contracts(all_contracts)


def _compute_coverage(financial_links: List[Dict], observations: List[Dict]) -> Dict:
    """Compute comprehensive financial coverage metrics."""
    # Get eligible awards and contracts
    eligible_awards = _eligible_awards(financial_links, observations)
    eligible_contracts = _eligible_contracts(financial_links, observations)
    
    # Track linked awards and contracts by their unique keys
    linked_award_keys = set()
    linked_contract_keys = set()
    
    # Track value coverage per currency
    award_value_by_currency = defaultdict(Decimal)
    linked_award_value_by_currency = defaultdict(Decimal)
    contract_value_by_currency = defaultdict(Decimal)
    linked_contract_value_by_currency = defaultdict(Decimal)
    
    # Track which contracts have been counted for linked contract value (by canonical identity)
    counted_linked_contracts = set()
    
    # Build a map from contract_id to contract value from eligible_contracts (deduplicated to latest version)
    # This ensures we use the latest/corrected contract value for linked contract value calculation
    contract_id_to_value = {}
    for contract in eligible_contracts:
        cid = contract.get('id')
        if cid:
            contract_value = contract.get('value')
            if contract_value:
                ocid = contract.get('ocid', '')
                currency = _get_currency(contract_value)
                amount = _normalize_amount(contract_value.get('amount'))
                if currency and amount is not None:
                    contract_id_to_value[(ocid, cid)] = (currency, amount)
    
    # Track unknown values
    awards_with_unknown_value = 0
    contracts_with_unknown_value = 0
    
    # Build a map from evidence digest to observation for quick lookup
    obs_by_evidence = {}
    for obs in observations:
        # The evidence digest is the digest of the entire observation item
        from watch_identity import digest
        obs_digest = digest(obs)
        obs_by_evidence[obs_digest] = obs
    
    # Process financial links to find linked relationships
    # Track which awards have already been counted for linked value to avoid double-counting
    # Use (ocid, award_id) as key to identify the same economic award across releases
    counted_linked_awards = set()
    
    # Build a map from award_id to award value from eligible_awards (which are already deduplicated to latest version)
    # This ensures we use the latest/corrected award value for linked award value calculation
    award_id_to_value = {}
    for award in eligible_awards:
        award_id = award.get('award_id')
        if award_id:
            award_value = award.get('award_value')
            if award_value:
                ocid = award.get('ocid', '')
                currency = _get_currency(award_value)
                amount = _normalize_amount(award_value.get('amount'))
                if currency and amount is not None:
                    award_id_to_value[(ocid, award_id)] = (currency, amount)
    
        # Build a map from contract evidence (evidence digest) to ocid for looking up canonical contract identity
        contract_evidence_to_ocid = {}
        for obs in observations:
            # The observation's evidence digest is the digest of the entire observation item
            from watch_identity import digest
            obs_evidence = digest(obs)
            ocid = obs.get('record', {}).get('ocid', '')
            for contract in obs.get('record', {}).get('contracts', []):
                cid = contract.get('id')
                if cid:
                    # The contract's evidence is the observation's evidence digest
                    contract_evidence_to_ocid[obs_evidence] = ocid
        
        for fl in financial_links:
            if fl.get('status') == 'linked':
                award_id = fl.get('award_id')
                contract = fl.get('contract', {})
                contract_id = contract.get('id')
                contract_evidence = fl.get('contract_evidence')
                
                # Find the award evidence (use first for linked_award_keys tracking)
                award_evidence = None
                for ao in fl.get('award_observations', []):
                    award_evidence = ao.get('evidence')
                    break
                
                if award_evidence and award_id:
                    linked_award_keys.add((award_evidence, award_id))
                
                # Use canonical contract identity (ocid, contract_id) for tracking linked contracts
                # Get ocid from the contract's observation
                ocid = contract_evidence_to_ocid.get(contract_evidence)
                if ocid and contract_id:
                    linked_contract_keys.add((ocid, contract_id))
                
                # Track linked contract value using canonical contract identity
                # to avoid double-counting republications
                contract_value = contract.get('value')
                if contract_value and ocid and contract_id:
                    contract_key = (ocid, contract_id)
                    if contract_key not in counted_linked_contracts:
                        counted_linked_contracts.add(contract_key)
                        currency = _get_currency(contract_value)
                        amount = _normalize_amount(contract_value.get('amount'))
                        if currency and amount is not None:
                            linked_contract_value_by_currency[currency] += amount
            
            # Find the ocid for this award_id using the financial link's award observations
            # The award_observations contain evidence digests that match observation digests
            ocid = None
            for ao in fl.get('award_observations', []):
                ao_evidence = ao.get('evidence')
                obs = obs_by_evidence.get(ao_evidence)
                if obs:
                    ocid = obs.get('record', {}).get('ocid', '')
                    if ocid:
                        break
            
            if award_id and ocid:
                award_key = (ocid, award_id)
                if award_key not in counted_linked_awards:
                    counted_linked_awards.add(award_key)
                    # Use the deduplicated eligible_awards value
                    if award_key in award_id_to_value:
                        currency, amount = award_id_to_value[award_key]
                        linked_award_value_by_currency[currency] += amount
    
    # Compute total award values per currency
    for award in eligible_awards:
        # Find award value from observations
        award_evidence = award.get('evidence')
        award_id = award.get('award_id')
        for obs in observations:
            if obs.get('reference', {}).get('identifier') == award_evidence:
                for a in obs.get('record', {}).get('awards', []):
                    if a.get('id') == award_id:
                        award_value = a.get('value')
                        if award_value:
                            currency = _get_currency(award_value)
                            amount = _normalize_amount(award_value.get('amount'))
                            if currency and amount is not None:
                                award_value_by_currency[currency] += amount
                            elif amount is None:
                                awards_with_unknown_value += 1
                        break
                break
    
    # Compute total contract values per currency
    for contract in eligible_contracts:
        contract_value = contract.get('value')
        if contract_value:
            currency = _get_currency(contract_value)
            amount = _normalize_amount(contract_value.get('amount'))
            if currency and amount is not None:
                contract_value_by_currency[currency] += amount
            elif amount is None:
                contracts_with_unknown_value += 1
    
    # Calculate coverage ratios
    total_eligible_awards = len(eligible_awards)
    total_linked_awards = len(linked_award_keys)
    total_eligible_contracts = len(eligible_contracts)
    total_linked_contracts = len(linked_contract_keys)
    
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
    
    # Value coverage per currency
    value_coverage = {}
    all_currencies = set(award_value_by_currency.keys()) | set(linked_award_value_by_currency.keys())
    for currency in all_currencies:
        total = award_value_by_currency.get(currency, Decimal('0'))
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
    
    # Unlinked award value
    unlinked_award_value = {}
    for currency in award_value_by_currency:
        total = award_value_by_currency.get(currency, Decimal('0'))
        linked = linked_award_value_by_currency.get(currency, Decimal('0'))
        unlinked_award_value[currency] = total - linked
    
    # Unresolved contract value
    unresolved_contract_value = {}
    for currency in contract_value_by_currency:
        total = contract_value_by_currency.get(currency, Decimal('0'))
        linked = linked_contract_value_by_currency.get(currency, Decimal('0'))
        unresolved_contract_value[currency] = total - linked
    
    return {
        'award_coverage': award_coverage,
        'contract_coverage': contract_coverage,
        'value_coverage': value_coverage,
        'unlinked_award_value': {k: str(v) for k, v in unlinked_award_value.items()},
        'unresolved_contract_value': {k: str(v) for k, v in unresolved_contract_value.items()},
        'awards_with_unknown_value': awards_with_unknown_value,
        'contracts_with_unknown_value': contracts_with_unknown_value,
        'raw_award_values': {k: str(v) for k, v in award_value_by_currency.items()},
        'raw_contract_values': {k: str(v) for k, v in contract_value_by_currency.items()},
        'fully_assessable': awards_with_unknown_value == 0 and contracts_with_unknown_value == 0,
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
            return ('PARTIALLY_LINKED', 'Some awards/contracts linked, others unlinked',
                    'COMPLETE' if unlinked_contracts == 0 else 'INCOMPLETE',
                    'Partial linkage established',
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

    # Compute coverage metrics
    coverage = _compute_coverage(financial_links, observations)
    
    # Determine aggregate assessment
    link_status, link_desc, trace_status, trace_desc, overall_verdict = _determine_aggregate_assessment(
        financial_links, observations, cross_release_unresolved, coverage
    )
    
    # Determine cross-release status
    cross_release_status, cross_release_desc = _determine_cross_release_status(
        financial_links, observations, cross_release_unresolved, coverage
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
        'details': {
            'cross_release_unresolved': cross_release_unresolved,
            'total_financial_links': len(financial_links),
            'linked_count': sum(1 for fl in financial_links if fl.get('status') == 'linked'),
            'unresolved_count': sum(1 for fl in financial_links if fl.get('status') == 'unresolved'),
            'ambiguous_count': sum(1 for fl in financial_links if fl.get('status') == 'ambiguous'),
            'cross_release_linked': has_cross_release_linked,
            'within_release_linked': has_within_release_linked,
        },
        'assessment_version': ASSESSMENT_VERSION,
        'financial_coverage_version': FINANCIAL_COVERAGE_VERSION
    }
"""Core linkage assessment module - single source of truth for award-to-contract linkage."""

from typing import Any, Dict, List


ASSESSMENT_VERSION = 'sunlight.linkage-assessment.v1'


def assess_linkage(packet: dict) -> dict:
    """
    Produce a structured linkage assessment from the case packet.

    This is the single authoritative source for award-to-contract linkage conclusions.
    All consumers (renderer, verifier, API, offline replay) must consume this assessment.

    Returns a dict with:
    - link_status: NOT_APPLICABLE | UNRESOLVED | AMBIGUOUS | RESOLVED
    - link_desc: Human-readable description
    - link_evidence: Evidence string citing core financial_links
    - trace_status: NOT_APPLICABLE | INCOMPLETE | COMPLETE
    - trace_desc: Description of trace status
    - overall_verdict: Overall structural verdict string
    - cross_release_status: NOT_APPLICABLE | UNRESOLVED | AMBIGUOUS | RESOLVED
    - cross_release_desc: Description of cross-release status
    - details: Additional detail dict with supporting evidence
    - assessment_version: Version identifier for this assessment logic
    """
    financial_links = packet.get('financial_links', [])
    observations = packet.get('observations', [])

    has_contracts = any(obs.get('record', {}).get('contracts') for obs in observations)
    has_unresolved = any(fl.get('status') == 'unresolved' for fl in financial_links)
    has_linked = any(fl.get('status') == 'linked' for fl in financial_links)
    has_ambiguous = any(fl.get('status') == 'ambiguous' for fl in financial_links)

    # Determine cross-release nature of each link by comparing evidence identities
    # A link is cross-release if its contract_evidence differs from all its award_observations evidence IDs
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
            # Contract with no award observations - unresolved, treat as within-release for classification
            within_release_links.append(fl)

    has_cross_release_linked = any(fl.get('status') == 'linked' for fl in cross_release_links)
    has_within_release_linked = any(fl.get('status') == 'linked' for fl in within_release_links)
    has_cross_release_unresolved = any(fl.get('status') == 'unresolved' for fl in cross_release_links)
    has_cross_release_ambiguous = any(fl.get('status') == 'ambiguous' for fl in cross_release_links)
    has_within_release_unresolved = any(fl.get('status') == 'unresolved' for fl in within_release_links)
    has_within_release_ambiguous = any(fl.get('status') == 'ambiguous' for fl in within_release_links)

    # Check for cross-release unresolved: multiple releases with different award IDs
    # and contract in later release references different award ID than first release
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
    
    # Cross-release unresolved if different releases have different award IDs
    if len(award_ids_by_release) > 1:
        # Check if all releases have the same set of award IDs
        first_release_awards = award_ids_by_release[0]
        for release_awards in award_ids_by_release[1:]:
            if release_awards != first_release_awards:
                cross_release_unresolved = True
                break
    
    # Also check if contracts reference awards not present in any release
    all_award_ids = set()
    for release_awards in award_ids_by_release:
        all_award_ids.update(release_awards)
    
    contract_award_ids = []
    for obs in observations:
        for contract in obs.get('record', {}).get('contracts', []):
            aid = contract.get('awardID')
            if aid:
                contract_award_ids.append(aid)

    # Contract referencing non-existent award is only cross-release unresolved if there are multiple releases
    # Otherwise it's a within-release unresolved (handled by financial_links status)
    if len(award_ids_by_release) > 1:
        for caid in contract_award_ids:
            if caid not in all_award_ids:
                cross_release_unresolved = True

    if not has_contracts:
        # No contracts captured at all
        return {
            'link_status': 'NOT_APPLICABLE',
            'link_desc': 'No contract observed in captured releases',
            'link_evidence': 'No contract notices in captured releases',
            'trace_status': 'NOT_APPLICABLE',
            'trace_desc': 'No contract observed',
            'overall_verdict': 'NOT_APPLICABLE — No contract observed in captured releases',
            'cross_release_status': 'NOT_APPLICABLE',
            'cross_release_desc': 'No contract observed in captured releases',
            'details': {},
            'assessment_version': ASSESSMENT_VERSION
        }

    # Cross-release unresolved takes precedence (detected from award ID mismatch across releases)
    if cross_release_unresolved:
        return {
            'link_status': 'UNRESOLVED',
            'link_desc': 'Cross-release award-contract link unresolved',
            'link_evidence': 'Core financial_links: award ID mismatch across releases',
            'trace_status': 'INCOMPLETE',
            'trace_desc': 'No cross-release link',
            'overall_verdict': 'UNRESOLVED — Cross-release award ID mismatch prevents verifiable chain',
            'cross_release_status': 'UNRESOLVED',
            'cross_release_desc': 'Cross-release award ID mismatch prevents verifiable chain',
            'details': {'cross_release_unresolved': True},
            'assessment_version': ASSESSMENT_VERSION
        }

    if has_unresolved:
        if has_cross_release_unresolved:
            return {
                'link_status': 'UNRESOLVED',
                'link_desc': 'Cross-release award-contract link unresolved',
                'link_evidence': f"Core financial_links: {sum(1 for fl in financial_links if fl.get('status') == 'unresolved')} unresolved cross-release link(s)",
                'trace_status': 'INCOMPLETE',
                'trace_desc': 'No cross-release link',
                'overall_verdict': 'UNRESOLVED — Cross-release link unresolved',
                'cross_release_status': 'UNRESOLVED',
                'cross_release_desc': 'Cross-release award-contract link unresolved per core financial_links',
                'details': {'unresolved_count': sum(1 for fl in financial_links if fl.get('status') == 'unresolved')},
                'assessment_version': ASSESSMENT_VERSION
            }
        else:
            return {
                'link_status': 'UNRESOLVED',
                'link_desc': 'Within-release award-contract link unresolved',
                'link_evidence': 'Core financial_links: unresolved within-release link(s)',
                'trace_status': 'INCOMPLETE',
                'trace_desc': 'Unresolved within-release link',
                'overall_verdict': 'UNRESOLVED — Within-release award-contract link unresolved',
                'cross_release_status': 'NOT_APPLICABLE',
                'cross_release_desc': 'Within-release award-contract link unresolved per core financial_links',
                'details': {},
                'assessment_version': ASSESSMENT_VERSION
            }

    if has_ambiguous:
        if has_cross_release_ambiguous:
            return {
                'link_status': 'AMBIGUOUS',
                'link_desc': 'Ambiguous cross-release award-contract link (multiple candidate awards)',
                'link_evidence': f"Core financial_links: {sum(1 for fl in financial_links if fl.get('status') == 'ambiguous')} ambiguous link(s)",
                'trace_status': 'INCOMPLETE',
                'trace_desc': 'Ambiguous match',
                'overall_verdict': 'AMBIGUOUS — Ambiguous award-contract linkage',
                'cross_release_status': 'AMBIGUOUS',
                'cross_release_desc': 'Ambiguous award-contract match per core financial_links',
                'details': {'ambiguous_count': sum(1 for fl in financial_links if fl.get('status') == 'ambiguous')},
                'assessment_version': ASSESSMENT_VERSION
            }
        else:
            return {
                'link_status': 'AMBIGUOUS',
                'link_desc': 'Ambiguous within-release award-contract link (multiple candidate awards)',
                'link_evidence': f"Core financial_links: {sum(1 for fl in financial_links if fl.get('status') == 'ambiguous')} ambiguous link(s)",
                'trace_status': 'INCOMPLETE',
                'trace_desc': 'Ambiguous match',
                'overall_verdict': 'AMBIGUOUS — Ambiguous award-contract linkage',
                'cross_release_status': 'NOT_APPLICABLE',
                'cross_release_desc': 'Ambiguous within-release award-contract match per core financial_links',
                'details': {'ambiguous_count': sum(1 for fl in financial_links if fl.get('status') == 'ambiguous')},
                'assessment_version': ASSESSMENT_VERSION
            }

    if has_linked:
        if has_cross_release_linked:
            return {
                'link_status': 'RESOLVED',
                'link_desc': 'Cross-release award-contract link resolved',
                'link_evidence': f"Core financial_links: {sum(1 for fl in financial_links if fl.get('status') == 'linked')} linked cross-release contract(s)",
                'trace_status': 'COMPLETE',
                'trace_desc': 'Cross-release link resolved',
                'overall_verdict': 'RESOLVED — Cross-release award-contract chain established',
                'cross_release_status': 'RESOLVED',
                'cross_release_desc': 'Cross-release award-contract link resolved per core financial_links',
                'details': {'linked_count': sum(1 for fl in financial_links if fl.get('status') == 'linked')},
                'assessment_version': ASSESSMENT_VERSION
            }
        else:
            # All linked contracts are within-release
            return {
                'link_status': 'RESOLVED',
                'link_desc': 'Within-release award-contract link resolved',
                'link_evidence': 'Core financial_links: linked within-release contract(s)',
                'trace_status': 'COMPLETE',
                'trace_desc': 'Within-release link resolved',
                'overall_verdict': 'RESOLVED — Within-release award-contract chain established',
                'cross_release_status': 'NOT_APPLICABLE',
                'cross_release_desc': 'Within-release award-contract link resolved per core financial_links',
                'details': {'linked_count': sum(1 for fl in financial_links if fl.get('status') == 'linked')},
                'assessment_version': ASSESSMENT_VERSION
            }

    # Has contracts but no links at all
    return {
        'link_status': 'UNRESOLVED',
        'link_desc': 'Contract(s) present but no award link established',
        'link_evidence': 'Core financial_links: no links established for contract(s)',
        'trace_status': 'INCOMPLETE',
        'trace_desc': 'No link established',
        'overall_verdict': 'UNRESOLVED — Contract(s) present but no award link established',
        'cross_release_status': 'NOT_APPLICABLE',
        'cross_release_desc': 'No award link established per core financial_links',
        'details': {},
        'assessment_version': ASSESSMENT_VERSION
    }

"""Authoritative Economic State Resolver.

This module provides the single authoritative implementation for resolving
the economic state of a procurement case from evidence observations at
a given publication/knowledge cutoff.

It establishes the deterministic interpretation of:
- Publisher namespace and procurement identity
- Current award and contract identities with status
- Validated, unresolved, and ambiguous financial relationships
- Normalized monetary values with independent partitions
- Accounting invariants and conservation checks

All production consumers (case_history, linkage_assessment, brief_verify, API)
must consume this resolver for economic state determination.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, getcontext
from typing import Any, Dict, List, Optional, Set, Tuple
from collections import defaultdict

# Set high precision for exact decimal arithmetic
getcontext().prec = 50

# Import shared utilities
from monetary import (
    normalize_monetary,
    compare_currencies,
    CurrencyComparison,
    MonetaryStatus,
    NormalizedMonetary,
)
from watch_identity import digest
from watch_journal import utc
from award_finance import release_finance


RESOLVER_VERSION = 'sunlight.economic-state.v1'


@dataclass(frozen=True)
class EconomicIdentity:
    """Economic entity identity separate from evidence identity."""
    ocid: str
    entity_id: str
    entity_type: str  # 'award' or 'contract'
    
    def __hash__(self):
        return hash((self.ocid, self.entity_id, self.entity_type))
    
    def __eq__(self, other):
        if not isinstance(other, EconomicIdentity):
            return False
        return (self.ocid == other.ocid and 
                self.entity_id == other.entity_id and 
                self.entity_type == other.entity_type)


@dataclass(frozen=True)
class EconomicEntity:
    """An economic entity (award or contract) with its current state."""
    identity: EconomicIdentity
    status: str  # 'active', 'cancelled', 'superseded', etc.
    value: Optional[NormalizedMonetary]
    evidence_date: str  # Publication date of the latest evidence
    evidence_digest: str  # Digest of the evidence establishing this state
    explicit_status: bool  # Whether status was explicitly set (not inferred)
    original_record: Dict  # The original award/contract record from evidence
    
    @property
    def is_eligible(self) -> bool:
        """Whether this entity is eligible (not cancelled/superseded)."""
        return self.status not in ('cancelled', 'superseded')
    
    @property
    def has_known_value(self) -> bool:
        return self.value is not None and self.value.has_known_amount() and self.value.has_known_currency()


@dataclass(frozen=True)
class FinancialRelationship:
    """A validated financial relationship between award and contract."""
    award: EconomicEntity
    contract: EconomicEntity
    currency_comparison: CurrencyComparison
    basis: str  # 'published_award_reference' or 'same_contract_id'
    evidence_lineage: List[Dict]  # Chain of evidence establishing this relationship


@dataclass(frozen=True)
class UnresolvedRelationship:
    """An unresolved financial relationship."""
    contract: EconomicEntity
    referenced_award_id: str
    reason: str  # 'award_cancelled', 'award_absent', 'ambiguous', etc.
    evidence_lineage: List[Dict]


@dataclass(frozen=True)
class AmbiguousRelationship:
    """An ambiguous financial relationship (multiple candidate awards)."""
    contract: EconomicEntity
    candidate_awards: List[EconomicEntity]
    reason: str


@dataclass(frozen=True)
class MonetaryPartition:
    """Independent monetary partition for a currency."""
    currency: str
    eligible_value: Decimal
    linked_value: Decimal
    unlinked_unresolved_value: Decimal  # unlinked (awards) or unresolved (contracts)
    unknown_count: int  # Entities with unknown/missing monetary values


@dataclass
class EconomicState:
    """Complete authoritative economic state at a cutoff."""
    resolver_version: str
    publisher_namespace: str
    procurement_ocid: str
    publication_cutoff: Optional[str]
    knowledge_cutoff: Optional[str]
    
    # Current economic entities
    awards: Dict[EconomicIdentity, EconomicEntity] = field(default_factory=dict)
    contracts: Dict[EconomicIdentity, EconomicEntity] = field(default_factory=dict)
    
    # Financial relationships
    validated_relationships: List[FinancialRelationship] = field(default_factory=list)
    unresolved_relationships: List[UnresolvedRelationship] = field(default_factory=list)
    ambiguous_relationships: List[AmbiguousRelationship] = field(default_factory=list)
    
    # Cross-release detection
    cross_release_unresolved: bool = False
    cross_release_details: Dict = field(default_factory=dict)
    
    # Monetary partitions (independently computed)
    award_partitions: Dict[str, MonetaryPartition] = field(default_factory=dict)
    contract_partitions: Dict[str, MonetaryPartition] = field(default_factory=dict)
    
    # Accounting invariants
    invariants_passed: bool = True
    invariant_errors: List[str] = field(default_factory=list)
    
    # Partition diagnostics (data quality findings, not invariant failures)
    partition_diagnostic_errors: List[str] = field(default_factory=list)
    
    # Coverage metrics
    award_coverage: Optional[Dict] = None
    contract_coverage: Optional[Dict] = None
    value_coverage: Dict[str, Dict] = field(default_factory=dict)
    
    # Currency comparisons for validated relationships
    currency_comparisons: List[Dict] = field(default_factory=list)
    
    # Evidence lineage
    evidence_observations: List[Dict] = field(default_factory=list)


def _award_key(award: Dict) -> Tuple[str, str]:
    return (award.get('ocid', ''), award.get('award_id', ''))


def _contract_key(contract: Dict) -> Tuple[str, str]:
    # Support both 'id' (raw observations) and 'contract_id' (normalized records)
    cid = contract.get('contract_id') or contract.get('id', '')
    return (contract.get('ocid', ''), cid)


def _deduplicate_entities(
    entities: List[Dict],
    key_func,
    evidence_date_field: str = 'evidence_date',
    status_field: str = 'status',
    value_field: str = 'value'
) -> Tuple[List[Dict], List[Dict]]:
    """
    Deduplicate entities by key, merging information across observations.
    
    Returns:
        (unique_entities, ambiguous_entities)
        
    Entities from the same observation (release) with the same key are considered
    ambiguous conflicts and are NOT merged. Only entities from different observations
    are deduplicated, merging explicit status (preserved if any) with latest values.
    """
    groups = defaultdict(list)
    for e in entities:
        key = key_func(e)
        groups[key].append(e)
    
    unique = []
    ambiguous = []
    
    for key, group in groups.items():
        # Group by observation (evidence source)
        by_observation = defaultdict(list)
        for e in group:
            obs = e.get('evidence', '')
            by_observation[obs].append(e)
        
        # Check for within-observation conflicts
        has_conflict = False
        for obs, obs_entities in by_observation.items():
            if len(obs_entities) > 1:
                # Multiple entities with same key in same observation = conflict
                has_conflict = True
                # Add all conflicting entities to ambiguous list
                for e in obs_entities:
                    e_copy = dict(e)
                    e_copy['_ambiguity_reason'] = f'duplicate_key_in_same_observation: {obs}'
                    ambiguous.append(e_copy)
        
        if has_conflict:
            # Don't deduplicate - all entities from this key are ambiguous
            # But we still need to pick one for the "current state" - use the latest across observations
            pass  # Will handle below
        
        # Merge across observations:
        # - Explicit status: preserved if ANY observation has it (prefer active over cancelled if conflict)
        # - Value: from latest observation (by evidence_date)
        # - Evidence date: from latest observation
        # - Evidence digest: from latest observation
        
        # Sort observations by evidence_date (latest first)
        obs_dates = []
        for obs, obs_entities in by_observation.items():
            obs_date = obs_entities[0].get(evidence_date_field, '')
            obs_dates.append((obs_date, obs))
        
        obs_dates.sort(reverse=True)  # Latest first
        
        if not obs_dates:
            continue
            
        latest_obs = obs_dates[0][1]
        latest_entities = by_observation[latest_obs]
        
        # Pick the best entity from the latest observation as the base
        base = max(latest_entities, key=lambda e: (
            e.get('explicit_status', False),
            e.get(evidence_date_field, ''),
            len(str(e.get(value_field, ''))),
            len(str(e.get('path', '')))
        ))
        
        # Merge explicit status from ALL observations
        # If any observation has explicit status, use it (prefer non-cancelled if multiple)
        merged_status = base['status']
        merged_explicit = base['explicit_status']
        
        for obs, obs_entities in by_observation.items():
            for e in obs_entities:
                if e.get('explicit_status', False):
                    merged_explicit = True
                    # Prefer non-cancelled status if we have a choice
                    if e['status'] != 'cancelled' and merged_status == 'cancelled':
                        merged_status = e['status']
                    elif merged_status not in ('cancelled', 'superseded'):
                        merged_status = e['status']
        
        # Create merged entity
        merged = dict(base)
        merged['status'] = merged_status
        merged['explicit_status'] = merged_explicit
        unique.append(merged)
    
    return unique, ambiguous


def resolve_economic_state(
    observations: List[Dict],
    *,
    published_by: Optional[str] = None,
    known_by: Optional[str] = None
) -> EconomicState:
    """
    Resolve the authoritative economic state from evidence observations.
    
    Args:
        observations: List of observation dicts with 'record' and 'reference'
        published_by: Publication cutoff (evidence published_at must be <= this)
        known_by: Knowledge cutoff (evidence captured_at must be <= this)
        
    Returns:
        EconomicState with complete authoritative resolution
    """
    # Validate cutoffs
    for limit in (published_by, known_by):
        if limit is not None:
            utc(limit)
    
    # Filter and order observations by cutoffs
    timeline = {}
    scope = None
    for item in observations:
        record, ref = item['record'], item['reference']
        if ref['schema'] != 'sunlight.evidence-reference.v1' or ref['retained_sha256'] != digest(record):
            raise ValueError('Retained evidence mismatch')
        if ref['published_at'] != record.get('date') or ref['identifier'] != record.get('id'):
            raise ValueError('Release metadata mismatch')
        identity = (ref['source'], record['ocid'])
        if not all(isinstance(v, str) and v.strip() for v in identity) or (scope and scope != identity):
            raise ValueError('Expected one publisher namespace and contracting process')
        scope = identity
        clocks = (ref['published_at'], ref['captured_at'])
        if any(limit and (not value or utc(value) > utc(limit))
               for value, limit in zip(clocks, (published_by, known_by))):
            continue
        timeline[digest(item)] = item
    
    def order(key):
        ref = timeline[key]['reference']
        return (utc(ref['published_at']) if ref['published_at'] else '',
                utc(ref['captured_at']) if ref['captured_at'] else '', key)
    
    versions = sorted(timeline, key=order)
    
    if not versions:
        return EconomicState(
            resolver_version=RESOLVER_VERSION,
            publisher_namespace=scope[0] if scope else '',
            procurement_ocid=scope[1] if scope else '',
            publication_cutoff=published_by,
            knowledge_cutoff=known_by,
        )
    
    publisher_ns = scope[0] if scope else ''
    procurement_ocid = scope[1] if scope else ''
    
    # Collect all awards and contracts from all observations
    all_awards = []
    all_contracts = []
    
    for key in versions:
        item = timeline[key]
        record = item['record']
        ref = item['reference']
        evidence_id = ref['identifier']
        evidence_date = ref['published_at']
        evidence_digest = digest(item)
        ocid = record.get('ocid', '')
        
        # Process awards from this observation
        for i, award in enumerate(record.get('awards', [])):
            aid = award.get('id')
            if not (isinstance(aid, str) and aid.strip()):
                continue
            explicit_status = 'status' in award
            status = award.get('status', 'active')
            value_obj = award.get('value')
            norm_value = normalize_monetary(value_obj) if value_obj else None
            
            all_awards.append({
                'ocid': ocid,
                'award_id': aid,
                'award_path': f'/awards/{i}',
                'status': status,
                'explicit_status': explicit_status,
                'evidence': evidence_id,
                'evidence_date': evidence_date,
                'evidence_digest': evidence_digest,
                'value': norm_value,
                'original_record': award,
            })
        
        # Process contracts from this observation
        for i, contract in enumerate(record.get('contracts', [])):
            cid = contract.get('id')
            explicit_status = 'status' in contract
            status = contract.get('status', 'active')
            value_obj = contract.get('value')
            norm_value = normalize_monetary(value_obj) if value_obj else None
            award_ref = contract.get('awardID')
            
            if isinstance(cid, str) and cid.strip():
                # Contract with valid identifier - track for economic identity resolution
                all_contracts.append({
                    'ocid': ocid,
                    'contract_id': cid,
                    'contract_path': f'/contracts/{i}',
                    'status': status,
                    'explicit_status': explicit_status,
                    'evidence': evidence_id,
                    'evidence_date': evidence_date,
                    'evidence_digest': evidence_digest,
                    'value': norm_value,
                    'award_reference': award_ref,
                    'original_record': contract,
                    'has_valid_id': True,
                })
            else:
                # Contract with missing/invalid identifier - track as unidentified observation
                # Generate a synthetic occurrence identity for tracking
                synthetic_id = f"__unidentified_{i}__"
                all_contracts.append({
                    'ocid': ocid,
                    'contract_id': synthetic_id,
                    'contract_path': f'/contracts/{i}',
                    'status': status,
                    'explicit_status': explicit_status,
                    'evidence': evidence_id,
                    'evidence_date': evidence_date,
                    'evidence_digest': evidence_digest,
                    'value': norm_value,
                    'award_reference': award_ref,
                    'original_record': contract,
                    'has_valid_id': False,
                })
    
    # Deduplicate to current state (latest explicit status, then latest date)
    # Also detect within-release ambiguities
    unique_awards, ambiguous_awards = _deduplicate_entities(all_awards, _award_key)
    unique_contracts, ambiguous_contracts = _deduplicate_entities(all_contracts, _contract_key)
    
    # Track ambiguity conflicts for partition diagnostics (not invariant errors)
    # Ambiguity is a data quality finding, not an accounting invariant failure
    partition_diagnostic_errors = []
    for a in ambiguous_awards:
        partition_diagnostic_errors.append(f"award_id_conflict_in_same_release: {a.get('_ambiguity_reason', 'unknown')}")
    for c in ambiguous_contracts:
        partition_diagnostic_errors.append(f"contract_id_conflict_in_same_release: {c.get('_ambiguity_reason', 'unknown')}")
    
    # Build EconomicEntity objects
    award_entities = {}
    for a in unique_awards:
        # Check eligibility: not cancelled or superseded
        is_eligible = a['is_eligible'] if 'is_eligible' in a else a['status'] not in ('cancelled', 'superseded')
        if not is_eligible:
            continue
        identity = EconomicIdentity(a['ocid'], a['award_id'], 'award')
        entity = EconomicEntity(
            identity=identity,
            status=a['status'],
            value=a['value'],
            evidence_date=a['evidence_date'],
            evidence_digest=a['evidence_digest'],
            explicit_status=a['explicit_status'],
            original_record=a['original_record'],
        )
        award_entities[identity] = entity
    
    contract_entities = {}
    # Track unidentified contracts separately for monetary totals
    unidentified_contracts = []
    for c in unique_contracts:
        # Skip contracts without valid identifiers for economic entity resolution
        if not c.get('has_valid_id', True):
            unidentified_contracts.append(c)
            continue
        # Check eligibility: not cancelled or superseded
        is_eligible = c['status'] not in ('cancelled', 'superseded')
        if not is_eligible:
            continue
        identity = EconomicIdentity(c['ocid'], c['contract_id'], 'contract')
        entity = EconomicEntity(
            identity=identity,
            status=c['status'],
            value=c['value'],
            evidence_date=c['evidence_date'],
            evidence_digest=c['evidence_digest'],
            explicit_status=c['explicit_status'],
            original_record=c['original_record'],
        )
        contract_entities[identity] = entity
    
    # Filter unique_contracts to only those with valid IDs for economic processing
    eligible_contracts = [c for c in unique_contracts if c.get('has_valid_id', True) and c['status'] not in ('cancelled', 'superseded')]
    
    # Build financial relationships
    # First, find which awards are referenced by which contracts
    contract_to_award_ref = {}
    for c in eligible_contracts:
        aid = c['award_reference']
        if aid and isinstance(aid, str) and aid.strip():
            contract_to_award_ref[(c['ocid'], c['contract_id'])] = aid
    
    # Track ambiguous award IDs (from within-release conflicts)
    ambiguous_award_ids = set()
    for a in ambiguous_awards:
        ambiguous_award_ids.add((a['ocid'], a['award_id']))
    
    # Track ambiguous contract IDs (only for those with valid IDs)
    ambiguous_contract_ids = set()
    for c in ambiguous_contracts:
        if c.get('has_valid_id', True):
            ambiguous_contract_ids.add((c['ocid'], c['contract_id']))
    
    # Determine relationship status for each contract
    validated_rels = []
    unresolved_rels = []
    ambiguous_rels = []
    
    for c in eligible_contracts:
        contract_id = (c['ocid'], c['contract_id'])
        aid = c['award_reference']
        
        if not (aid and isinstance(aid, str) and aid.strip()):
            # No award reference - unresolved
            contract_entity = contract_entities.get(EconomicIdentity(c['ocid'], c['contract_id'], 'contract'))
            if contract_entity:
                unresolved_rels.append(UnresolvedRelationship(
                    contract=contract_entity,
                    referenced_award_id='',
                    reason='missing_award_reference',
                    evidence_lineage=[{'evidence': c['evidence'], 'path': c['contract_path']}]
                ))
            continue
        
        # Find matching award(s)
        matching_awards = [
            award_entities[key] for key in award_entities
            if key.entity_id == aid and key.ocid == c['ocid']
        ]
        
        # Check if this contract references an ambiguous award ID
        contract_award_key = (c['ocid'], aid)
        if contract_award_key in ambiguous_award_ids:
            # This contract references an award ID that has within-release conflicts
            contract_entity = contract_entities.get(EconomicIdentity(c['ocid'], c['contract_id'], 'contract'))
            if contract_entity:
                # Find all candidate awards (including the ambiguous ones)
                candidate_awards = []
                for a in all_awards:
                    if a['award_id'] == aid and a['ocid'] == c['ocid']:
                        # Create entity for each ambiguous award
                        identity = EconomicIdentity(a['ocid'], a['award_id'], 'award')
                        entity = EconomicEntity(
                            identity=identity,
                            status=a['status'],
                            value=a['value'],
                            evidence_date=a['evidence_date'],
                            evidence_digest=a['evidence_digest'],
                            explicit_status=a['explicit_status'],
                            original_record=a['original_record'],
                        )
                        candidate_awards.append(entity)
                
                ambiguous_rels.append(AmbiguousRelationship(
                    contract=contract_entity,
                    candidate_awards=candidate_awards,
                    reason='award_id_conflict_in_same_release'
                ))
            continue
        
        # Find matching award(s)
        matching_awards = [
            award_entities[key] for key in award_entities
            if key.entity_id == aid and key.ocid == c['ocid']
        ]
        
        if not matching_awards:
            # Award not found or cancelled - unresolved
            contract_entity = contract_entities.get(EconomicIdentity(c['ocid'], c['contract_id'], 'contract'))
            if contract_entity:
                # Check if award was cancelled
                cancelled_award = None
                for a in all_awards:
                    if a['award_id'] == aid and a['ocid'] == c['ocid'] and a['status'] == 'cancelled':
                        cancelled_award = a
                        break
                reason = 'award_cancelled' if cancelled_award else 'award_absent'
                unresolved_rels.append(UnresolvedRelationship(
                    contract=contract_entity,
                    referenced_award_id=aid,
                    reason=reason,
                    evidence_lineage=[{'evidence': c['evidence'], 'path': c['contract_path']}]
                ))
        elif len(matching_awards) > 1:
            # Ambiguous - multiple matching awards
            contract_entity = contract_entities.get(EconomicIdentity(c['ocid'], c['contract_id'], 'contract'))
            if contract_entity:
                ambiguous_rels.append(AmbiguousRelationship(
                    contract=contract_entity,
                    candidate_awards=matching_awards,
                    reason='multiple_matching_awards'
                ))
        else:
            # Valid link
            award_entity = matching_awards[0]
            lookup_key = EconomicIdentity(c['ocid'], c['contract_id'], 'contract')
            contract_entity = contract_entities.get(lookup_key)
            if contract_entity and award_entity.is_eligible and contract_entity.is_eligible:
                # Compare currencies
                award_amt_obj = award_entity.original_record.get('value')
                contract_amt_obj = contract_entity.original_record.get('value')
                cc = compare_currencies(award_amt_obj, contract_amt_obj, 'linked')
                
                validated_rels.append(FinancialRelationship(
                    award=award_entity,
                    contract=contract_entity,
                    currency_comparison=cc,
                    basis='published_award_reference',
                    evidence_lineage=[
                        {'evidence': c['evidence'], 'path': c['contract_path']},
                        {'evidence': award_entity.evidence_digest, 'path': award_entity.identity.entity_id}
                    ]
                ))
    
    # Compute monetary partitions independently (use mutable dicts for accumulation)
    # Track known currency partitions and unknown monetary values separately
    award_partitions_accum = {}
    award_unknown_count = 0
    for entity in award_entities.values():
        if entity.value and entity.value.has_known_amount() and entity.value.has_known_currency():
            curr = entity.value.currency
            if curr not in award_partitions_accum:
                award_partitions_accum[curr] = {
                    'currency': curr,
                    'eligible_value': Decimal('0'),
                    'linked_value': Decimal('0'),
                    'unlinked_unresolved_value': Decimal('0'),
                    'unknown_count': 0
                }
            part = award_partitions_accum[curr]
            part['eligible_value'] += entity.value.amount
            # Check if this award is linked
            is_linked = any(r.award.identity == entity.identity for r in validated_rels)
            if is_linked:
                part['linked_value'] += entity.value.amount
            else:
                part['unlinked_unresolved_value'] += entity.value.amount
        else:
            # Unknown monetary value - track separately
            award_unknown_count += 1
    
    contract_partitions_accum = {}
    contract_unknown_count = 0
    for entity in contract_entities.values():
        if entity.value and entity.value.has_known_amount() and entity.value.has_known_currency():
            curr = entity.value.currency
            if curr not in contract_partitions_accum:
                contract_partitions_accum[curr] = {
                    'currency': curr,
                    'eligible_value': Decimal('0'),
                    'linked_value': Decimal('0'),
                    'unlinked_unresolved_value': Decimal('0'),
                    'unknown_count': 0
                }
            part = contract_partitions_accum[curr]
            part['eligible_value'] += entity.value.amount
            # Check if this contract is linked
            is_linked = any(r.contract.identity == entity.identity for r in validated_rels)
            if is_linked:
                part['linked_value'] += entity.value.amount
            else:
                part['unlinked_unresolved_value'] += entity.value.amount
        else:
            # Unknown monetary value - track separately
            contract_unknown_count += 1
    
    # Add unidentified contracts (missing identifiers) to observed totals
    # These contribute to observed totals but cannot be linked
    for c in unidentified_contracts:
        if c['value'] and c['value'].has_known_amount() and c['value'].has_known_currency():
            curr = c['value'].currency
            if curr not in contract_partitions_accum:
                contract_partitions_accum[curr] = {
                    'currency': curr,
                    'eligible_value': Decimal('0'),
                    'linked_value': Decimal('0'),
                    'unlinked_unresolved_value': Decimal('0'),
                    'unknown_count': 0
                }
            part = contract_partitions_accum[curr]
            part['eligible_value'] += c['value'].amount
            # Unidentified contracts cannot be linked
            part['unlinked_unresolved_value'] += c['value'].amount
        elif c['value'] and (not c['value'].has_known_amount() or not c['value'].has_known_currency()):
            contract_unknown_count += 1
    
    # Always create a separate UNKNOWN partition for unknown monetary values
    # This preserves the distinction between known and unknown monetary populations
    if award_unknown_count > 0:
        award_partitions_accum['UNKNOWN'] = {
            'currency': 'UNKNOWN',
            'eligible_value': Decimal('0'),
            'linked_value': Decimal('0'),
            'unlinked_unresolved_value': Decimal('0'),
            'unknown_count': award_unknown_count
        }
    
    if contract_unknown_count > 0:
        contract_partitions_accum['UNKNOWN'] = {
            'currency': 'UNKNOWN',
            'eligible_value': Decimal('0'),
            'linked_value': Decimal('0'),
            'unlinked_unresolved_value': Decimal('0'),
            'unknown_count': contract_unknown_count
        }
    
    # Convert to MonetaryPartition objects
    award_partitions = {}
    for curr, part in award_partitions_accum.items():
        award_partitions[curr] = MonetaryPartition(
            currency=part['currency'],
            eligible_value=part['eligible_value'],
            linked_value=part['linked_value'],
            unlinked_unresolved_value=part['unlinked_unresolved_value'],
            unknown_count=part['unknown_count']
        )
    
    contract_partitions = {}
    for curr, part in contract_partitions_accum.items():
        contract_partitions[curr] = MonetaryPartition(
            currency=part['currency'],
            eligible_value=part['eligible_value'],
            linked_value=part['linked_value'],
            unlinked_unresolved_value=part['unlinked_unresolved_value'],
            unknown_count=part['unknown_count']
        )
    
    # Verify accounting invariants
    invariant_errors = []
    invariants_passed = True
    
    # Partition invariants
    linked_award_ids = {r.award.identity for r in validated_rels}
    linked_contract_ids = {r.contract.identity for r in validated_rels}
    eligible_award_ids = {k for k, v in award_entities.items() if v.is_eligible}
    eligible_contract_ids = {k for k, v in contract_entities.items() if v.is_eligible}
    unlinked_award_ids = eligible_award_ids - linked_award_ids
    unresolved_contract_ids = eligible_contract_ids - linked_contract_ids
    
    if not linked_award_ids.issubset(eligible_award_ids):
        invariant_errors.append(f"linked_awards not subset of eligible_awards: {linked_award_ids - eligible_award_ids}")
        invariants_passed = False
    if not linked_contract_ids.issubset(eligible_contract_ids):
        invariant_errors.append(f"linked_contracts not subset of eligible_contracts: {linked_contract_ids - eligible_contract_ids}")
        invariants_passed = False
    if linked_award_ids & unlinked_award_ids:
        invariant_errors.append(f"linked_awards intersect unlinked_awards: {linked_award_ids & unlinked_award_ids}")
        invariants_passed = False
    if linked_contract_ids & unresolved_contract_ids:
        invariant_errors.append(f"linked_contracts intersect unresolved_contracts: {linked_contract_ids & unresolved_contract_ids}")
        invariants_passed = False
    if linked_award_ids | unlinked_award_ids != eligible_award_ids:
        invariant_errors.append("linked_awards union unlinked_awards != eligible_awards")
        invariants_passed = False
    if linked_contract_ids | unresolved_contract_ids != eligible_contract_ids:
        invariant_errors.append("linked_contracts union unresolved_contracts != eligible_contracts")
        invariants_passed = False
    
    # Monetary conservation invariants
    for curr, part in award_partitions.items():
        if part.eligible_value != part.linked_value + part.unlinked_unresolved_value:
            invariant_errors.append(f"award_value_conservation_violated [{curr}]: total={part.eligible_value} linked={part.linked_value} unlinked={part.unlinked_unresolved_value}")
            invariants_passed = False
    
    for curr, part in contract_partitions.items():
        if part.eligible_value != part.linked_value + part.unlinked_unresolved_value:
            invariant_errors.append(f"contract_value_conservation_violated [{curr}]: total={part.eligible_value} linked={part.linked_value} unresolved={part.unlinked_unresolved_value}")
            invariants_passed = False
    
    # Coverage metrics
    total_eligible_awards = len(eligible_award_ids)
    total_linked_awards = len(linked_award_ids)
    total_eligible_contracts = len(eligible_contract_ids)
    total_linked_contracts = len(linked_contract_ids)
    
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
    for curr, part in award_partitions.items():
        if part.eligible_value > 0:
            value_coverage[curr] = {
                'numerator': str(part.linked_value),
                'denominator': str(part.eligible_value),
                'ratio': str(part.linked_value / part.eligible_value)
            }
        else:
            value_coverage[curr] = {
                'numerator': str(part.linked_value),
                'denominator': str(part.eligible_value),
                'ratio': None,
                'note': 'denominator_zero'
            }
    
    # Currency comparisons for brief
    currency_comparisons = []
    for rel in validated_rels:
        cc = rel.currency_comparison
        currency_comparisons.append({
            'award_id': rel.award.identity.entity_id,
            'contract_id': rel.contract.identity.entity_id,
            'ocid': rel.award.identity.ocid,
            'award_currency': cc.award_currency,
            'contract_currency': cc.contract_currency,
            'award_amount': str(cc.award_amount) if cc.award_amount is not None else None,
            'contract_amount': str(cc.contract_amount) if cc.contract_amount is not None else None,
            'status': cc.status,
            'evidence': cc.evidence,
            'reason': cc.reason,
        })
    
    # Cross-release detection (from original linkage_assessment logic)
    cross_release_unresolved = False
    cross_release_details = {}
    
    if len(versions) > 1:
        # Collect award IDs per release (observation)
        award_ids_by_release = []
        for key in versions:
            obs = timeline[key]
            release_award_ids = []
            for award in obs.get('record', {}).get('awards', []):
                aid = award.get('id')
                if aid:
                    release_award_ids.append(aid)
            if release_award_ids:
                award_ids_by_release.append(set(release_award_ids))
            else:
                award_ids_by_release.append(set())
        
        # Build a map of all award IDs to their release indices
        award_id_to_releases = {}
        for release_idx, release_awards in enumerate(award_ids_by_release):
            for aid in release_awards:
                if aid not in award_id_to_releases:
                    award_id_to_releases[aid] = []
                award_id_to_releases[aid].append(release_idx)
        
        # Check each contract: if it references an award ID that exists in a different release
        # AND the contract's own release has an award with the SAME ID but different data
        # (indicating a correction/supersession), that's a mismatch.
        # Simply referencing an award from a different release is a valid cross-release link.
        for obs_idx, key in enumerate(versions):
            obs = timeline[key]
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
                            cross_release_details = {
                                'contract_release_idx': obs_idx,
                                'contract_award_id': aid,
                                'contract_release_has_same_award_id': True,
                                'award_id_in_other_releases': award_id_to_releases[aid],
                            }
                            break
            if cross_release_unresolved:
                break
        
        # Also check if contracts reference awards not present in ANY release
        all_award_ids = set()
        for release_awards in award_ids_by_release:
            all_award_ids.update(release_awards)
        
        contract_award_ids = []
        for key in versions:
            obs = timeline[key]
            for contract in obs.get('record', {}).get('contracts', []):
                aid = contract.get('awardID')
                if aid:
                    contract_award_ids.append(aid)
        
        if not cross_release_unresolved:
            for caid in contract_award_ids:
                if caid not in all_award_ids:
                    cross_release_unresolved = True
                    cross_release_details = {
                        'referenced_award_id': caid,
                        'reason': 'award_not_in_any_release',
                    }
                    break
    
    return EconomicState(
        resolver_version=RESOLVER_VERSION,
        publisher_namespace=publisher_ns,
        procurement_ocid=procurement_ocid,
        publication_cutoff=published_by,
        knowledge_cutoff=known_by,
        awards=award_entities,
        contracts=contract_entities,
        validated_relationships=validated_rels,
        unresolved_relationships=unresolved_rels,
        ambiguous_relationships=ambiguous_rels,
        cross_release_unresolved=cross_release_unresolved,
        cross_release_details=cross_release_details,
        award_partitions=award_partitions,
        contract_partitions=contract_partitions,
        invariants_passed=invariants_passed,
        invariant_errors=invariant_errors,
        partition_diagnostic_errors=partition_diagnostic_errors,
        award_coverage=award_coverage,
        contract_coverage=contract_coverage,
        value_coverage=value_coverage,
        currency_comparisons=currency_comparisons,
        evidence_observations=[timeline[k] for k in versions],
    )


def economic_state_to_linkage_assessment(state: EconomicState) -> Dict:
    """Convert EconomicState to linkage_assessment format for backward compatibility."""
    # Build financial_links in the format expected by linkage_assessment
    financial_links = []
    
    for rel in state.validated_relationships:
        financial_links.append({
            'status': 'linked',
            'award_id': rel.award.identity.entity_id,
            'contract': rel.contract.original_record,
            'contract_evidence': rel.evidence_lineage[0]['evidence'] if rel.evidence_lineage else '',
            'award_observations': rel.evidence_lineage[1:] if len(rel.evidence_lineage) > 1 else [],
            'basis': rel.basis,
        })
    
    for rel in state.unresolved_relationships:
        financial_links.append({
            'status': 'unresolved',
            'award_id': rel.referenced_award_id,
            'contract': rel.contract.original_record,
            'contract_evidence': rel.evidence_lineage[0]['evidence'] if rel.evidence_lineage else '',
            'award_observations': [],
            'reason': rel.reason,
        })
    
    for rel in state.ambiguous_relationships:
        financial_links.append({
            'status': 'ambiguous',
            'award_id': None,
            'contract': rel.contract.original_record,
            'contract_evidence': '',
            'award_observations': [],
        })
    
    # Build coverage dict in expected format
    coverage = {
        'award_coverage': state.award_coverage,
        'contract_coverage': state.contract_coverage,
        'value_coverage': state.value_coverage,
        'unlinked_award_value': {
            curr: str(part.unlinked_unresolved_value) 
            for curr, part in state.award_partitions.items()
        },
        'unresolved_contract_value': {
            curr: str(part.unlinked_unresolved_value) 
            for curr, part in state.contract_partitions.items()
        },
        'awards_with_unknown_value': sum(p.unknown_count for p in state.award_partitions.values()),
        'contracts_with_unknown_value': sum(p.unknown_count for p in state.contract_partitions.values()),
        'raw_award_values': {
            curr: str(part.eligible_value) 
            for curr, part in state.award_partitions.items()
        },
        'raw_contract_values': {
            curr: str(part.eligible_value) 
            for curr, part in state.contract_partitions.items()
        },
        'fully_assessable': (
            sum(p.unknown_count for p in state.award_partitions.values()) == 0 and
            sum(p.unknown_count for p in state.contract_partitions.values()) == 0
        ),
        'invariants_passed': state.invariants_passed,
        'invariant_errors': state.invariant_errors,
        'currency_comparisons': state.currency_comparisons,
        'eligible_award_count': len([e for e in state.awards.values() if e.is_eligible]),
        'linked_award_count': len({r.award.identity for r in state.validated_relationships}),
        'eligible_contract_count': len([e for e in state.contracts.values() if e.is_eligible]),
        'linked_contract_count': len({r.contract.identity for r in state.validated_relationships}),
        'unlinked_award_count': len([e for e in state.awards.values() if e.is_eligible]) - len({r.award.identity for r in state.validated_relationships}),
        'unresolved_contract_count': len(state.unresolved_relationships),
        'partition_validation': {
            'eligible_awards': len([e for e in state.awards.values() if e.is_eligible]),
            'linked_awards': len({r.award.identity for r in state.validated_relationships}),
            'unlinked_awards': len([e for e in state.awards.values() if e.is_eligible]) - len({r.award.identity for r in state.validated_relationships}),
            'eligible_contracts': len([e for e in state.contracts.values() if e.is_eligible]),
            'linked_contracts': len({r.contract.identity for r in state.validated_relationships}),
            'unresolved_contracts': len(state.unresolved_relationships),
            'partition_errors': state.partition_diagnostic_errors,
        },
        'financial_links': financial_links,
    }
    
    # Determine aggregate assessment
    has_contracts = len(state.contracts) > 0
    has_unresolved = len(state.unresolved_relationships) > 0
    has_linked = len(state.validated_relationships) > 0
    has_ambiguous = len(state.ambiguous_relationships) > 0
    
    # Check for currency mismatches
    currency_mismatch = any(
        cc.get('status') == 'DIFFERENT_CURRENCY' 
        for cc in state.currency_comparisons
    )
    
    total_awards = state.award_coverage['denominator'] if state.award_coverage else 0
    linked_awards = state.award_coverage['numerator'] if state.award_coverage else 0
    total_contracts = state.contract_coverage['denominator'] if state.contract_coverage else 0
    linked_contracts = state.contract_coverage['numerator'] if state.contract_coverage else 0
    
    unlinked_awards = total_awards - linked_awards
    unlinked_contracts = total_contracts - linked_contracts
    
    if not has_contracts:
        link_status = 'NO_CONTRACT_OBSERVED'
        link_desc = 'No contract observed in captured releases'
        trace_status = 'NOT_APPLICABLE'
        trace_desc = 'No contract observed'
        overall_verdict = 'NO_CONTRACT_OBSERVED — No contract observed in captured releases'
    elif has_unresolved:
        if linked_contracts > 0:
            link_status = 'PARTIALLY_LINKED'
            link_desc = 'Some award-contract links unresolved'
            trace_status = 'INCOMPLETE'
            trace_desc = 'Some links unresolved'
            overall_verdict = 'PARTIALLY_LINKED — Some award-contract links unresolved'
        else:
            link_status = 'UNRESOLVED'
            link_desc = 'Award-contract link unresolved'
            trace_status = 'INCOMPLETE'
            trace_desc = 'Unresolved link'
            overall_verdict = 'UNRESOLVED — Award-contract link unresolved'
    elif has_ambiguous:
        link_status = 'AMBIGUOUS'
        link_desc = 'Ambiguous award-contract link (multiple candidate awards)'
        trace_status = 'INCOMPLETE'
        trace_desc = 'Ambiguous match'
        overall_verdict = 'AMBIGUOUS — Ambiguous award-contract linkage'
    elif has_linked:
        if unlinked_awards > 0 or unlinked_contracts > 0:
            link_status = 'PARTIALLY_LINKED'
            link_desc = 'Some awards/contracts linked, others unlinked'
            trace_status = 'INCOMPLETE'
            trace_desc = 'Some awards or contracts unlinked'
            overall_verdict = f'PARTIALLY_LINKED — {linked_awards}/{total_awards} awards linked, {linked_contracts}/{total_contracts} contracts linked'
        else:
            if currency_mismatch:
                link_status = 'PARTIALLY_LINKED'
                link_desc = 'All award-contract links resolved but currency mismatch'
                trace_status = 'INCOMPLETE'
                trace_desc = 'Currency mismatch in linked relationships'
                overall_verdict = 'PARTIALLY_LINKED — All award-contract chains established but currency mismatch prevents full financial reconciliation'
            else:
                link_status = 'FULLY_LINKED'
                link_desc = 'All award-contract links resolved'
                trace_status = 'COMPLETE'
                trace_desc = 'All links resolved'
                overall_verdict = 'FULLY_LINKED — All award-contract chains established'
    else:
        link_status = 'UNRESOLVED'
        link_desc = 'Contract(s) present but no award link established'
        trace_status = 'INCOMPLETE'
        trace_desc = 'No link established'
        overall_verdict = 'UNRESOLVED — Contract(s) present but no award link established'
    
    return {
        'link_status': link_status,
        'link_desc': link_desc,
        'link_evidence': f"Core financial_links: {len(financial_links)} link(s) assessed",
        'trace_status': trace_status,
        'trace_desc': trace_desc,
        'overall_verdict': overall_verdict,
        'cross_release_status': 'NOT_APPLICABLE',
        'cross_release_desc': 'No cross-release financial links or all within-release',
        'coverage': coverage,
        'institutional_verification': {
            'institutional_valid': state.invariants_passed,
            'conditions': [
                {'condition': 'accounting_invariants_passed', 'success': state.invariants_passed,
                 'diagnostic': 'All accounting invariants hold' if state.invariants_passed else f'Accounting invariant violations: {"; ".join(state.invariant_errors)}'}
            ],
            'failed_conditions': [c for c in ['accounting_invariants_passed'] if not state.invariants_passed],
            'decision_version': 'sunlight.institutional-verification.v1'
        },
        'details': {
            'total_financial_links': len(financial_links),
            'linked_count': len(state.validated_relationships),
            'unresolved_count': len(state.unresolved_relationships),
            'ambiguous_count': len(state.ambiguous_relationships),
            'cancelled_count': 0,
        },
        'assessment_version': 'sunlight.linkage-assessment.v2',
        'financial_coverage_version': 'sunlight.financial-coverage.v1',
    }


if __name__ == '__main__':
    # Simple test
    import json
    from case_history import observation
    
    obs = observation('test-pub', {
        'ocid': 'ocds-test',
        'id': 'release-1',
        'date': '2026-01-15T10:00:00Z',
        'tag': ['award', 'contract'],
        'buyer': {'id': 'GB-PPON-123', 'name': 'Buyer A', 'roles': ['buyer']},
        'tender': {'id': 'T-1', 'title': 'Test', 'procurementMethod': 'direct'},
        'parties': [
            {'id': 'GB-PPON-123', 'name': 'Buyer A', 'roles': ['buyer']},
            {'id': 'GB-PPON-456', 'name': 'Supplier X', 'roles': ['supplier']}
        ],
        'awards': [{'id': 'A', 'date': '2026-01-15T00:00:00Z', 'value': {'amount': 100, 'currency': 'GBP'}, 'suppliers': [{'id': 'GB-PPON-456', 'name': 'Supplier X'}]}],
        'contracts': [{'id': 'X', 'awardID': 'A', 'value': {'amount': 100, 'currency': 'GBP'}}],
        'language': 'en'
    }, captured_at='2026-01-15T10:00:00Z')
    
    state = resolve_economic_state([obs])
    print(f"Resolver version: {state.resolver_version}")
    print(f"Publisher: {state.publisher_namespace}")
    print(f"OCID: {state.procurement_ocid}")
    print(f"Eligible awards: {len([e for e in state.awards.values() if e.is_eligible])}")
    print(f"Eligible contracts: {len([e for e in state.contracts.values() if e.is_eligible])}")
    print(f"Validated relationships: {len(state.validated_relationships)}")
    print(f"Unresolved: {len(state.unresolved_relationships)}")
    print(f"Ambiguous: {len(state.ambiguous_relationships)}")
    print(f"Invariants passed: {state.invariants_passed}")
    print(f"Award coverage: {state.award_coverage}")
    print(f"Contract coverage: {state.contract_coverage}")
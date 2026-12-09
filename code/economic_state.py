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
from decimal import Decimal, localcontext
from typing import Any, Dict, List, Optional, Set, Tuple
from collections import defaultdict

# Import shared utilities
from monetary import (
    normalize_monetary,
    compare_currencies,
    CurrencyComparison,
    MonetaryStatus,
    NormalizedMonetary,
)
from evidence_reference import evidence_order, select_evidence
from financial_observation import (
    DISPLAY_RATIO, EXACT_MONEY, current_financial_terms, economic_terms, eligible_status, inventory,
    normalize_source_monetary, publication_order, reconcile, simultaneous_conflicts,
)
from watch_identity import digest
from award_finance import release_finance


LEGACY_RESOLVER_VERSION = 'sunlight.economic-state.v1'
ARCHIVED_RESOLVER_VERSION = 'sunlight.economic-state.v2'
RESOLVER_VERSION = 'sunlight.economic-state.v3'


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
    evidence_path: str = ''
    term_evidence: Dict = field(default_factory=dict)
    historical: bool = False
    
    @property
    def is_eligible(self) -> bool:
        """Whether this entity participates in the eligible population."""
        return eligible_status(self.status, historical=self.historical)
    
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
    
    observation_inventory: Dict = field(default_factory=lambda: inventory({}, []))

    # Current economic entities
    awards: Dict[EconomicIdentity, EconomicEntity] = field(default_factory=dict)
    contracts: Dict[EconomicIdentity, EconomicEntity] = field(default_factory=dict)
    identity_conflicts: Dict[EconomicIdentity, List[EconomicEntity]] = field(default_factory=dict)
    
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


def _economic_terms(row, status_field, value_field):
    value = row.get(value_field)
    money = value if isinstance(value, NormalizedMonetary) else normalize_monetary(value)
    return economic_terms(row.get(status_field), money, row.get('award_reference'))


def _deduplicate_entities(
    entities: List[Dict],
    key_func,
    evidence_date_field: str = 'evidence_date',
    status_field: str = 'status',
    value_field: str = 'value',
    *,
    legacy: bool = False,
    historical: bool = False,
) -> Tuple[List[Dict], List[Dict]]:
    """Classify each identity once, keeping the source rows of conflicting terms."""
    groups = defaultdict(list)
    for row in entities:
        groups[key_func(row)].append(row)

    unique, ambiguous = [], []
    for (ocid, identifier), group in groups.items():
        by_observation = defaultdict(list)
        for row in group:
            evidence = row.get('evidence', '')
            key = evidence if legacy else row.get('evidence_digest', evidence)
            by_observation[key].append(row)

        candidates = []
        for rows in by_observation.values():
            if len(rows) < 2:
                continue
            first_terms = _economic_terms(rows[0], status_field, value_field)
            if legacy or any(_economic_terms(row, status_field, value_field) != first_terms
                             for row in rows[1:]):
                candidates.extend(rows)

        if not (legacy or historical):
            tied = set(simultaneous_conflicts(
                (index, row['evidence_digest'], row.get(evidence_date_field), row['original_record'])
                for index, row in enumerate(group)
            ))
            existing = {id(row) for row in candidates}
            candidates.extend(row for index, row in enumerate(group)
                              if index in tied and id(row) not in existing)

        if candidates:
            ambiguous.append({'ocid': ocid, 'id': identifier, 'candidates': candidates})
            # The previous verifier needs the original accounting projection
            # to check a historical receipt. Current resolution has no winner.
            if not legacy:
                continue

        if not legacy:
            # Resolve monetary terms by publication instant. Preserve the
            # latest explicit status when a later row only changes the value.
            def publication(row):
                return publication_order(row.get(evidence_date_field), row['evidence'], row['evidence_digest'])

            latest = max(by_observation.values(), key=lambda rows: publication(rows[0]))
            base = max(latest, key=lambda row: (
                row['explicit_status'], len(str(row.get(value_field, '')))
            ))
            status_row = max((row for row in group if row['explicit_status']),
                             key=publication, default=None)
            if status_row is not None:
                base = dict(base, **{status_field: status_row[status_field], 'explicit_status': True})
            unique.append(base)
            continue

        # Reproduce the previous publication and status ordering for archive verification.
        latest = max(by_observation.values(), key=lambda rows: (
            rows[0].get(evidence_date_field) or '', rows[0].get('evidence', '')
        ))
        base = max(latest, key=lambda row: (
            row.get('explicit_status', False),
            row.get(evidence_date_field, ''),
            len(str(row.get(value_field, ''))),
            len(str(row.get('path', '')))
        ))
        status, explicit = base[status_field], base['explicit_status']
        for rows in by_observation.values():
            for row in rows:
                if row.get('explicit_status', False):
                    explicit = True
                    if row[status_field] != 'cancelled' and status == 'cancelled':
                        status = row[status_field]
                    elif status not in ('cancelled', 'superseded'):
                        status = row[status_field]
        unique.append(dict(base, **{status_field: status, 'explicit_status': explicit}))

    return unique, ambiguous


def _entity_value(value, *, legacy, historical):
    if legacy:
        return normalize_monetary(value) if value else None
    return normalize_source_monetary(value, historical=historical) if value is not None else None


def _compare_entity_currencies(award, contract):
    if any(entity.value and entity.value.status == MonetaryStatus.INVALID_CURRENCY
           for entity in (award, contract)):
        return CurrencyComparison(
            award_currency=award.value.currency if award.value else None,
            contract_currency=contract.value.currency if contract.value else None,
            status='UNKNOWN_CURRENCY',
            award_amount=award.value.amount if award.value else None,
            contract_amount=contract.value.amount if contract.value else None,
            evidence='Published currency is not a nonblank string',
            reason='One or more monetary values lack a usable currency',
        )
    def published_value(entity):
        if not entity.term_evidence:
            return entity.original_record.get('value')
        if entity.value:
            return {'amount': entity.value.original_amount, 'currency': entity.value.original_currency}
        return None

    return compare_currencies(published_value(award), published_value(contract), 'linked')


def _economic_entity(row, entity_type, *, financial_terms=None, historical=False):
    value, _, lineage = (row['value'], None, {}) if financial_terms is None else financial_terms
    return EconomicEntity(
        identity=EconomicIdentity(row['ocid'], row[f'{entity_type}_id'], entity_type),
        status=row['status'],
        value=value,
        evidence_date=row['evidence_date'],
        evidence_digest=row['evidence_digest'],
        explicit_status=row['explicit_status'],
        original_record=row['original_record'],
        evidence_path=row[f'{entity_type}_path'],
        term_evidence=lineage,
        historical=historical,
    )


def resolve_economic_state(
    observations: List[Dict],
    *,
    published_by: Optional[str] = None,
    known_by: Optional[str] = None,
    legacy: bool = False,
    historical: bool = False,
) -> EconomicState:
    """
    Resolve the authoritative economic state from evidence observations.
    
    Args:
        observations: List of observation dicts with 'record' and 'reference'
        published_by: Publication cutoff (evidence published_at must be <= this)
        known_by: Knowledge cutoff (evidence captured_at must be <= this)
        legacy: Reproduce the prior assessment only for checking a historical receipt.
        
    Returns:
        EconomicState with complete authoritative resolution
    """
    with localcontext(DISPLAY_RATIO if legacy or historical else EXACT_MONEY):
        return _resolve_selected_state(observations, published_by, known_by, legacy, historical)


def _resolve_selected_state(observations, published_by, known_by, legacy, historical):
    scope, timeline = select_evidence(
        observations, published_by=published_by, known_by=known_by,
        select_recaptures=not (legacy or historical),
    )
    versions = sorted(timeline, key=lambda key: evidence_order(timeline[key], key))
    resolver_version = (
        LEGACY_RESOLVER_VERSION if legacy else ARCHIVED_RESOLVER_VERSION if historical else RESOLVER_VERSION
    )
    
    if not versions:
        return EconomicState(
            resolver_version=resolver_version,
            publisher_namespace=scope[0] if scope else '',
            procurement_ocid=scope[1] if scope else '',
            publication_cutoff=published_by,
            knowledge_cutoff=known_by,
            observation_inventory=inventory({}, [], legacy=legacy, historical=historical),
        )
    
    publisher_ns = scope[0] if scope else ''
    procurement_ocid = scope[1] if scope else ''
    
    source_inventory = inventory(timeline, versions, legacy=legacy, historical=historical)
    # Only declared economic identities enter the resolver.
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
        for i, award in enumerate(record.get('awards') or []):
            if not isinstance(award, dict):
                continue
            aid = award.get('id')
            if not (isinstance(aid, str) and aid.strip()):
                continue
            explicit_status = 'status' in award
            status = award.get('status', 'active')
            value_obj = award.get('value')
            norm_value = _entity_value(value_obj, legacy=legacy, historical=historical)
            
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
        for i, contract in enumerate(record.get('contracts') or []):
            if not isinstance(contract, dict):
                continue
            cid = contract.get('id')
            explicit_status = 'status' in contract
            status = contract.get('status', 'active')
            value_obj = contract.get('value')
            norm_value = _entity_value(value_obj, legacy=legacy, historical=historical)
            award_ref = contract.get('awardID')
            
            if not isinstance(cid, str) or not cid.strip():
                continue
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
            })

    # Classify before eligibility or linkage. Contradictory rows remain
    # evidence occurrences but only resolved identities enter current accounting.
    options = {'legacy': True} if legacy else {'historical': True} if historical else {}
    unique_awards, ambiguous_awards = _deduplicate_entities(all_awards, _award_key, **options)
    unique_contracts, ambiguous_contracts = _deduplicate_entities(all_contracts, _contract_key, **options)
    conflicts = {}
    partition_diagnostic_errors = []
    for entity_type, results in (('award', ambiguous_awards), ('contract', ambiguous_contracts)):
        for result in results:
            identity = EconomicIdentity(result['ocid'], result['id'], entity_type)
            candidates = [_economic_entity(row, entity_type, historical=legacy or historical)
                          for row in result['candidates']]
            conflicts[identity] = candidates
            if legacy:
                partition_diagnostic_errors.extend(
                    f"{entity_type}_id_conflict_in_same_release: duplicate_key_in_same_observation: {row['evidence']}"
                    for row in result['candidates']
                )
            else:
                partition_diagnostic_errors.append(
                    f'{entity_type}_id_conflict_in_same_release: {identity.entity_id}'
                )

    def compile_terms(rows, key, entity_type):
        grouped = defaultdict(list)
        if legacy or historical:
            return {}
        for row in sorted(rows, key=lambda item: publication_order(
            item['evidence_date'], item['evidence'], item['evidence_digest']
        )):
            location = row['evidence_digest'], row[f'{entity_type}_path']
            grouped[key(row)].append((location, row['original_record']))
        return {identity: current_financial_terms(items) for identity, items in grouped.items()}

    award_terms = compile_terms(all_awards, _award_key, 'award')
    contract_terms = compile_terms(all_contracts, _contract_key, 'contract')
    award_entities = {}
    for row in unique_awards:
        if row.get('is_eligible', eligible_status(row['status'], historical=legacy or historical)):
            entity = _economic_entity(row, 'award', financial_terms=award_terms.get(_award_key(row)),
                                      historical=legacy or historical)
            award_entities[entity.identity] = entity

    contract_entities = {}
    for row in unique_contracts:
        if eligible_status(row['status'], historical=legacy or historical):
            entity = _economic_entity(row, 'contract', financial_terms=contract_terms.get(_contract_key(row)),
                                      historical=legacy or historical)
            contract_entities[entity.identity] = entity

    cancelled_awards = {_award_key(row) for row in all_awards if row['status'] == 'cancelled'}
    known_awards = {_award_key(row) for row in unique_awards}
    validated_rels, unresolved_rels, ambiguous_rels = [], [], []
    for row in unique_contracts:
        contract = contract_entities.get(EconomicIdentity(row['ocid'], row['contract_id'], 'contract'))
        if contract is None:
            continue
        terms = contract_terms.get(_contract_key(row))
        aid = terms[1] if terms is not None else row['award_reference']
        contract_lineage = {'evidence': row['evidence'] if legacy else contract.evidence_digest,
                            'path': contract.evidence_path}
        if terms is not None:
            contract_lineage = contract.term_evidence.get('award_reference', contract_lineage)
        if not isinstance(aid, str) or not aid.strip():
            unresolved_rels.append(UnresolvedRelationship(
                contract=contract,
                referenced_award_id='',
                reason='missing_award_reference',
                evidence_lineage=[contract_lineage],
            ))
            continue

        award_identity = EconomicIdentity(row['ocid'], aid, 'award')
        if award_identity in conflicts:
            candidates = conflicts[award_identity]
            if legacy:
                candidates = [_economic_entity(award, 'award', historical=True) for award in all_awards
                              if _award_key(award) == (row['ocid'], aid)]
            ambiguous_rels.append(AmbiguousRelationship(
                contract=contract,
                candidate_awards=candidates,
                reason='award_id_conflict_in_same_release',
            ))
            continue

        award = award_entities.get(award_identity)
        if award is None:
            reason = 'award_absent'
            if (row['ocid'], aid) in cancelled_awards:
                reason = 'award_cancelled'
            elif not (legacy or historical) and (row['ocid'], aid) in known_awards:
                reason = 'award_not_eligible'
            unresolved_rels.append(UnresolvedRelationship(
                contract=contract,
                referenced_award_id=aid,
                reason=reason,
                evidence_lineage=[contract_lineage],
            ))
            continue

        if award.is_eligible and contract.is_eligible:
            validated_rels.append(FinancialRelationship(
                award=award,
                contract=contract,
                currency_comparison=_compare_entity_currencies(award, contract),
                basis='published_award_reference',
                evidence_lineage=[
                    contract_lineage,
                    {'evidence': award.evidence_digest,
                     'path': award.identity.entity_id if legacy else award.evidence_path},
                ],
            ))

    linked_award_ids = {r.award.identity for r in validated_rels}
    linked_contract_ids = {r.contract.identity for r in validated_rels}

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
            if entity.identity in linked_award_ids:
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
            if entity.identity in linked_contract_ids:
                part['linked_value'] += entity.value.amount
            else:
                part['unlinked_unresolved_value'] += entity.value.amount
        else:
            # Unknown monetary value - track separately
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
    invariant_errors = reconcile(source_inventory, 'awards', unique_awards, award_entities, timeline,
                                 () if legacy else ambiguous_awards, legacy=legacy, historical=historical)
    invariant_errors += reconcile(source_inventory, 'contracts', unique_contracts, contract_entities, timeline,
                                  () if legacy else ambiguous_contracts, legacy=legacy, historical=historical)
    if not legacy and any(digest(item) != key for key, item in timeline.items()):
        invariant_errors.append('Selected evidence changed during financial resolution')
    invariants_passed = not invariant_errors
    
    # Partition invariants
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
    
    ratios = DISPLAY_RATIO.copy()
    award_coverage = None
    if total_eligible_awards > 0:
        award_coverage = {
            'numerator': total_linked_awards,
            'denominator': total_eligible_awards,
            'ratio': str(ratios.divide(total_linked_awards, total_eligible_awards))
        }
    
    contract_coverage = None
    if total_eligible_contracts > 0:
        contract_coverage = {
            'numerator': total_linked_contracts,
            'denominator': total_eligible_contracts,
            'ratio': str(ratios.divide(total_linked_contracts, total_eligible_contracts))
        }
    
    # Value coverage per currency
    value_coverage = {}
    signed_award_currencies = {
        entity.value.currency for entity in award_entities.values()
        if entity.has_known_value and entity.value.is_negative()
    } if not legacy else set()
    for curr, part in award_partitions.items():
        value = {'numerator': str(part.linked_value), 'denominator': str(part.eligible_value), 'ratio': None}
        if curr in signed_award_currencies:
            value['note'] = 'signed_values'
        elif part.eligible_value > 0:
            value['ratio'] = str(ratios.divide(part.linked_value, part.eligible_value))
        else:
            value['note'] = 'denominator_zero'
        value_coverage[curr] = value
    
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
    
    if not legacy and len(versions) > 1:
        absent = next((rel for rel in unresolved_rels if rel.reason == 'award_absent'), None)
        if absent is not None:
            cross_release_unresolved = True
            cross_release_details = {
                'referenced_award_id': absent.referenced_award_id,
                'reason': 'award_not_in_any_release',
            }
    elif legacy and len(versions) > 1:
        # Collect award IDs per release (observation)
        award_ids_by_release = []
        for key in versions:
            obs = timeline[key]
            release_award_ids = []
            for award in (obs.get('record', {}).get('awards') or []):
                aid = award.get('id') if isinstance(award, dict) else None
                if isinstance(aid, str) and aid:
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
            for contract in (obs.get('record', {}).get('contracts') or []):
                aid = contract.get('awardID') if isinstance(contract, dict) else None
                if isinstance(aid, str) and aid and aid in award_id_to_releases:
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
            for contract in (obs.get('record', {}).get('contracts') or []):
                aid = contract.get('awardID') if isinstance(contract, dict) else None
                if isinstance(aid, str) and aid:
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
        resolver_version=resolver_version,
        publisher_namespace=publisher_ns,
        procurement_ocid=procurement_ocid,
        publication_cutoff=published_by,
        knowledge_cutoff=known_by,
        observation_inventory=source_inventory,
        awards=award_entities,
        contracts=contract_entities,
        identity_conflicts={} if legacy else conflicts,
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
            **({'contract_term_evidence': rel.contract.term_evidence, 'award_term_evidence': rel.award.term_evidence}
               if state.resolver_version == RESOLVER_VERSION else {}),
        })
    
    for rel in state.unresolved_relationships:
        financial_links.append({
            'status': 'unresolved',
            'award_id': rel.referenced_award_id,
            'contract': rel.contract.original_record,
            'contract_evidence': rel.evidence_lineage[0]['evidence'] if rel.evidence_lineage else '',
            'award_observations': [],
            'reason': rel.reason,
            **({'contract_term_evidence': rel.contract.term_evidence}
               if state.resolver_version == RESOLVER_VERSION else {}),
        })
    
    for rel in state.ambiguous_relationships:
        legacy = state.resolver_version == LEGACY_RESOLVER_VERSION
        financial_links.append({
            'status': 'ambiguous',
            'award_id': None,
            'contract': rel.contract.original_record,
            'contract_evidence': '' if legacy else rel.contract.evidence_digest,
            'award_observations': [] if legacy else [
                {'evidence': candidate.evidence_digest, 'path': candidate.evidence_path}
                for candidate in rel.candidate_awards
            ],
        })
    
    observations = state.observation_inventory
    missing_ids = any(observations[group]['unidentified_count'] for group in ('awards', 'contracts'))
    # Build coverage dict in expected format
    coverage = {
        'observations': observations,
        'award_coverage': state.award_coverage,
        'contract_coverage': state.contract_coverage,
        'value_coverage': state.value_coverage,
        'unlinked_award_value': {
            curr: str(part.unlinked_unresolved_value) 
            for curr, part in state.award_partitions.items()
            if curr != 'UNKNOWN' or state.resolver_version != RESOLVER_VERSION
        },
        'unresolved_contract_value': {
            curr: str(part.unlinked_unresolved_value) 
            for curr, part in state.contract_partitions.items()
            if curr != 'UNKNOWN' or state.resolver_version != RESOLVER_VERSION
        },
        'awards_with_unknown_value': sum(p.unknown_count for p in state.award_partitions.values()),
        'contracts_with_unknown_value': sum(p.unknown_count for p in state.contract_partitions.values()),
        'raw_award_values': {
            curr: str(part.eligible_value) 
            for curr, part in state.award_partitions.items()
            if curr != 'UNKNOWN' or state.resolver_version != RESOLVER_VERSION
        },
        'raw_contract_values': {
            curr: str(part.eligible_value) 
            for curr, part in state.contract_partitions.items()
            if curr != 'UNKNOWN' or state.resolver_version != RESOLVER_VERSION
        },
        'fully_assessable': (
            bool(state.evidence_observations) and not missing_ids and not state.identity_conflicts and
            state.invariants_passed and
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
    
    if state.identity_conflicts:
        conflicts = {'awards': [], 'contracts': []}
        for identity, candidates in sorted(state.identity_conflicts.items(),
                                           key=lambda item: (item[0].entity_type, item[0].entity_id)):
            conflicts[f'{identity.entity_type}s'].append({
                'id': identity.entity_id,
                'candidates': [{
                    'evidence': row.evidence_digest,
                    'path': row.evidence_path,
                    'amount': str(row.value.amount) if row.value and row.value.amount is not None else None,
                    'currency': row.value.currency if row.value else None,
                    'status': row.status,
                    **({'award_reference': row.original_record.get('awardID')}
                       if identity.entity_type == 'contract' else {}),
                } for row in candidates],
            })
        coverage['identity_conflicts'] = conflicts

    # Determine aggregate assessment
    has_contracts = len(state.contracts) > 0
    has_unresolved = len(state.unresolved_relationships) > 0
    has_linked = len(state.validated_relationships) > 0
    has_ambiguous = len(state.ambiguous_relationships) > 0
    
    unknown_linked_values = (
        state.resolver_version != LEGACY_RESOLVER_VERSION and
        any(cc['status'] in ('UNKNOWN_CURRENCY', 'NOT_COMPARABLE') for cc in state.currency_comparisons)
    )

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
    
    if not state.invariants_passed or missing_ids:
        link_status = 'PARTIALLY_LINKED' if has_linked and state.invariants_passed else 'UNRESOLVED'
        link_desc = 'Unidentified financial observations' if state.invariants_passed else 'Accounting integrity failure'
        trace_status = 'INCOMPLETE'
        trace_desc = link_desc
        overall_verdict = f'{link_status} — {link_desc}'
    elif state.identity_conflicts:
        link_status = 'AMBIGUOUS'
        link_desc = 'Ambiguous economic identity with conflicting financial observations'
        trace_status = 'INCOMPLETE'
        trace_desc = 'One or more economic identities have conflicting source values'
        overall_verdict = f'{link_status} — {link_desc}'
    elif (not has_contracts and state.resolver_version != LEGACY_RESOLVER_VERSION
          and observations['contracts']['occurrences']):
        link_status = 'NO_ELIGIBLE_CONTRACTS'
        link_desc = 'The selected releases record contracts with no eligible current obligation'
        trace_status = 'NOT_APPLICABLE'
        trace_desc = 'No eligible current contract to link'
        overall_verdict = f'{link_status} — {link_desc}'
    elif not has_contracts:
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
                link_status = 'FULLY_LINKED'
                link_desc = 'All award-contract links resolved but currency mismatch'
                trace_status = 'INCOMPLETE'
                trace_desc = 'Currency mismatch in linked relationships'
                overall_verdict = 'FULLY_LINKED — All award-contract chains established but currency mismatch prevents full financial reconciliation'
            elif unknown_linked_values:
                link_status = 'FULLY_LINKED'
                link_desc = 'All award-contract links resolved'
                trace_status = 'INCOMPLETE'
                trace_desc = 'Monetary values unknown for one or more linked award or contract records'
                overall_verdict = f'{link_status} — {trace_desc}'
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
        'details': {
            'total_financial_links': len(financial_links),
            'linked_count': len(state.validated_relationships),
            'unresolved_count': len(state.unresolved_relationships),
            'ambiguous_count': len(state.ambiguous_relationships),
            'cancelled_count': 0,
        },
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

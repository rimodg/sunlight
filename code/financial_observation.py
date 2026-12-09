"""Account for selected evidence before economic deduplication or eligibility."""
from collections import Counter, defaultdict
from dataclasses import replace
from decimal import Context, Decimal, Inexact
import re

from monetary import MonetaryStatus, normalize_monetary
from watch_journal import utc


class PopulationError(ValueError):
    """Source identities and processing output cannot be reconciled."""


MAX_AMOUNT_POSITION = 256
# Bounded source amounts occupy at most 513 positions. Twenty extra
# integer places cover carries even for more rows than a list can hold.
EXACT_MONEY = Context(prec=2 * MAX_AMOUNT_POSITION + 21, traps=[Inexact])
DISPLAY_RATIO = Context(prec=50)


def eligible_status(status, *, historical=False):
    if historical:
        return status not in ('cancelled', 'superseded')
    return status == 'active'


def normalize_source_monetary(value, *, historical=False):
    money = normalize_monetary(value)
    currency = money.currency
    if historical:
        invalid = currency is not None and (not isinstance(currency, str) or not currency.strip())
    else:
        amount = money.amount
        if amount is not None and (
            abs(amount.adjusted()) > MAX_AMOUNT_POSITION or
            abs(amount.as_tuple().exponent) > MAX_AMOUNT_POSITION
        ):
            raise PopulationError("Published monetary amount exceeds the supported decimal range")
        invalid = currency is not None and (
            not isinstance(currency, str) or re.fullmatch(r"[A-Z]{3}", currency) is None
        )
    if invalid:
        return replace(money, currency=None, status=MonetaryStatus.INVALID_CURRENCY)
    return money


def economic_terms(status, money, reference):
    amount = money.amount if money.amount is not None else money.original_amount
    if not isinstance(reference, str) or not reference.strip():
        reference = None
    return status, amount, money.currency, money.status, reference


def financial_updates(raw):
    """Yield explicit changes. A missing key leaves the previous field intact."""
    for field in ('status', 'awardID'):
        if field in raw:
            yield field, raw[field], f'/{field}'
    if 'value' not in raw:
        return
    value = raw['value']
    if not isinstance(value, dict):
        for field in ('amount', 'currency'):
            yield field, None, '/value'
        return
    for field in ('amount', 'currency'):
        if field in value:
            yield field, value[field], f'/value/{field}'


def current_financial_terms(entries):
    """Resolve explicit financial fields from publications ordered oldest first."""
    terms = {}
    lineage = {}
    for (evidence, path), raw in entries:
        for name, value, suffix in financial_updates(raw):
            terms[name] = value
            lineage['award_reference' if name == 'awardID' else name] = {
                'evidence': evidence, 'path': path + suffix,
            }
    money = {key: terms[key] for key in ('amount', 'currency') if key in terms}
    return normalize_source_monetary(money) if money else None, terms.get('awardID'), lineage


def simultaneous_conflicts(entries):
    """Find contradictory explicit changes in distinct retained releases."""
    by_instant = defaultdict(list)
    for item, evidence, published_at, raw in entries:
        by_instant[publication_order(published_at, '', '')[0]].append((item, evidence, raw))
    conflicts = {}
    for sources in by_instant.values():
        if len({evidence for _, evidence, _ in sources}) < 2:
            continue
        by_field = defaultdict(list)
        for item, _, raw in sources:
            for field, value, _ in financial_updates(raw):
                if field == 'amount':
                    money = normalize_monetary({'amount': value, 'currency': 'GBP'})
                    value = money.amount if money.amount is not None else value
                by_field[field].append((item, value))
        for updates in by_field.values():
            if any(value != updates[0][1] for _, value in updates[1:]):
                for item, _ in updates:
                    conflicts[item] = None
    return conflicts


def publication_order(published_at, release_id, evidence):
    """Order selected publications by instant with deterministic identity ties."""
    return utc(published_at) if published_at else "", release_id, evidence


def _source_rows(timeline, versions, group):
    for evidence in versions:
        record = timeline[evidence]["record"]
        entries = record.get(group)
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise ValueError(f"Expected {group} array")
        for index, entry in enumerate(entries):
            yield (evidence, f"/{group}/{index}"), record["ocid"], entry


def _occurrence(locator, raw, money):
    evidence, path = locator
    entry = raw if isinstance(raw, dict) else {}
    identifier = entry.get("id")
    if not isinstance(identifier, str) or not identifier.strip():
        identifier = None
    currency = money.currency
    if not isinstance(currency, str) or not currency.strip():
        currency = None

    return {
        "evidence": evidence,
        "path": path,
        "id": identifier,
        "currency": currency,
        "amount": str(money.amount) if money.amount is not None else None,
        "status": money.status,
        "malformed": not isinstance(raw, dict),
    }


def _totals(rows, group, *, historical=False):
    arithmetic = Context(prec=50) if historical else EXACT_MONEY.copy()
    totals = defaultdict(lambda: [Decimal(0), Decimal(0), Decimal(0)])
    incomplete = False
    for row in rows:
        if row["amount"] is None or row["currency"] is None:
            incomplete = True
            continue
        amount = Decimal(row["amount"])
        if amount < 0:
            incomplete = True
        currency_amounts = totals[row["currency"]]
        currency_amounts[0] = arithmetic.add(currency_amounts[0], amount)
        bucket = 1 if row["id"] is not None else 2
        currency_amounts[bucket] = arithmetic.add(currency_amounts[bucket], amount)

    result = {}
    for currency, (gross, identified, unidentified) in sorted(totals.items()):
        if gross != arithmetic.add(identified, unidentified):
            raise PopulationError(f"{group} observation population does not balance")
        result[currency] = {
            "gross": str(gross),
            "identified": str(identified),
            "unidentified": str(unidentified),
            "ratio": str(DISPLAY_RATIO.copy().divide(identified, gross)) if not incomplete and gross > 0 else None,
        }
    return result


def inventory(timeline, versions, *, legacy=False, historical=False):
    version = 1 if legacy else 2 if historical else 3
    result = {"schema": f"sunlight.observation-inventory.v{version}"}
    for group in ("awards", "contracts"):
        rows = [
            _occurrence(locator, raw, _normalize(raw, legacy, historical))
            for locator, _, raw in _source_rows(timeline, versions, group)
        ]
        result[group] = {
            "occurrences": rows,
            "currencies": _totals(rows, group, historical=legacy or historical),
            "unidentified_count": sum(row["id"] is None for row in rows),
        }
    return result


def _normalize(raw, legacy, historical):
    value = raw.get("value") if isinstance(raw, dict) else None
    return normalize_monetary(value) if legacy else normalize_source_monetary(value, historical=historical)


def reconcile(view, group, resolved, eligible, timeline, conflicts=(), *, legacy=False, historical=False):
    """Bind each resolved or conflicting outcome to its retained source row."""
    rows = view[group]["occurrences"]
    entity_type = group[:-1]
    id_field = f"{entity_type}_id"
    path_field = f"{entity_type}_path"
    errors = []
    sources = {}
    expected_occurrences = {}
    identities_by_path = {}
    latest_evidence = {}
    explicit_statuses = {}
    source_groups = defaultdict(list)
    identity_sources = defaultdict(list)
    if legacy:
        versions = timeline
    else:
        versions = sorted(timeline, key=lambda key: publication_order(
            timeline[key]["reference"]["published_at"], timeline[key]["reference"]["identifier"], key,
        ))
    for locator, ocid, raw in _source_rows(timeline, versions, group):
        value = raw.get("value") if isinstance(raw, dict) else None
        money = _normalize(raw, legacy, historical)
        occurrence = _occurrence(locator, raw, money)
        expected_occurrences[locator] = occurrence
        if occurrence["id"] is not None:
            identity = (ocid, occurrence["id"])
            identities_by_path[locator] = identity
            sources[locator] = (raw, money if value is not None else None)
            source_groups[identity, locator[0]].append(locator)
            identity_sources[identity].append((locator, raw))
            latest_evidence[identity] = locator[0]
            if "status" in raw:
                explicit_statuses[identity] = raw["status"]

    observed = {(row["evidence"], row["path"]): row for row in rows}
    if legacy:
        inventory_mismatch = (
            {key: row["id"] for key, row in observed.items()} !=
            {key: row["id"] for key, row in expected_occurrences.items()}
        )
    else:
        inventory_mismatch = (
            observed != expected_occurrences or
            view[group]["currencies"] != _totals(rows, group, historical=historical) or
            view[group]["unidentified_count"] != sum(row["id"] is None for row in rows)
        )
    if inventory_mismatch or len(expected_occurrences) != len(rows):
        errors.append(f"{group} population mismatch at source inventory")

    resolved_counts = Counter((row["ocid"], row[id_field]) for row in resolved)
    conflict_counts = Counter((row["ocid"], row["id"]) for row in conflicts)
    if resolved_counts + conflict_counts != Counter(set(identities_by_path.values())):
        errors.append(f"{group} population mismatch after identity resolution")

    def location(row):
        return row.get("evidence_digest"), row.get(path_field)

    if not (legacy or historical):
        expected_conflicts = defaultdict(Counter)
        by_identity = defaultdict(list)
        for (identity, _), locations in source_groups.items():
            for locator in locations:
                record = sources[locator][0]
                ref = timeline[locator[0]]['reference']
                by_identity[identity].append((locator, locator[0], ref['published_at'], record))
            if len(locations) < 2:
                continue
            signatures = []
            for locator in locations:
                raw, money = sources[locator]
                signatures.append(economic_terms(
                    raw.get("status", "active"), money or normalize_monetary(None),
                    raw.get("awardID") if group == "contracts" else None,
                ))
            if any(signature != signatures[0] for signature in signatures[1:]):
                expected_conflicts[identity].update(locations)
        for identity, entries in by_identity.items():
            for location_key in simultaneous_conflicts(entries):
                expected_conflicts[identity][location_key] = 1
        actual_conflicts = {
            (conflict["ocid"], conflict["id"]): Counter(map(location, conflict["candidates"]))
            for conflict in conflicts
        }
        if actual_conflicts != expected_conflicts:
            errors.append(f"{group} population mismatch at source conflict classification")

    def matches_source(row, identity):
        locator = location(row)
        if identities_by_path.get(locator) != identity:
            return False
        raw, money = sources[locator]
        reference = timeline[locator[0]]["reference"]
        return (
            row.get("evidence") == reference["identifier"] and
            row.get("evidence_date") == reference["published_at"] and
            row.get("original_record") == raw and
            row.get("value") == money and
            (group != "contracts" or row.get("award_reference") == raw.get("awardID"))
        )

    if not legacy:
        for row in resolved:
            identity = row["ocid"], row[id_field]
            explicit_status = identity in explicit_statuses
            if (
                not matches_source(row, identity) or
                row["evidence_digest"] != latest_evidence[identity] or
                row["status"] != explicit_statuses.get(identity, "active") or
                row.get("explicit_status") is not explicit_status
            ):
                errors.append(f"{group} population mismatch at resolved source occurrences")
                break

    for conflict in conflicts:
        identity = conflict["ocid"], conflict["id"]
        candidates = conflict["candidates"]
        locations = [location(row) for row in candidates]
        evidence = {key for key, _ in locations}
        source_paths = (expected_conflicts[identity] if not (legacy or historical) else
                        Counter(path for path, owner in identities_by_path.items()
                                if owner == identity and path[0] in evidence))
        if len(candidates) < 2 or Counter(locations) != source_paths or any(
            not matches_source(row, identity) or
            row["status"] != sources[location(row)][0].get("status", "active") or
            row.get("explicit_status") is not ("status" in sources[location(row)][0])
            for row in candidates
        ):
            errors.append(f"{group} population mismatch at conflicting source occurrences")
            break

    active_rows = {
        (row["ocid"], row[id_field]): row for row in resolved
        if eligible_status(row["status"], historical=legacy or historical)
    }
    active = Counter((row["ocid"], row[id_field]) for row in resolved
                     if eligible_status(row["status"], historical=legacy or historical))
    if Counter((key.ocid, key.entity_id) for key in eligible) != active:
        errors.append(f"{group} population mismatch after eligibility")
    elif not legacy:
        for key, entity in eligible.items():
            row = active_rows[key.ocid, key.entity_id]
            value, _, evidence = (
                (row.get("value"), None, {}) if historical else
                current_financial_terms(identity_sources[key.ocid, key.entity_id])
            )
            if (
                (entity.evidence_digest, entity.evidence_path) != location(row) or
                entity.evidence_date != row["evidence_date"] or
                entity.value != value or entity.term_evidence != evidence or
                entity.status != row["status"] or
                entity.explicit_status != row["explicit_status"] or
                entity.original_record != row.get("original_record")
            ):
                errors.append(f"{group} population mismatch at eligible source occurrences")
                break
    return errors

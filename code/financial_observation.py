"""Account for selected evidence before economic deduplication or eligibility."""
from collections import Counter, defaultdict
from dataclasses import replace
from decimal import Decimal

from monetary import MonetaryStatus, normalize_monetary
from watch_journal import utc


class PopulationError(ValueError):
    """Source identities and processing output cannot be reconciled."""


def normalize_source_monetary(value):
    money = normalize_monetary(value)
    if money.currency is not None and (
        not isinstance(money.currency, str) or not money.currency.strip()
    ):
        # Keep the amount observable without putting it in a currency total.
        return replace(money, currency=None, status=MonetaryStatus.INVALID_CURRENCY)
    return money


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


def _totals(rows, group):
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
        currency_amounts[0] += amount
        currency_amounts[1 if row["id"] is not None else 2] += amount

    result = {}
    for currency, (gross, identified, unidentified) in sorted(totals.items()):
        if gross != identified + unidentified:
            raise PopulationError(f"{group} observation population does not balance")
        result[currency] = {
            "gross": str(gross),
            "identified": str(identified),
            "unidentified": str(unidentified),
            "ratio": str(identified / gross) if not incomplete and gross > 0 else None,
        }
    return result


def inventory(timeline, versions, *, legacy=False):
    version = 1 if legacy else 2
    result = {"schema": f"sunlight.observation-inventory.v{version}"}
    normalize = normalize_monetary if legacy else normalize_source_monetary
    for group in ("awards", "contracts"):
        rows = [
            _occurrence(locator, raw, normalize(raw.get("value") if isinstance(raw, dict) else None))
            for locator, _, raw in _source_rows(timeline, versions, group)
        ]
        result[group] = {
            "occurrences": rows,
            "currencies": _totals(rows, group),
            "unidentified_count": sum(row["id"] is None for row in rows),
        }
    return result


def reconcile(view, group, resolved, eligible, timeline, conflicts=(), *, legacy=False):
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
    if legacy:
        versions = timeline
    else:
        versions = sorted(timeline, key=lambda key: publication_order(
            timeline[key]["reference"]["published_at"], timeline[key]["reference"]["identifier"], key,
        ))
    for locator, ocid, raw in _source_rows(timeline, versions, group):
        value = raw.get("value") if isinstance(raw, dict) else None
        money = normalize_monetary(value) if legacy else normalize_source_monetary(value)
        occurrence = _occurrence(locator, raw, money)
        expected_occurrences[locator] = occurrence
        if occurrence["id"] is not None:
            identity = (ocid, occurrence["id"])
            identities_by_path[locator] = identity
            sources[locator] = (raw, money if value is not None else None)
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
            view[group]["currencies"] != _totals(rows, group) or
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
        source_paths = Counter(path for path, owner in identities_by_path.items()
                               if owner == identity and path[0] in evidence)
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
        if row["status"] not in ("cancelled", "superseded")
    }
    active = Counter((row["ocid"], row[id_field]) for row in resolved
                     if row["status"] not in ("cancelled", "superseded"))
    if Counter((key.ocid, key.entity_id) for key in eligible) != active:
        errors.append(f"{group} population mismatch after eligibility")
    elif not legacy:
        for key, entity in eligible.items():
            row = active_rows[key.ocid, key.entity_id]
            if (
                (entity.evidence_digest, entity.evidence_path) != location(row) or
                entity.evidence_date != row["evidence_date"] or
                entity.value != row.get("value") or entity.status != row["status"] or
                entity.explicit_status != row["explicit_status"] or
                entity.original_record != row.get("original_record")
            ):
                errors.append(f"{group} population mismatch at eligible source occurrences")
                break
    return errors

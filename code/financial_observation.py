"""Account for selected evidence before economic deduplication or eligibility."""
from collections import Counter, defaultdict
from decimal import Decimal

from monetary import normalize_monetary


class PopulationError(ValueError):
    """Source identities and processing output cannot be reconciled."""


def inventory(timeline, versions):
    result = {"schema": "sunlight.observation-inventory.v1"}
    for group in ("awards", "contracts"):
        rows = []
        totals = defaultdict(lambda: [Decimal(0), Decimal(0), Decimal(0)])
        incomplete = False
        for key in versions:
            source = timeline[key]["record"].get(group, [])
            if source is None:
                source = []
            if not isinstance(source, list):
                raise ValueError(f"Expected {group} array")
            for i, entry in enumerate(source):
                obj = entry if isinstance(entry, dict) else {}
                identifier = obj.get("id")
                if not isinstance(identifier, str) or not identifier.strip():
                    identifier = None
                money = normalize_monetary(obj.get("value"))
                currency = money.currency
                if not isinstance(currency, str) or not currency.strip():
                    currency = None
                amount = money.amount
                # Keep the original path even when neither ID nor amount is usable.
                rows.append({"evidence": key, "path": f"/{group}/{i}", "id": identifier,
                             "currency": currency, "amount": str(amount) if amount is not None else None,
                             "status": money.status, "malformed": not isinstance(entry, dict)})
                if amount is None or currency is None:
                    incomplete = True
                    continue
                if amount < 0:
                    incomplete = True
                totals[currency][0] += amount
                totals[currency][1 if identifier is not None else 2] += amount
        currencies = {}
        for currency, (gross, identified, unidentified) in sorted(totals.items()):
            if gross != identified + unidentified:
                raise PopulationError(f"{group} observation population does not balance")
            currencies[currency] = {
                "gross": str(gross), "identified": str(identified), "unidentified": str(unidentified),
                "ratio": str(identified / gross) if not incomplete and gross > 0 else None,
            }
        result[group] = {"occurrences": rows, "currencies": currencies,
                         "unidentified_count": sum(row["id"] is None for row in rows)}
    return result


def reconcile(view, group, resolved, eligible, timeline):
    """Compare source IDs with pre-eligibility and final outputs, including multiplicity."""
    expected = set()
    paths = {}
    for key, entry in timeline.items():
        for index, raw in enumerate(entry["record"].get(group) or []):
            identifier = raw.get("id") if isinstance(raw, dict) else None
            if isinstance(identifier, str) and identifier.strip():
                expected.add(identifier)
            else:
                identifier = None
            paths[key, f"/{group}/{index}"] = identifier
    rows = view[group]["occurrences"]
    id_field = "award_id" if group == "awards" else "contract_id"
    errors = []
    if len(paths) != len(rows) or paths != {(r["evidence"], r["path"]): r["id"] for r in rows}:
        errors.append(f"{group} population mismatch at source inventory")
    if Counter(row[id_field] for row in resolved) != Counter(expected):
        errors.append(f"{group} population mismatch after identity resolution")
    active = Counter(row[id_field] for row in resolved
                     if row["status"] not in ("cancelled", "superseded"))
    if Counter(key.entity_id for key in eligible) != active:
        errors.append(f"{group} population mismatch after eligibility")
    return errors

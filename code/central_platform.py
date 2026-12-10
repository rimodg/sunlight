"""FTS contract-details projection with structural fields for TCA analysis.

Retains organizational identifiers and the fields required for structural
rule evaluation (procurement method, values, dates, parties, awards).
Unknown fields and all personal/contact/free-text fields are dropped.
"""
from watch_journal import admit
from watch_projection import (
    AWARD_STATUS, CONTRACT_STATUS, FINANCIAL_VALUE, VERSIONS,
    FieldRefusal, NullableFinancialField, select_fields,
)

VERSION = VERSIONS["central_platform"]
IDENTIFIER = {"scheme": "scheme", "id": "identifier"}
VALUE = {"amount": "amount", "currency": "currency"}
PERIOD = {"startDate": "date", "endDate": "date"}
PARTY = {"id": "identifier", "identifier": IDENTIFIER,
         "additionalIdentifiers": [IDENTIFIER]}
ROLES = frozenset({"buyer", "supplier", "tenderer"})

# Comprehensive field set for contract-details notices enabling TCA rules.
# Mirrors CF_FIELDS structure where the contract notice contains the data.
FIELDS = {
    "ocid": "identifier", "id": "identifier", "date": "timestamp",
    "buyer": PARTY,
    "tender": {"value": VALUE, "procurementMethod": "method",
               "numberOfTenderers": "count", "tenderPeriod": PERIOD,
               "contractPeriod": PERIOD, "legalBasis": {"id": "identifier", "scheme": "scheme"}},
    "parties": [PARTY],
    "awards": [{"id": "identifier", "date": "date", "datePublished": "timestamp",
                "status": AWARD_STATUS, "value": FINANCIAL_VALUE,
                "contractPeriod": PERIOD, "suppliers": [PARTY]}],
    "contracts": [{"id": "identifier", "awardID": NullableFinancialField("identifier"),
                   "dateSigned": "timestamp", "aboveThreshold": "boolean",
                   "value": FINANCIAL_VALUE, "status": CONTRACT_STATUS,
                   "documents": [{"id": "identifier", "datePublished": "timestamp",
                                  "documentType": "string", "description": "string"}]}],
}
MARKER = 'Contract details notice on Find a Tender'


def project_record(row, source_version=None):
    if not isinstance(row, dict):
        raise FieldRefusal('/', 'invalid_object')
    # Pre-filter parties to organizational roles only, preserving array indexes.
    raw_parties = row.get("parties")
    safe_parties = []
    if isinstance(raw_parties, list):
        buyer = row.get("buyer")
        references = {buyer.get("id")} if isinstance(buyer, dict) and isinstance(buyer.get("id"), str) else set()
        awards = row.get("awards")
        for award in awards if isinstance(awards, list) else []:
            for supplier in award.get("suppliers", []) if isinstance(award, dict) and isinstance(award.get("suppliers", []), list) else []:
                if isinstance(supplier, dict) and isinstance(supplier.get("id"), str):
                    references.add(supplier["id"])
        for p in raw_parties:
            roles = p.get("roles", []) if isinstance(p, dict) else []
            allowed_roles = [r for r in roles if isinstance(r, str) and r in ROLES] if isinstance(roles, list) else []
            included = bool(allowed_roles) or (isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"] in references)
            safe_parties.append(p if included else {})
    else:
        safe_parties = None

    selected = dict(row)
    if safe_parties is not None:
        selected["parties"] = safe_parties

    raw_contracts = row.get('contracts')
    if isinstance(raw_contracts, list):
        contracts = []
        for ci, contract in enumerate(raw_contracts):
            if not isinstance(contract, dict):
                raise FieldRefusal(f'/contracts/{ci}', 'invalid_object')
            safe = dict(contract)
            docs = contract.get('documents')
            if isinstance(docs, list):
                # Empty slots retain the original array index and source locator.
                safe['documents'] = [d if isinstance(d, dict) and
                    d.get('description') == MARKER and d.get('documentType') == 'contractNotice'
                    else {} for d in docs]
            contracts.append(safe)
        selected['contracts'] = contracts

    mapped, gaps = [], {}
    projected = select_fields(selected, FIELDS, '', mapped, gaps)
    for key in ('ocid', 'id'):
        if not projected.get(key):
            raise FieldRefusal('/' + key, 'missing_release_identity')

    # Restore party roles for included parties (select_fields omits them).
    if isinstance(raw_parties, list) and isinstance(projected.get("parties"), list):
        for i, p in enumerate(raw_parties):
            roles = p.get("roles", []) if isinstance(p, dict) else []
            roles = sorted({r for r in roles if isinstance(r, str) and r in ROLES}) if isinstance(roles, list) else []
            if roles and i < len(projected["parties"]):
                projected["parties"][i]["roles"] = roles
                mapped.append(f"/parties/{i}/roles")

    excluded = ["names", "addresses", "contacts", "descriptions", "documents", "review_body_roles", "items", "classification", "suitability", "mainProcurementCategory", "initiationType", "language", "tag"]
    publisher = {"service": "Find a Tender", "basis": "reviewed_source_policy"}
    contract = "OCDS 1.1 contract notice JSON"
    coverage = {"adapter_version": VERSION, "publisher_version": source_version,
                "mapped_fields": sorted(mapped), "gaps": dict(sorted(gaps.items())),
                "excluded_by_policy": excluded,
                "population_complete": None,
                "limits": "Field presence does not establish entry into contract, legal scope, initial publication or absence of alternative publication."}
    admit(projected)
    admit(coverage)
    return projected, coverage

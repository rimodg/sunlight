"""Bind retained UK procurement observations to a trusted Watch journal prefix."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import re
import sqlite3
from urllib.parse import urlsplit

from evidence_reference import (
    WATCH_PROVENANCE_SCHEMA, evidence_order, evidence_reference, observation, select_evidence,
)
from watch_capture import checked_url, records_from_projection
from watch_identity import canonical, digest
from watch_journal import Journal, utc


OFFICIAL_ENDPOINTS = {
    "contracts_finder": ("www.contractsfinder.service.gov.uk", "/Published/Notices/OCDS/Search"),
    "central_platform": ("www.find-tender.service.gov.uk", "/api/1.0/ocdsReleasePackages"),
}


class WatchProvenanceError(ValueError):
    """The requested provenance cannot be established from the available journal."""


@dataclass(frozen=True)
class _RecordedObservation:
    evidence: dict
    event_id: str
    seq: int
    capture_id: str
    policy: dict
    adapter: str
    record: dict


def _case_inputs(journal, source, ocid, *, known_by=None, through_seq=None):
    for event in journal.iter_events(as_of=known_by, kind="observations", through_seq=through_seq):
        payload = event["payload"]
        source_policy = payload["source_policy"]
        if source_policy["id"] != source:
            continue
        rows = [row for row in payload["records"]
                if row["category"] == "procurement" and row["key"] == ocid]
        if not rows:
            continue
        capture_id = payload["capture"]
        capture = journal.capture_event(capture_id, through_seq=through_seq)["payload"]
        for row in rows:
            item = observation(source, row["record"], event["at"], retention="organizational_projection",
                               original_sha256=capture["sha256"])
            yield _RecordedObservation(item, event["id"], event["seq"], capture_id,
                                       source_policy, payload["adapter"], row)


def case_observations(journal, source, ocid, *, known_by=None):
    """Expose the captured records used by normal Watch case replay."""
    return [item.evidence for item in _case_inputs(journal, source, ocid, known_by=known_by)]


def _check_projection_population(journal, items, source, ocid, *, known_by, published_by, through_seq):
    """Check the retained projection inventory independently of observation events."""
    cutoff = utc(published_by) if published_by is not None else None

    def in_scope(record):
        published = record.get("date")
        return cutoff is None or (published is not None and utc(published) <= cutoff)

    expected = Counter()
    for event in journal.iter_events(as_of=known_by, kind="capture", through_seq=through_seq):
        payload = event["payload"]
        if payload["source"] != source:
            continue
        projection = payload["projection"]
        for entry in projection["records"]:
            record = entry["record"]
            if record.get("ocid") == ocid and in_scope(record):
                location = f'/releases/{entry["index"]}'
                retained = {**record, "_watch_projection": projection["adapter_version"]}
                expected[event["id"], location, canonical(retained)] += 1
    observed = Counter(
        (item.capture_id, item.record["locator"], canonical(item.record["record"])) for item in items
        if in_scope(item.record["record"])
    )
    if expected != observed:
        raise WatchProvenanceError("Watch provenance projection population does not match recorded observations")


def _check_capture(item, event):
    source = item.policy
    adapter = source["adapter"]
    policy_url = checked_url(source["url"])
    parsed = urlsplit(policy_url)
    if (parsed.netloc, parsed.path) != OFFICIAL_ENDPOINTS.get(adapter):
        raise WatchProvenanceError("Watch provenance requires a reviewed UK publisher endpoint")

    capture = event["payload"]
    captured_at = item.evidence["reference"]["captured_at"]
    if (source.get("organisation_only_reviewed") is not True or item.adapter != adapter or
            event["seq"] >= item.seq or event["at"] != captured_at or capture["captured_at"] != captured_at or
            capture["source"] != source["id"] or capture["policy_hash"] != digest(source)):
        raise WatchProvenanceError("Watch provenance capture and observation do not agree")
    checked_url(capture["url"], policy_url)

    projection = capture["projection"]
    if (projection["adapter_version"] != capture["adapter_version"] or
            not re.fullmatch(r"[0-9a-f]{64}", capture["sha256"])):
        raise WatchProvenanceError("Watch provenance capture metadata is invalid")
    if (type(projection["received_count"]) is not int or
            projection["received_count"] != len(projection["records"]) + len(projection["refusals"])):
        raise WatchProvenanceError("Watch provenance capture counts are inconsistent")
    expected = evidence_reference(
        source["id"], capture["url"], "organizational_projection", capture["projection_sha256"],
        original_sha256=capture["sha256"], captured_at=captured_at,
    )
    if canonical(capture["evidence_reference"]) != canonical(expected):
        raise WatchProvenanceError("Watch provenance capture reference does not match")

    records, _ = records_from_projection(source, projection)
    by_path = {record["locator"]: record for record in records}
    if len(by_path) != len(records):
        raise WatchProvenanceError("Watch provenance capture has duplicate record locators")
    expected_record = by_path.get(item.record["locator"])
    if expected_record is None or canonical(expected_record) != canonical(item.record):
        raise WatchProvenanceError("Watch provenance source locator does not match the retained projection")
    return capture


def _successful_receipt(item, capture, receipts):
    projection = capture["projection"]
    refusals = projection["refusals"]
    outcome = "captured_with_refusals" if refusals else "captured"
    for event in receipts:
        payload = event["payload"]
        if (event["seq"] > item.seq and event["at"] >= capture["captured_at"] and
                payload["source"] == capture["source"] and payload["request_url"] == capture["url"] and
                payload["reached_at"] == capture["captured_at"] and payload["outcome"] == outcome and
                type(payload["http_status"]) is int and payload["http_status"] == 200 and
                type(payload["admitted_count"]) is int and payload["admitted_count"] == len(projection["records"]) and
                canonical(payload["refusals"]) == canonical(refusals)):
            return event["id"]
    raise WatchProvenanceError("Watch provenance is missing a matching successful source receipt")


def build_manifest(journal, packet, source, ocid, *, head, through_seq=None):
    """Replay the full selected case from the specified journal snapshot."""
    try:
        return _build_manifest(journal, packet, source, ocid, head=head, through_seq=through_seq)
    except (KeyError, TypeError, ValueError, AttributeError, sqlite3.Error) as error:
        if isinstance(error, WatchProvenanceError):
            raise
        raise WatchProvenanceError("Watch provenance records could not be replayed") from error


def _build_manifest(journal, packet, source, ocid, *, head, through_seq):
    known_by = packet["known_by"]
    items = list(_case_inputs(journal, source, ocid, known_by=known_by, through_seq=through_seq))
    _check_projection_population(journal, items, source, ocid, known_by=known_by,
                                 published_by=packet["published_by"], through_seq=through_seq)
    by_digest = {}
    for item in items:
        by_digest.setdefault(digest(item.evidence), item)
    _, selected = select_evidence((item.evidence for item in items),
                                  published_by=packet["published_by"], known_by=known_by)
    keys = sorted(selected, key=lambda key: evidence_order(selected[key], key))
    if not keys or canonical(packet["observations"]) != canonical([selected[key] for key in keys]):
        raise WatchProvenanceError("Watch provenance case selection does not match the trusted journal")

    capture_ids = {by_digest[key].capture_id for key in keys}
    receipts = defaultdict(list)
    for event in journal.iter_events(kind="source_receipt", through_seq=through_seq):
        capture_id = event["payload"].get("capture")
        if capture_id in capture_ids:
            receipts[capture_id].append(event)

    references = []
    for key in keys:
        item = by_digest[key]
        event = journal.capture_event(item.capture_id, through_seq=through_seq)
        capture = _check_capture(item, event)
        receipt = _successful_receipt(item, capture, receipts[item.capture_id])
        reference = item.evidence["reference"]
        references.append({
            "observation_sha256": key,
            "observation_event": item.event_id,
            "capture_event": item.capture_id,
            "source_receipt_event": receipt,
            "source_url": capture["url"],
            "source_response_sha256": capture["sha256"],
            "projection_sha256": capture["projection_sha256"],
            "adapter": item.adapter,
            "adapter_version": capture["adapter_version"],
            "policy_sha256": capture["policy_hash"],
            "received_count": capture["projection"]["received_count"],
            "refused_count": len(capture["projection"]["refusals"]),
            "record_path": item.record["locator"],
            "retained_record_sha256": reference["retained_sha256"],
            "retention": reference["retention"],
            "published_at": reference["published_at"],
            "captured_at": reference["captured_at"],
        })
    return {
        "schema": WATCH_PROVENANCE_SCHEMA, "journal_head": head, "source": source, "ocid": ocid,
        "observations": references,
    }


def verify_manifest(packet, manifest, journal_path, trusted_head):
    """Use an external trust anchor and a single read-only SQLite snapshot."""
    if manifest.get("schema") != WATCH_PROVENANCE_SCHEMA or manifest.get("journal_head") != trusted_head:
        raise WatchProvenanceError("Watch provenance does not match the supplied trusted head or schema")
    try:
        journal = Journal(journal_path, readonly=True)
        try:
            journal.db.execute("BEGIN")
            end = journal.verified_prefix(trusted_head)
            actual = build_manifest(journal, packet, manifest["source"], manifest["ocid"],
                                    head=trusted_head, through_seq=end)
        finally:
            journal.close()
    except (sqlite3.Error, KeyError) as error:
        raise WatchProvenanceError("Watch provenance journal is unavailable or incomplete") from error
    if canonical(actual) != canonical(manifest):
        raise WatchProvenanceError("Watch provenance manifest does not match the trusted journal")
    return actual

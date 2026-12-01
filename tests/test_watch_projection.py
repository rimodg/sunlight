"""Synthetic privacy, coverage and replay proofs for organizational projection.

Stdlib-unittest only (no pytest import): this module runs under the exact
runtime lock job, which installs requirements.lock alone and deliberately
excludes the test runner's own dependencies.
"""
import copy
import hashlib
import json
import re
from pathlib import Path
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from watch_capture import adapt, frozen_records, project_page, records_from_projection
from watch_engine import WatchEngine
from watch_identity import canonical, digest
from watch_journal import Journal
from watch_packet import packet, replay
from watch_examination import procurement
from tests.test_watch_loop import CF, IATI, release, response, reader

PERSONAL_FIELDS = [
    ("/ocid", lambda r: r.update(ocid="person@example.invalid")),
    ("/id", lambda r: r.update(id="Jane Smith")),
    ("/parties/0/identifier/id", lambda r: r["parties"][0]["identifier"].update(id="person@example.invalid")),
    ("/parties/0/identifier/scheme", lambda r: r["parties"][0]["identifier"].update(scheme="Jane Smith")),
    ("/awards/0/value/currency", lambda r: r["awards"][0]["value"].update(currency="person@example.invalid")),
    ("/awards/0/value/amount", lambda r: r["awards"][0]["value"].update(amount="person@example.invalid")),
    ("/date", lambda r: r.update(date="person@example.invalid")),
]


def assert_raises_matching(test, exc, pattern, callable, *args, **kwargs):
    """unittest replacement for pytest.raises(ValueError, match=...)."""
    with test.assertRaises(exc) as caught:
        callable(*args, **kwargs)
    test.assertRegex(str(caught.exception), pattern)


class ProjectionTests(unittest.TestCase):
    def test_projection_discards_unlisted_fields_before_gate_and_storage(self):
        row = release()
        secret = "synthetic-person@example.invalid"
        row.update(title=secret, description=secret, documents=[{"url": secret}])
        row["parties"][0].update(name=secret, contactPoint={"email": secret}, address={"streetAddress": secret})
        row["parties"][0]["identifier"]["legalName"] = secret
        body = json.dumps({"releases": [row], "publisher": {"name": secret}}).encode()
        with tempfile.TemporaryDirectory() as directory:
            j = Journal(Path(directory) / "journal.sqlite3")
            try:
                engine = WatchEngine(j, {"schema": "sunlight.watch-source-policy.v1", "sources": [CF]},
                                     transport=lambda u: {"body": body, "status": 200},
                                     clock=lambda: "2026-01-02T00:00:00Z", reader=reader)
                result = engine.tick()
                self.assertEqual(len(result["observations"]), 1)
                capture = j.capture(j.events(kind="capture")[0]["id"])
                self.assertNotIn("body", capture)
                self.assertEqual(capture["sha256"], hashlib.sha256(body).hexdigest())
                self.assertEqual(capture["projection_sha256"], digest(capture["projection"]))
                value = packet(j, j.events(kind="examination")[0]["id"])
                self.assertEqual(canonical(replay(value, reader=reader)), canonical(result))
                self.assertNotIn(secret, canonical(value))
                self.assertNotIn(secret, canonical(j.events()))
                j.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                for path in Path(directory).iterdir():
                    self.assertNotIn(secret.encode(), path.read_bytes())
            finally:
                j.close()

    def test_allowed_fields_still_refuse_personal_shaped_values_without_echo(self):
        for field, change in PERSONAL_FIELDS:
            with self.subTest(field=field):
                row = release()
                change(row)
                page = project_page(CF, json.dumps({"releases": [row, release()]}).encode())
                self.assertEqual(len(page["records"]), 1)
                self.assertEqual(page["records"][0]["index"], 1)
                self.assertEqual(len(page["refusals"]), 1)
                self.assertEqual(page["refusals"][0]["field"], field)
                self.assertNotIn("person@example.invalid", canonical(page))
                self.assertNotIn("Jane Smith", canonical(page))
                records, _ = records_from_projection(CF, page)
                self.assertEqual(records[0]["locator"], "/releases/1")

    def test_coverage_preserves_zero_and_reports_missing_without_blame(self):
        row = release(0)
        row["tender"] = {"numberOfTenderers": 0}
        records, _ = adapt(CF, json.dumps({"version": "1.1", "releases": [row]}).encode())
        item = records[0]
        self.assertEqual(item["record"]["awards"][0]["value"]["amount"], 0)
        self.assertEqual(item["record"]["tender"]["numberOfTenderers"], 0)
        coverage = item["coverage"]
        self.assertIn("/tender/numberOfTenderers", coverage["mapped_fields"])
        self.assertEqual(coverage["gaps"]["/tender/value"], "not_supplied_in_record")
        self.assertEqual(coverage["publisher_version"], "1.1")
        self.assertIsNone(coverage["population_complete"])
        self.assertIn("addresses", coverage["excluded_by_policy"])

    def test_excluded_review_parties_never_become_negative_evidence(self):
        row = release()
        row["parties"].append({"roles": ["reviewBody"], "name": "Excluded person"})
        record = adapt(CF, json.dumps({"releases": [row]}).encode())[0][0]
        results = {r["rule"]: r for r in procurement(record["record"])}
        self.assertEqual(results["PROC-003"]["status"], "UNASSESSABLE")
        self.assertEqual(results["PROC-004"]["status"], "UNASSESSABLE")
        self.assertNotIn("Excluded person", canonical(record))

    def test_internal_party_scheme_is_not_registry_identity(self):
        row = release()
        row["parties"][0] = {"roles": ["supplier"], "id": "GB-CFS-200872"}
        record = adapt(CF, json.dumps({"releases": [row]}).encode())[0][0]
        identifier = record["parties"][0]["identifiers"][0]
        self.assertEqual(identifier["scheme"], "GB-CFS")
        self.assertIsNone(identifier["normalised_value"])
        self.assertEqual(identifier["locator"], "/releases/0/parties/0/id")

    def test_excluded_fields_do_not_change_observation_identity(self):
        first = release()
        second = copy.deepcopy(first)
        first["parties"][0]["name"] = "First excluded name"
        second["parties"][0]["name"] = "Second excluded name"
        a = adapt(CF, json.dumps({"releases": [first]}).encode())[0][0]
        b = adapt(CF, json.dumps({"releases": [second]}).encode())[0][0]
        self.assertEqual(a["id"], b["id"])

    def test_iati_identifier_query_and_offset_next_page(self):
        source = {**IATI, "url": "https://example.invalid/q?from=act&select=aid,reporting_ref&reporting_ref_like=GB-COH-%25&limit=1&offset=0&orderby=aid&form=json"}
        body = json.dumps({"rows": [{"aid": "activity-1", "reporting_ref": "GB-COH-00123456",
                                     "title": "person@example.invalid"}], "dquery": "ignored"}).encode()
        page = project_page(source, body)
        self.assertIn("offset=1", page["next"])
        self.assertEqual(page["refusals"], [])
        record = records_from_projection(source, page)[0][0]
        self.assertEqual(record["key"], "activity-1")
        self.assertEqual(record["coverage"]["gaps"]["/updated_at"], "not_supplied_in_record")
        self.assertNotIn("person@example.invalid", canonical(page))

    def test_iati_missing_id_refused_with_field_reason(self):
        page = project_page(IATI, b'{"rows":[{"reporting_ref":"GB-COH-00123456"}]}')
        self.assertEqual(page["records"], [])
        self.assertEqual(page["refusals"], [{"index": 0, "field": "/aid", "reason": "missing_iati_identity"}])

    def test_projection_tampering_and_wrong_adapter_version_refused(self):
        page = project_page(CF, json.dumps({"releases": [release()]}).encode())
        page["adapter_version"] = "unreviewed"
        assert_raises_matching(self, ValueError, "matching_adapter",
                               records_from_projection, CF, page)

    def test_bad_allowed_nested_shape_refuses_row_not_other_rows(self):
        row = release()
        row["awards"][0]["value"] = ["person@example.invalid"]
        page = project_page(CF, json.dumps({"releases": [row, release()]}).encode())
        self.assertEqual(page["refusals"], [{"index": 0, "field": "/awards/0/value", "reason": "invalid_object"}])
        self.assertEqual(len(page["records"]), 1)

    def test_legacy_capture_is_refused_without_rewriting_old_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            j = Journal(Path(directory) / "journal.sqlite3")
            try:
                cid = j.append("capture", "2026-01-01T00:00:00Z", {"body": "{}", "sha256": hashlib.sha256(b'{}').hexdigest()})
                before = canonical(j.events())
                assert_raises_matching(self, ValueError, "explicit_migration", j.capture, cid)
                self.assertEqual(canonical(j.events()), before)
            finally:
                j.close()


if __name__ == "__main__":
    unittest.main()

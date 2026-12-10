"""Independent synthetic acceptance cases. Expected amounts come from the inputs."""
import io
import json
import subprocess
import sys
import zipfile
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import economic_state as es
from api import app
from brief_verify import render_canonical_brief, verify_brief
from case_history import case_history, observation, offline_bundle, verify_packet
from linkage_assessment import assess_linkage
from monetary import normalize_monetary
from watch_capture import frozen_records
from watch_engine import WatchEngine
from watch_identity import digest
from watch_journal import Journal


def date(day):
    return f"2026-03-{day:02}T12:00:00Z"


def award(amount=120, currency="GBP"):
    return {"id": "A", "status": "active", "date": date(1),
            "suppliers": [{"id": "S", "name": "Supplier S"}],
            "value": {"amount": amount, "currency": currency}}


def contract(amount, identifier=None):
    item = {"awardID": "A", "status": "active", "value": {"amount": amount, "currency": "GBP"}}
    if identifier is not None:
        item["id"] = identifier
    return item


def release(day, contracts, awards=None):
    record = {
        "ocid": "ocds-test-independent", "id": f"r{day}", "date": date(day),
        "tag": ["award", "contract"], "language": "en",
        "buyer": {"id": "B", "name": "Buyer B", "roles": ["buyer"]},
        "tender": {"id": "T", "title": "School desks", "procurementMethod": "direct"},
        "parties": [{"id": "B", "name": "Buyer B", "roles": ["buyer"]},
                    {"id": "S", "name": "Supplier S", "roles": ["supplier"]}],
        "contracts": contracts, "awards": [award()] if awards is None else awards,
    }
    return observation("independent", record, date(day))


def valid():
    return release(1, [contract(45, "X"), contract(75, "Z")])


def download(obs, brief=None):
    request = {"source": "independent", "observations": [
        {"record": obs["record"], "captured_at": date(1)}], "known_by": date(5), "brief": brief}
    return TestClient(app, raise_server_exceptions=False).post("/cases/history?download=true", json=request)


def test_missing_contract():
    packet = case_history([release(1, [contract(45, "X"), contract(75)])])
    result = assess_linkage(packet)
    c = result["coverage"]
    assert not c["fully_assessable"] and result["trace_status"] == "INCOMPLETE"
    assert c["raw_contract_values"] == {"GBP": "45"}
    amounts = c["observations"]["contracts"]["currencies"]["GBP"]
    assert amounts == {"gross": "120", "identified": "45", "unidentified": "75", "ratio": "0.375"}
    text = render_canonical_brief(packet)
    assert "unidentified" in text.lower() and "GBP 75" in text and "FULLY LINKED" not in text


def test_repeated_position():
    packet = case_history([release(1, [contract(75), contract(45, "X")]),
                           release(2, [contract(90)], [])])
    c = assess_linkage(packet)["coverage"]
    view = c["observations"]["contracts"]
    assert view["currencies"]["GBP"]["gross"] == "210"
    assert view["currencies"]["GBP"]["unidentified"] == "165"
    assert len({(r["evidence"], r["path"]) for r in view["occurrences"]}) == 3
    assert sum(r["id"] is None for r in view["occurrences"]) == 2
    assert c["raw_contract_values"] == {"GBP": "45"}


def test_missing_award():
    extra = award(85)
    del extra["id"]
    c = assess_linkage(case_history([release(1, [], [award(), extra])]))["coverage"]
    assert c["raw_award_values"] == {"GBP": "120"}
    view = c["observations"]["awards"]["currencies"]["GBP"]
    assert (view["gross"], view["unidentified"]) == ("205", "85")


def test_republication():
    rows = [release(day, [contract(100, "X")]) for day in (1, 2)]
    c = assess_linkage(case_history(rows))["coverage"]
    assert c["raw_contract_values"] == {"GBP": "100"}
    assert c["observations"]["contracts"]["currencies"]["GBP"]["gross"] == "200"


def corrupt(kind, mode):
    real = es._deduplicate_entities

    def alter(*args, **kwargs):
        unique, ambiguous = real(*args, **kwargs)
        if unique and kind in unique[0]:
            if mode == "drop":
                unique = unique[:-1]
            else:
                extra = deepcopy(unique[0])
                if mode == "extra":
                    extra[kind] = "unexpected"
                unique = [*unique, extra]
        return unique, ambiguous
    return patch.object(es, "_deduplicate_entities", alter)


def test_processing_loss():
    obs = valid()
    packet = case_history([obs], known_by=date(5))
    for kind in ("award_id", "contract_id"):
        with corrupt(kind, "drop"):
            result = assess_linkage(packet)
            assert not result["coverage"]["invariants_passed"]
            assert not result["institutional_verification"]["institutional_valid"]
            assert result["link_status"] != "FULLY_LINKED"
            res = download(obs)
            assert res.status_code == 422 and "population" in res.text.lower()


def test_extra_and_duplicate():
    packet = case_history([valid()])
    for mode in ("extra", "duplicate"):
        with corrupt("contract_id", mode):
            with pytest.raises(ValueError, match="population"):
                offline_bundle(packet, require_institutional_valid=False)
            assert not assess_linkage(packet)["coverage"]["invariants_passed"]


def test_future_recapture():
    original = valid()
    future = observation("independent", original["record"], date(9))
    expected = case_history([original], known_by=date(5))
    assert len(expected["observations"]) == 1
    assert case_history([future, original], known_by=date(5)) == expected


def test_capture_conflict():
    other = release(1, [contract(45, "X"), contract(90, "Z")])
    for pair in ([valid(), other], [other, valid()]):
        with pytest.raises(ValueError, match="(?i)conflict") as exc:
            case_history(pair)
        assert "r1" in str(exc.value)


def test_empty_cutoff():
    packet = case_history([valid()], known_by="2026-02-28T00:00:00Z")
    assert not packet["observations"]
    assert "no evidence" in render_canonical_brief(packet).lower()


def test_correction():
    packet = case_history([release(1, [contract(120, "X")]), release(4, [], [award(129, "CAD")])])
    text = render_canonical_brief(packet).lower()
    assert "cad 129" in text and "gbp 120" in text
    for claim in ("award id mismatch", "different award id", "award ids don't match",
                  "same numeric value", "converted at signing"):
        assert claim not in text
    result = assess_linkage(packet)
    assert result["link_status"] == "FULLY_LINKED" and result["trace_status"] == "INCOMPLETE"


def test_distributed_review(tmp_path):
    obs = valid()
    brief = render_canonical_brief(case_history([obs], known_by=date(5)))
    response = download(obs, brief)
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    for name, data in entries.items():
        if name.endswith(".py"):
            assert Path(name).name == name
            assert data == (Path.cwd() / "code" / name).read_bytes()
            (tmp_path / name).write_bytes(data)

    def replay():
        return subprocess.run([sys.executable, "-B", "case_history.py", "review.zip", "--institutional"],
                              cwd=tmp_path, env={"PYTHONNOUSERSITE": "1"}, timeout=30,
                              text=True, capture_output=True)

    (tmp_path / "review.zip").write_bytes(response.content)
    ok = replay()
    assert ok.returncode == 0 and "All institutional verification checks passed" in ok.stdout, ok
    entries["CASE_PACKET.md"] += b"\nAll payments confirmed."
    with zipfile.ZipFile(tmp_path / "review.zip", "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    bad = replay()
    assert bad.returncode != 0 and "brief" in (bad.stdout + bad.stderr).lower()
    assert "All institutional verification checks passed" not in bad.stdout


def test_empty_download():
    obs = valid()
    cutoff = "2026-02-28T00:00:00Z"
    packet = case_history([obs], known_by=cutoff)
    request = {"source": "independent", "known_by": cutoff,
               "observations": [{"record": obs["record"], "captured_at": date(1)}]}
    client = TestClient(app, raise_server_exceptions=False)
    assert client.post("/cases/history", json=request).status_code == 200
    for brief in (None, render_canonical_brief(packet)):
        response = client.post("/cases/history?download=true", json=dict(request, brief=brief))
        assert response.status_code == 422 and "zip" not in response.headers["content-type"]
    assert not assess_linkage(packet)["institutional_verification"]["institutional_valid"]


def history_request(observations, **options):
    return {"source": "independent", "observations": [
        {"record": item["record"], "captured_at": item["reference"]["captured_at"]}
        for item in observations], **options}


def observed_values(coverage, group):
    values = coverage["observations"][group]["currencies"]["GBP"]
    return tuple(Decimal(values[key]) for key in ("gross", "identified", "unidentified"))


def conflict_outcome(client, obs, group, identity):
    packet = case_history([obs])
    result = assess_linkage(packet)
    coverage = result["coverage"]
    brief = render_canonical_brief(packet)
    request = history_request([obs])
    diagnostic = client.post("/cases/history", json=request)
    downloads = [client.post("/cases/history?download=true", json=body)
                 for body in (request, dict(request, brief=brief))]

    try:
        offline_bundle(packet)
    except ValueError as error:
        denied_by_exporter = any(word in str(error).lower() for word in ("ambig", "conflict"))
    else:
        denied_by_exporter = False

    with zipfile.ZipFile(io.BytesIO(offline_bundle(
            packet, brief=brief, require_institutional_valid=False))) as archive:
        names = archive.namelist()
        receipt = (json.loads(archive.read("brief_verification.json"))
                   if "brief_verification.json" in names else {})
        diagnostic_bundle = json.loads(archive.read("case.json"))["observations"] == [obs]

    rows = coverage["observations"][group]["occurrences"]
    conflicts = coverage.get("identity_conflicts", {}).get(group, [])
    return {
        "diagnostic": (diagnostic.status_code, diagnostic.json().get("observations") == [obs]),
        "download_denials": [(response.status_code, response.json()["detail"].get("code"))
                             if response.status_code == 422 and isinstance(response.json()["detail"], dict)
                             else (response.status_code, None) for response in downloads],
        "exporter_denial": denied_by_exporter,
        "diagnostic_bundle": diagnostic_bundle,
        "diagnostic_institutional_receipt": receipt.get("verification_level") == "institutional",
        "diagnostic_verified": receipt.get("verified", False),
        "institutional_valid": result["institutional_verification"]["institutional_valid"],
        "statuses": (result["link_status"], result["trace_status"]),
        "fully_assessable": coverage["fully_assessable"],
        "invariants_passed": coverage["invariants_passed"],
        "linked_contracts": coverage["linked_contract_count"],
        "observed": observed_values(coverage, group),
        "current": Decimal(coverage[f"raw_{group[:-1]}_values"]["GBP"]),
        "candidate_occurrences": {(row["evidence"], row["path"], Decimal(row["amount"]))
                                  for row in rows if row["id"] == identity},
        "identity_conflicts": [(item["id"], {
            (row["evidence"], row["path"], Decimal(row["amount"]), row["currency"], row["status"],
             row.get("award_reference")) for row in item["candidates"]}) for item in conflicts],
    }


def expected_conflict(obs, group, identity, amounts):
    return {
        "diagnostic": (200, True),
        "download_denials": [(422, "ambiguous_economic_identity")] * 2,
        "exporter_denial": True,
        "diagnostic_bundle": True,
        "diagnostic_institutional_receipt": False,
        "diagnostic_verified": False,
        "institutional_valid": False,
        "statuses": ("AMBIGUOUS", "INCOMPLETE"),
        "fully_assessable": False,
        "invariants_passed": True,
        "linked_contracts": 1,
        "observed": (220, 220, 0),
        "current": 100,
        "candidate_occurrences": {(digest(obs), f"/{group}/{i}", amount)
                                  for i, amount in enumerate(amounts)},
        "identity_conflicts": [(identity, {
            (digest(obs), f"/{group}/{i}", amount, "GBP", "active", "A" if group == "contracts" else None)
            for i, amount in enumerate(amounts)})],
    }


def test_conflicting_award_rows():
    client = TestClient(app, raise_server_exceptions=False)
    cases = [(release(1, [dict(contract(100, "X"), awardID="B")],
                      [award(first), award(second), dict(award(100), id="B")]),
              (first, second)) for first, second in ((45, 75), (75, 45))]
    outcomes = [conflict_outcome(client, obs, "awards", "A") for obs, amounts in cases]
    assert outcomes == [expected_conflict(obs, "awards", "A", amounts) for obs, amounts in cases]


def test_conflicting_contract_rows():
    client = TestClient(app, raise_server_exceptions=False)
    cases = [(release(1, [contract(first, "X"), contract(second, "X"),
                         dict(contract(100, "Y"), awardID="B")],
                      [award(), dict(award(100), id="B")]),
              (first, second)) for first, second in ((45, 75), (75, 45))]
    outcomes = [conflict_outcome(client, obs, "contracts", "X") for obs, amounts in cases]
    assert outcomes == [expected_conflict(obs, "contracts", "X", amounts) for obs, amounts in cases]


def test_duplicate_cancelled_resolver_output():
    obs = release(1, [contract(120, "X"), dict(contract(0, "Z"), status="cancelled")])
    packet = case_history([obs], known_by=date(5))
    original = es._deduplicate_entities

    def duplicate_cancelled(*args, **kwargs):
        resolved, ambiguous = original(*args, **kwargs)
        duplicated = [deepcopy(row) for row in resolved if row.get("contract_id") == "Z"]
        return [*resolved, *duplicated], ambiguous

    assert len(offline_bundle(packet)) > 0
    with patch.object(es, "_deduplicate_entities", duplicate_cancelled):
        result = assess_linkage(packet)
        response = download(obs)
        assert not result["coverage"]["invariants_passed"]
        assert not result["institutional_verification"]["institutional_valid"]
        assert response.status_code == 422 and response.json()["detail"]["code"] == "financial_population_invalid"
        with pytest.raises(ValueError, match="population"):
            offline_bundle(packet, require_institutional_valid=False)


def test_resolved_value_must_match_selected_source():
    obs = release(1, [contract(120, "X")])
    packet = case_history([obs], known_by=date(5))
    resolve = es._deduplicate_entities

    def change_resolved_value(*args, **kwargs):
        resolved, conflicts = resolve(*args, **kwargs)
        for row in resolved:
            if row.get("contract_id") == "X":
                row["value"] = normalize_monetary({"amount": 777, "currency": "GBP"})
        return resolved, conflicts

    assert assess_linkage(packet)["coverage"]["raw_contract_values"] == {"GBP": "120"}
    assert download(obs).status_code == 200
    with patch.object(es, "_deduplicate_entities", change_resolved_value):
        result = assess_linkage(packet)
        response = download(obs)
        assert not result["coverage"]["invariants_passed"]
        assert not result["institutional_verification"]["institutional_valid"]
        assert response.status_code == 422 and response.json()["detail"]["code"] == "financial_population_invalid"
        with pytest.raises(ValueError, match="population"):
            offline_bundle(packet, require_institutional_valid=False)


def test_resolved_terms_must_follow_effective_publications():
    original = release(1, [contract(120, "X")])
    cancelled = release(2, [dict(contract(120, "X"), status="cancelled")], [])
    amount_only = contract(100, "X")
    del amount_only["status"]
    corrected_cancelled = release(3, [amount_only], [])
    corrected_active = release(2, [contract(150, "X")], [])
    cases = [([original, cancelled, corrected_cancelled], {}, "reactivate"),
             ([original, corrected_active], {"GBP": "150"}, "stale")]
    client = TestClient(app, raise_server_exceptions=False)
    resolve = es._deduplicate_entities
    outcomes = []
    for observations, current, substitution in cases:
        packet = case_history(observations)
        request = history_request(observations)
        assert assess_linkage(packet)["coverage"]["raw_contract_values"] == current
        assert client.post("/cases/history?download=true", json=request).status_code == 200

        def substitute_current_row(entities, *args, **kwargs):
            resolved, conflicts = resolve(entities, *args, **kwargs)
            for index, row in enumerate(resolved):
                if row.get("contract_id") != "X":
                    continue
                if substitution == "reactivate":
                    resolved[index] = dict(row, status="active")
                else:
                    resolved[index] = deepcopy(next(source for source in entities
                                                    if source["evidence_digest"] == digest(original)))
            return resolved, conflicts

        with patch.object(es, "_deduplicate_entities", substitute_current_row):
            result = assess_linkage(packet)
            response = client.post("/cases/history?download=true", json=request)
            try:
                offline_bundle(packet, require_institutional_valid=False)
            except ValueError as error:
                diagnostic_denied = "population" in str(error).lower()
            else:
                diagnostic_denied = False
            outcomes.append((substitution, result["coverage"]["invariants_passed"],
                             result["institutional_verification"]["institutional_valid"],
                             response.status_code, "financial_population_invalid" in response.text,
                             diagnostic_denied))

    assert outcomes == [("reactivate", False, False, 422, True, True),
                        ("stale", False, False, 422, True, True)]


def test_equivalent_rows_repeat_observations_only():
    obs = release(1, [contract(120, "X"), contract("120.000", "X")],
                  [award(120), award("120.00")])
    packet = case_history([obs], known_by=date(5))
    result = assess_linkage(packet)
    coverage = result["coverage"]
    response = download(obs, render_canonical_brief(packet))
    assert observed_values(coverage, "awards") == observed_values(coverage, "contracts") == (240, 240, 0)
    assert all(len(coverage["observations"][group]["occurrences"]) == 2 for group in ("awards", "contracts"))
    assert Decimal(coverage["raw_award_values"]["GBP"]) == Decimal(coverage["raw_contract_values"]["GBP"]) == 120
    assert coverage["linked_award_count"] == coverage["linked_contract_count"] == 1
    assert result["link_status"] == "FULLY_LINKED" and result["institutional_verification"]["institutional_valid"]
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"


def test_selected_recapture_at_both_cutoffs():
    earlier = release(1, [contract(100, "X")], [award(100)])
    updated = deepcopy(earlier["record"])
    updated["date"] = date(3)
    updated["awards"][0]["value"]["amount"] = 120
    updated["contracts"][0]["value"]["amount"] = 120
    recaptured = observation("independent", updated, date(4))
    identical = observation("independent", earlier["record"], date(4))
    client = TestClient(app, raise_server_exceptions=False)
    cases = [(recaptured, {"known_by": date(3)}, earlier, 100),
             (recaptured, {"known_by": date(4)}, recaptured, 120),
             (recaptured, {"published_by": date(2)}, earlier, 100),
             (recaptured, {"published_by": date(3)}, recaptured, 120),
             (identical, {}, identical, 100), (earlier, {}, earlier, 100)]
    for second, cutoffs, selected, expected_amount in cases:
        pair = [second, earlier]
        packet = case_history(pair, **cutoffs)
        expected_packet = case_history([selected], **cutoffs)
        received = client.post("/cases/history", json=history_request(pair, **cutoffs))
        coverage = assess_linkage(packet)["coverage"]
        assert packet == expected_packet and packet["observations"] == [selected]
        assert verify_packet(packet) == verify_packet(expected_packet)
        assert received.status_code == 200 and received.json() == expected_packet
        assert observed_values(coverage, "contracts") == (expected_amount, expected_amount, 0)
        assert Decimal(coverage["raw_contract_values"]["GBP"]) == expected_amount


def test_distinct_release_correction_replays_in_both_orders():
    earlier = release(1, [contract(100, "X")], [award(100)])
    later = release(2, [contract(120, "X")], [award(120)])
    client = TestClient(app, raise_server_exceptions=False)
    expected = case_history([earlier, later])
    for observations in ([earlier, later], [later, earlier]):
        packet = case_history(observations)
        result = assess_linkage(packet)
        response = client.post("/cases/history", json=history_request(observations))
        assert packet == expected and verify_packet(packet) == verify_packet(expected)
        assert response.status_code == 200 and response.json() == expected
        assert all(observed_values(result["coverage"], group) == (220, 220, 0)
                   for group in ("awards", "contracts"))
        assert result["coverage"]["raw_award_values"] == result["coverage"]["raw_contract_values"] == {"GBP": "120"}
        assert result["link_status"] == "FULLY_LINKED" and result["institutional_verification"]["institutional_valid"]


def test_brief_reports_current_observed_and_unknown_contract_values():
    correction = case_history([release(1, [contract(120, "X")]), release(2, [contract(100, "X")])])
    split = case_history([valid()])
    missing = case_history([release(1, [contract(None, "X")])])
    corrected_brief = render_canonical_brief(correction)
    split_brief = render_canonical_brief(split)
    missing_brief = render_canonical_brief(missing)
    assert "Current contract obligations: GBP 100" in corrected_brief
    assert "Observed contract values: GBP 220" in corrected_brief
    assert "Current contract obligations: GBP 120" in split_brief
    assert "Current contract values unknown: 1" in missing_brief
    assert assess_linkage(missing)["trace_status"] == "INCOMPLETE"


def test_watch_replays_identical_capture_in_verified_journal(tmp_path, monkeypatch):
    source = {"id": "independent", "adapter": "central_platform", "url": "https://example.invalid/synthetic"}
    record = release(1, [contract(120, "X")])["record"]
    page = json.dumps({"version": "1.1", "releases": [record]}).encode()
    journal = Journal(tmp_path / "journal.sqlite3")
    try:
        for day in (1, 4):
            frozen_records(journal, source, source["url"], date(day), page, "synthetic-policy")
        assert journal.verify() and len(journal.events(kind="capture")) == 2
    finally:
        journal.close()

    monkeypatch.setenv("SUNLIGHT_WATCH_DATA_DIR", str(tmp_path))
    client = TestClient(app, raise_server_exceptions=False)
    for cutoff, selected_day in ((date(3), "03-01"), (date(4), "03-04")):
        response = client.get("/watch-engine/cases/history", params={
            "source": source["id"], "ocid": record["ocid"], "known_by": cutoff})
        assert response.status_code == 200
        packet = response.json()
        assert len(packet["observations"]) == 1 and selected_day in packet["observations"][0]["reference"]["captured_at"]
        assert verify_packet(packet)


def test_cross_release_equivalent_awards_are_resolved():
    awards = release(1, [], [award(120), award("120.00")])
    contracts = release(2, [contract(120, "X")], [])
    packet = case_history([contracts, awards])
    result = assess_linkage(packet)
    assert result["cross_release_status"] == "RESOLVED"
    assert result["link_status"] == "FULLY_LINKED" and result["trace_status"] == "COMPLETE"
    assert result["coverage"]["linked_award_count"] == result["coverage"]["linked_contract_count"] == 1
    assert result["institutional_verification"]["institutional_valid"]


def test_current_amount_uses_publication_instant():
    earlier = release(1, [contract(120, "X")], [award(120)])["record"]
    later = release(2, [contract(150, "X")], [award(150)])["record"]
    earlier = observation("independent", dict(earlier, date="2026-03-02T10:00:00+00:00"), date(3))
    later = observation("independent", dict(later, date="2026-03-02T09:00:00-05:00"), date(3))
    before = case_history([later, earlier], published_by="2026-03-02T12:00:00Z")
    assert before["observations"] == [earlier]
    assert assess_linkage(before)["coverage"]["raw_contract_values"] == {"GBP": "120"}
    for observations in ([earlier, later], [later, earlier]):
        packet = case_history(observations)
        assert packet["observations"] == [earlier, later]
        assert verify_packet(packet)
        coverage = assess_linkage(packet)["coverage"]
        assert coverage["raw_award_values"] == coverage["raw_contract_values"] == {"GBP": "150"}
        assert observed_values(coverage, "contracts") == (270, 270, 0)


def test_cancellation_preserves_observed_contract_history(tmp_path):
    active = release(1, [contract(120, "X")])
    cancelled = release(2, [dict(contract(120, "X"), status="cancelled")], [])
    amount_only = contract(100, "X")
    del amount_only["status"]
    corrected = release(3, [amount_only], [])
    observations = [corrected, cancelled, active]
    client = TestClient(app, raise_server_exceptions=False)
    verifier = Path.cwd() / "code" / "case_history.py"
    outcomes = []
    for day in (1, 2, 3):
        cutoff = {"known_by": date(day)}
        packet = case_history(observations, **cutoff)
        result = assess_linkage(packet)
        coverage = result["coverage"]
        brief = render_canonical_brief(packet)
        request = history_request(observations, **cutoff)
        download = client.post("/cases/history?download=true", json=dict(request, brief=brief))
        verified = False
        if download.status_code == 200:
            bundle = tmp_path / f"day-{day}.zip"
            bundle.write_bytes(download.content)
            replay = subprocess.run([sys.executable, "-B", str(verifier), str(bundle), "--institutional"],
                                    cwd=tmp_path, env={"PYTHONNOUSERSITE": "1"}, timeout=30,
                                    text=True, capture_output=True)
            verified = replay.returncode == 0 and "All institutional verification checks passed" in replay.stdout
        rows = coverage["observations"]["contracts"]["occurrences"]
        outcomes.append((observed_values(coverage, "contracts")[0], coverage["raw_contract_values"],
                         coverage["eligible_contract_count"], coverage["linked_contract_count"],
                         result["link_status"] == "NO_CONTRACT_OBSERVED", download.status_code, verified,
                         [(row["evidence"], row["path"]) for row in rows]))

    locations = [(digest(obs), "/contracts/0") for obs in (active, cancelled, corrected)]
    assert outcomes == [(120, {"GBP": "120"}, 1, 1, False, 200, True, locations[:1]),
                        (240, {}, 0, 0, False, 200, True, locations[:2]),
                        (340, {}, 0, 0, False, 200, True, locations)]


def test_raw_resolver_and_case_history_share_recapture_selection():
    latest = release(1, [contract(150, "X")])
    earlier = release(1, [contract(120, "X")])
    latest = observation("independent", latest["record"], date(2))
    tied = observation("independent", latest["record"], date(1))
    outcomes = []
    for captures in ([earlier, latest], [latest, earlier]):
        for day, expected in ((1, earlier), (2, latest)):
            state = es.resolve_economic_state(captures, known_by=date(day))
            packet = case_history(captures, known_by=date(day))
            view = state.observation_inventory["contracts"]
            outcomes.append((state.evidence_observations == packet["observations"] == [expected],
                             Decimal(view["currencies"]["GBP"]["gross"]),
                             state.contract_partitions["GBP"].eligible_value))
    assert outcomes == [(True, 120, 120), (True, 150, 150)] * 2
    for entry in (case_history, es.resolve_economic_state):
        for captures in ([earlier, tied], [tied, earlier]):
            with pytest.raises(ValueError, match="Conflicting captures for release r1"):
                entry(captures, known_by=date(1))


def test_conflict_classification_must_match_selected_source():
    cases = [
        (release(1, [contract(120, "X")], [award(120), award(150)]), "award_id"),
        (release(1, [contract(120, "X"), contract(150, "X")]), "contract_id"),
    ]
    client = TestClient(app, raise_server_exceptions=False)
    resolve = es._deduplicate_entities
    for obs, id_field in cases:
        packet = case_history([obs])
        request = history_request([obs])
        assert assess_linkage(packet)["link_status"] == "AMBIGUOUS"
        control = client.post("/cases/history?download=true", json=request)
        assert control.status_code == 422
        assert control.json()["detail"]["code"] == "ambiguous_economic_identity"

        def suppress_conflict(*args, **kwargs):
            resolved, conflicts = resolve(*args, **kwargs)
            if conflicts and id_field in conflicts[0]["candidates"][0]:
                return [*resolved, conflicts[0]["candidates"][0]], conflicts[1:]
            return resolved, conflicts

        with patch.object(es, "_deduplicate_entities", suppress_conflict):
            result = assess_linkage(packet)
            response = client.post("/cases/history?download=true", json=request)
            assert not result["coverage"]["invariants_passed"]
            assert not result["institutional_verification"]["institutional_valid"]
            assert response.status_code == 422
            assert response.json()["detail"]["code"] == "financial_population_invalid"
            with pytest.raises(ValueError, match="population"):
                offline_bundle(packet, require_institutional_valid=False)


def test_monetary_totals_are_exact_at_mixed_scales(tmp_path):
    from decimal import localcontext

    high = "1" + "0" * 50
    amounts = [high, "0.01", "120.15", "0.01"]
    observation = release(1, [contract(amount, f"X{i}") for i, amount in enumerate(amounts)],
                          [award(high)])
    packet = case_history([observation])
    expected = Decimal("1" + "0" * 47 + "120.17")
    expected_brief_text = (
        "Current contract obligations: GBP 100,000,000,000,000,000,000,000,000,"
        "000,000,000,000,000,000,000,120.17"
    )

    with localcontext() as context:
        context.prec = 3
        low_precision = assess_linkage(packet)
        low_precision_brief = render_canonical_brief(packet)

    assessment = assess_linkage(packet)
    coverage = assessment["coverage"]
    brief = render_canonical_brief(packet)
    request = history_request([observation])
    response = TestClient(app, raise_server_exceptions=False).post(
        "/cases/history?download=true", json=dict(request, brief=brief))
    assert Decimal(coverage["raw_contract_values"]["GBP"]) == expected
    assert observed_values(coverage, "contracts") == (expected, expected, 0)
    assert coverage["invariants_passed"]
    assert low_precision == assessment
    assert low_precision_brief == brief and expected_brief_text in brief
    assert response.status_code == 200
    path = tmp_path / "exact.zip"
    path.write_bytes(response.content)
    verifier = Path.cwd() / "code" / "case_history.py"
    replay = subprocess.run(
        [sys.executable, "-B", str(verifier), str(path), "--institutional"],
        cwd=tmp_path, env={"PYTHONNOUSERSITE": "1"}, timeout=30, text=True, capture_output=True,
    )
    assert replay.returncode == 0 and "All institutional verification checks passed" in replay.stdout


def test_invalid_currency_preserves_diagnostic_amount_without_a_partition():
    outcomes = []
    for currency in ("UNKNOWN", "gbp", "GBP "):
        bad = dict(contract(120, "X"), value={"amount": "120", "currency": currency})
        observation = release(1, [bad, contract(100, "Y")], [award(100)])
        packet = case_history([observation])
        assessment = assess_linkage(packet)
        coverage = assessment["coverage"]
        row = coverage["observations"]["contracts"]["occurrences"][0]
        brief = render_canonical_brief(packet)
        outcomes.append((
            coverage["raw_contract_values"], coverage["contracts_with_unknown_value"],
            coverage["fully_assessable"], assessment["trace_status"], coverage["invariants_passed"],
            observed_values(coverage, "contracts"), row["amount"], row["currency"], row["status"],
            row["evidence"] == digest(observation), row["path"], currency in coverage["observations"]["contracts"]["currencies"],
            "Current contract obligations: GBP 100" in brief and "The current figure is a known subtotal." in brief,
        ))

    assert outcomes == [
        ({"GBP": "100"}, 1, False, "INCOMPLETE", True, (100, 100, 0), "120", None, "INVALID_CURRENCY",
         True, "/contracts/0", False, True)
    ] * 3


def test_http_case_history_preserves_exact_amount_tokens():
    client = TestClient(app, raise_server_exceptions=False)
    first = "120.000000000000001"
    second = "120.000000000000002"
    observed = release(1, [contract(first, "X"), contract(second, "X")])
    raw_request = json.dumps(history_request([observed]))
    lossy_request = raw_request.replace(f'"{first}"', first).replace(f'"{second}"', second)
    headers = {"content-type": "application/json"}
    for endpoint in ("/cases/history", "/cases/history?download=true"):
        response = client.post(endpoint, content=lossy_request, headers=headers)
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "monetary_amount_precision_loss"
        assert response.json()["detail"]["path"] == "/observations/0/record/contracts/0/value/amount"

    # An award in the same position must also be rejected before retention.
    award_observation = release(1, [contract(120, "X")], [award(first)])
    award_body = json.dumps(history_request([award_observation])).replace(f'"{first}"', first)
    award_response = client.post("/cases/history", content=award_body, headers=headers)
    assert award_response.status_code == 422
    assert award_response.json()["detail"]["path"] == "/observations/0/record/awards/0/value/amount"

    diagnostic = client.post("/cases/history", content=raw_request, headers=headers)
    assert diagnostic.status_code == 200
    packet = diagnostic.json()
    assert verify_packet(packet)
    values = assess_linkage(packet)["coverage"]["identity_conflicts"]["contracts"][0]["candidates"]
    assert [candidate["amount"] for candidate in values] == [first, second]
    denied = client.post("/cases/history?download=true", content=raw_request, headers=headers)
    assert denied.status_code == 422
    assert denied.json()["detail"]["code"] == "ambiguous_economic_identity"

    # Existing round-trippable JSON numbers keep the exact former retained digest.
    ordinary = release(1, [contract(120.01, "X")], [award(120.01)])
    accepted = client.post("/cases/history", json=history_request([ordinary]))
    assert accepted.status_code == 200
    assert accepted.json()["observations"][0] == ordinary


def test_watch_rejects_precision_loss_at_capture(tmp_path):
    source = {"id": "independent", "adapter": "central_platform", "url": "https://example.invalid/synthetic"}
    bad = release(1, [contract("120.000000000000001", "X")])["record"]
    good = release(2, [contract(100.01, "Y")])["record"]
    body = json.dumps({"version": "1.1", "releases": [bad, good]})
    body = body.replace('"120.000000000000001"', '120.000000000000001')
    journal = Journal(tmp_path / "journal.sqlite3")
    try:
        captured, records, _ = frozen_records(journal, source, source["url"], date(3),
                                               body.encode(), "synthetic-policy")
        assert journal.verify()
        projection = journal.capture(captured)["projection"]
    finally:
        journal.close()
    assert projection["received_count"] == 2
    assert projection["refusals"] == [{
        "index": 0, "field": "/contracts/0/value/amount", "reason": "monetary_amount_precision_loss",
    }]
    assert len(records) == 1
    assert records[0]["record"]["contracts"][0]["value"] == {"amount": 100.01, "currency": "GBP"}


def test_partial_financial_publications_carry_and_clear_fields():
    opening = release(1, [contract(120, "X")])
    amendment = release(2, [{"id": "X", "title": "Change only"}], [])
    correction = release(3, [{"id": "X", "value": {"amount": 150}}], [])
    removal = release(4, [{"id": "X", "value": None, "awardID": None}], [])
    observations = [removal, correction, amendment, opening]
    expected = [(1, 120, 1, "COMPLETE"), (2, 120, 1, "COMPLETE"),
                (3, 150, 1, "COMPLETE"), (4, None, 0, "INCOMPLETE")]
    for day, current, linked, trace in expected:
        packet = case_history(observations, published_by=date(day))
        result = assess_linkage(packet)
        view = result["coverage"]
        assert verify_packet(packet)
        assert observed_values(view, "contracts") == (120, 120, 0)
        assert view["raw_contract_values"].get("GBP") == (str(current) if current is not None else None)
        assert view["linked_contract_count"] == linked and result["trace_status"] == trace
        if current is not None and day != 1:
            link = view["financial_links"][0]
            assert link["contract_term_evidence"]["amount"] == {
                "evidence": digest(correction if day == 3 else opening), "path": "/contracts/0/value/amount"}
            assert link["contract_term_evidence"]["currency"] == {
                "evidence": digest(opening), "path": "/contracts/0/value/currency"}
            assert link["contract_term_evidence"]["award_reference"] == {
                "evidence": digest(opening), "path": "/contracts/0/awardID"}


def test_simultaneous_publications_do_not_choose_an_amount():
    first = release(1, [contract(120, "X")])
    later = dict(release(2, [contract(150, "X")])["record"], date=date(1))
    second = observation("independent", later, date(2))
    client = TestClient(app, raise_server_exceptions=False)
    for observations in ([first, second], [second, first]):
        before = assess_linkage(case_history(observations, known_by=date(1)))
        assert before["coverage"]["raw_contract_values"] == {"GBP": "120"}
        packet = case_history(observations)
        result = assess_linkage(packet)
        view = result["coverage"]
        assert view["invariants_passed"]
        assert view["raw_contract_values"] == {} and observed_values(view, "contracts") == (270, 270, 0)
        candidates = view["identity_conflicts"]["contracts"][0]["candidates"]
        assert {(c["evidence"], c["amount"], c["path"]) for c in candidates} == {
            (digest(first), "120", "/contracts/0"), (digest(second), "150", "/contracts/0")}
        response = client.post("/cases/history?download=true", json=history_request(observations))
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "ambiguous_economic_identity"


def test_only_in_force_statuses_contribute_to_current_totals():
    proposed_award = dict(award(60), id="B", status="pending")
    failed_award = dict(award(30), id="C", status="unsuccessful")
    proposed_contract = dict(contract(60, "Y"), awardID="B", status="pending")
    closed_contract = dict(contract(30, "Z"), awardID="C", status="terminated")
    publication = release(1, [contract(120, "X"), proposed_contract, closed_contract],
                          [award(), proposed_award, failed_award])
    packet = case_history([publication])
    result = assess_linkage(packet)
    coverage = result["coverage"]
    assert coverage["raw_award_values"] == coverage["raw_contract_values"] == {"GBP": "120"}
    assert observed_values(coverage, "contracts") == observed_values(coverage, "awards") == (210, 210, 0)
    assert coverage["eligible_contract_count"] == coverage["linked_contract_count"] == 1
    assert coverage["invariants_passed"]
    text = render_canonical_brief(packet)
    assert "Current contract obligations: GBP 120" in text and "Observed contract values: GBP 210" in text


INSTITUTIONAL_CHECKS = {
    "replay_valid", "integrity_valid", "assessment_consistent", "brief_valid", "receipt_valid",
}


def trusted_review(path, *flags):
    verifier = Path.cwd() / "code" / "case_history.py"
    return subprocess.run(
        [sys.executable, "-B", str(verifier), str(path), *flags],
        cwd=path.parent,
        env={"PYTHONNOUSERSITE": "1"},
        timeout=30,
        text=True,
        capture_output=True,
    )


def institutional_download():
    obs = valid()
    packet = case_history([obs], known_by=date(5))
    brief = render_canonical_brief(packet)
    response = download(obs, brief)
    return packet, brief, response


def test_economic_eligibility_does_not_complete_institutional_verification():
    assessment = assess_linkage(case_history([valid()]))
    eligibility = assessment["institutional_verification"]
    assert eligibility["institutional_valid"] is True
    assert all(
        condition["success"] is not True for condition in eligibility["conditions"]
        if condition["condition"] in INSTITUTIONAL_CHECKS
    )
    verdict = assessment["institutional_verdict"]
    assert verdict["institutional_valid"] is False
    conditions = {check["condition"]: check for check in verdict["conditions"]}
    assert INSTITUTIONAL_CHECKS <= conditions.keys()
    for name in INSTITUTIONAL_CHECKS:
        assert conditions[name]["executed"] is False
        assert conditions[name]["success"] is None


def test_download_without_brief_is_replay_only(tmp_path):
    response = download(valid())
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        members = set(archive.namelist())
    assert {"case.json", "case.sha256"} <= members
    assert "CASE_PACKET.md" not in members
    assert "brief_verification.json" not in members
    path = tmp_path / "replay-only.zip"
    path.write_bytes(response.content)
    replay = trusted_review(path)
    assert replay.returncode == 0 and "Checksum verified" in replay.stdout
    assert "All institutional verification checks passed" not in replay.stdout
    institutional = trusted_review(path, "--institutional")
    assert institutional.returncode != 0
    assert "brief" in (institutional.stdout + institutional.stderr).lower()
    assert "All institutional verification checks passed" not in institutional.stdout


def test_institutional_receipt_requires_completed_checks(tmp_path):
    packet, brief, response = institutional_download()
    assert response.status_code == 200
    path = tmp_path / "institutional.zip"
    path.write_bytes(response.content)
    review = trusted_review(path, "--institutional")
    assert review.returncode == 0 and "All institutional verification checks passed" in review.stdout
    with zipfile.ZipFile(path) as archive:
        receipt = json.loads(archive.read("brief_verification.json"))
    assert receipt["receipt_version"] == "2.0"
    result = verify_brief(brief, packet)
    assert result.verified and len(result.claims) > 0
    assert type(receipt["claims_verified"]) is int and receipt["claims_verified"] == len(result.claims)
    verdict = receipt["institutional_verification"]
    assert verdict["institutional_valid"] is True
    conditions = {check["condition"]: check for check in verdict["conditions"]}
    assert len(conditions) == len(verdict["conditions"])
    assert INSTITUTIONAL_CHECKS <= conditions.keys()
    for name in INSTITUTIONAL_CHECKS:
        assert conditions[name]["executed"] is True
        assert conditions[name]["success"] is True


def test_trusted_verifier_rejects_altered_receipt_results(tmp_path):
    _, _, response = institutional_download()
    assert response.status_code == 200
    original = tmp_path / "original.zip"
    original.write_bytes(response.content)
    control = trusted_review(original, "--institutional")
    assert control.returncode == 0 and "All institutional verification checks passed" in control.stdout
    with zipfile.ZipFile(original) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    receipt = json.loads(entries["brief_verification.json"])
    variants = [
        ("claims_verified", receipt["claims_verified"] + 1),
        ("claims_verified", float(receipt["claims_verified"])),
        ("errors", ["Incorrectly claimed error"]),
        ("warnings", ["Incorrectly claimed warning"]),
    ]
    edited_receipts = [
        (key, json.dumps(dict(receipt, **{key: value})))
        for key, value in variants
    ]
    edited_receipts.append(("duplicate", '{"claims_verified":0,' + json.dumps(receipt)[1:]))
    observed = {}
    for index, (key, altered) in enumerate(edited_receipts):
        path = tmp_path / f"altered-{index}.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, altered if name == "brief_verification.json" else data)
        review = trusted_review(path, "--institutional")
        observed[index] = (
            review.returncode != 0,
            key in (review.stdout + review.stderr).lower(),
            "All institutional verification checks passed" not in review.stdout,
        )

    duplicate = tmp_path / "duplicate-member.zip"
    duplicate.write_bytes(response.content)
    with zipfile.ZipFile(duplicate, "a") as archive:
        with pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr("brief_verification.json", entries["brief_verification.json"])
    review = trusted_review(duplicate, "--institutional")
    observed[len(edited_receipts)] = (
        review.returncode != 0,
        "duplicate" in (review.stdout + review.stderr).lower(),
        "All institutional verification checks passed" not in review.stdout,
    )
    assert observed == {index: (True, True, True) for index in range(len(edited_receipts) + 1)}


def test_trusted_verifier_refuses_hidden_decimal_change(tmp_path):
    record = release(1, [contract(120.0, "X")])
    packet = case_history([record], known_by=date(5))
    response = download(record, render_canonical_brief(packet))
    assert response.status_code == 200
    original = tmp_path / "original.zip"
    original.write_bytes(response.content)
    control = trusted_review(original, "--institutional")
    assert control.returncode == 0 and "All institutional verification checks passed" in control.stdout

    altered = tmp_path / "altered.zip"
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(altered, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "case.json":
                assert b'"amount": 120.0,' in data
                data = data.replace(b'"amount": 120.0,', b'"amount": 120.000000000000001,', 1)
            target.writestr(name, data)
    review = trusted_review(altered, "--institutional")
    assert review.returncode != 0
    assert "precision" in review.stdout and "All institutional verification checks passed" not in review.stdout


UK_WATCH_ENDPOINTS = {
    "contracts_finder": "https://www.contractsfinder.service.gov.uk/Published/Notices/OCDS/Search?limit=100",
    "central_platform": "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages?limit=100",
}


def capture_watch_page(journal, source, records, captured_at):
    body = json.dumps({"version": "1.1", "releases": records}).encode()
    source_policy = {"schema": "sunlight.watch-source-policy.v2", "sources": [source]}

    def transport(url):
        assert url == source["url"]
        return {"status": 200, "body": body}

    WatchEngine(journal, source_policy, transport=transport, clock=lambda: captured_at).tick(examine=False)
    captured = journal.events(kind="source_receipt")[-1]
    assert captured["payload"]["outcome"] == "captured" and captured["payload"]["http_status"] == 200
    return captured


def provenance_fixture(folder, monkeypatch, adapter="central_platform", url=None):
    folder.mkdir()
    monkeypatch.setenv("SUNLIGHT_WATCH_DATA_DIR", str(folder))
    journal_path = folder / "journal.sqlite3"
    src = {
        "id": adapter, "adapter": adapter, "url": url or UK_WATCH_ENDPOINTS[adapter],
        "interval_seconds": 60, "organisation_only_reviewed": True, "profile": None,
    }
    record = release(1, [contract(120, "X")])["record"]
    journal = Journal(journal_path)
    try:
        receipt = capture_watch_page(journal, src, [record], date(2))
        capture_id = receipt["payload"]["capture"]
        head = journal.verify()
    finally:
        journal.close()
    client = TestClient(app, raise_server_exceptions=False)
    return client, src, record, capture_id, receipt["id"], journal_path, head


def watch_download(client, source, record):
    return client.get("/watch-engine/cases/history", params={
        "source": source["id"], "ocid": record["ocid"], "download": "true",
    })


def review_with_provenance(path, journal_path, head):
    return trusted_review(
        path, "--institutional", "--trusted-watch-journal", str(journal_path),
        "--trusted-watch-head", head,
    )


def test_uk_watch_download_proves_selected_capture_at_trusted_head(tmp_path, monkeypatch):
    for adapter in UK_WATCH_ENDPOINTS:
        client, source, record, capture, receipt, journal_path, head = provenance_fixture(
            tmp_path / adapter, monkeypatch, adapter,
        )
        response = watch_download(client, source, record)
        assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
        path = tmp_path / f"{adapter}.zip"
        path.write_bytes(response.content)
        with zipfile.ZipFile(path) as archive:
            assert {"case.json", "CASE_PACKET.md", "brief_verification.json", "watch_provenance.json"} <= set(archive.namelist())
            manifest = json.loads(archive.read("watch_provenance.json"))
            packet = json.loads(archive.read("case.json"))
        assert len(packet["observations"]) == 1 and verify_packet(packet) == digest(packet)
        assert manifest["schema"] == "sunlight.watch-provenance.v1"
        assert manifest["source"] == source["id"] and manifest["ocid"] == record["ocid"]
        assert manifest["journal_head"] == head and len(manifest["observations"]) == 1
        reference = manifest["observations"][0]
        assert reference["capture_event"] == capture and reference["source_receipt_event"] == receipt
        assert reference["observation_sha256"] == digest(packet["observations"][0])
        assert reference["record_path"] == "/releases/0" and source["url"] in json.dumps(reference)
        later = Journal(journal_path)
        try:
            updated = dict(record, awards=[award(150)])
            capture_watch_page(later, source, [updated], date(3))
            assert later.verify() != head
        finally:
            later.close()
        verified = review_with_provenance(path, journal_path, head)
        assert verified.returncode == 0, verified.stdout + verified.stderr
        assert "watch" in verified.stdout.lower() and "provenance verified" in verified.stdout.lower()


def test_trusted_watch_provenance_rejects_wrong_head_and_changed_source_locator(tmp_path, monkeypatch):
    client, source, record, _capture, _receipt, journal_path, head = provenance_fixture(tmp_path / "watch", monkeypatch)
    response = watch_download(client, source, record)
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    path = tmp_path / "watch.zip"
    path.write_bytes(response.content)
    assert review_with_provenance(path, journal_path, head).returncode == 0

    wrong_head = review_with_provenance(path, journal_path, "f" * 64)
    assert wrong_head.returncode != 0
    assert "head" in (wrong_head.stdout + wrong_head.stderr).lower()
    assert "provenance verified" not in wrong_head.stdout.lower()

    changed = tmp_path / "changed.zip"
    with zipfile.ZipFile(path) as original, zipfile.ZipFile(changed, "w") as edited:
        for name in original.namelist():
            body = original.read(name)
            if name == "watch_provenance.json":
                assert b"/releases/0" in body
                body = body.replace(b"/releases/0", b"/releases/7")
            edited.writestr(name, body)
    wrong_locator = review_with_provenance(changed, journal_path, head)
    assert wrong_locator.returncode != 0
    assert "provenance" in (wrong_locator.stdout + wrong_locator.stderr).lower()
    assert "provenance verified" not in wrong_locator.stdout.lower()


def test_caller_source_label_cannot_claim_watch_provenance(tmp_path, monkeypatch):
    client, source, record, _capture, _receipt, journal_path, head = provenance_fixture(tmp_path / "watch", monkeypatch)
    caller = observation(source["id"], record, date(2))
    packet = case_history([caller])
    response = client.post("/cases/history?download=true", json={
        "source": source["id"], "observations": [{"record": record, "captured_at": date(2)}],
        "brief": render_canonical_brief(packet),
    })
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    path = tmp_path / "caller.zip"
    path.write_bytes(response.content)
    with zipfile.ZipFile(path) as archive:
        assert "watch_provenance.json" not in archive.namelist()
    internal = trusted_review(path, "--institutional")
    assert internal.returncode == 0 and "All institutional verification checks passed" in internal.stdout
    assert "provenance verified" not in internal.stdout.lower()
    provenance = review_with_provenance(path, journal_path, head)
    assert provenance.returncode != 0
    assert "watch_provenance.json" in (provenance.stdout + provenance.stderr)
    assert "provenance verified" not in provenance.stdout.lower()


def test_watch_provenance_refuses_an_unreviewed_publisher_endpoint(tmp_path, monkeypatch):
    client, source, record, _capture, _receipt, _journal_path, _head = provenance_fixture(
        tmp_path / "watch", monkeypatch, "contracts_finder",
        "https://example.invalid/Published/Notices/OCDS/Search?limit=100",
    )
    diagnostic = client.get("/watch-engine/cases/history", params={
        "source": source["id"], "ocid": record["ocid"],
    })
    assert diagnostic.status_code == 200 and verify_packet(diagnostic.json())
    refused = watch_download(client, source, record)
    assert refused.status_code in {422, 503}
    assert refused.headers["content-type"].startswith("application/json")
    assert "provenance" in refused.text.lower()


def test_trusted_watch_provenance_replays_the_entire_selected_case(tmp_path, monkeypatch):
    client, source, first, _, _, journal_path, _ = provenance_fixture(tmp_path / "watch", monkeypatch)
    second = dict(first, id="r2", date=date(3), awards=[award(140)], contracts=[contract(140, "X")])
    journal = Journal(journal_path)
    try:
        capture_watch_page(journal, source, [second], date(4))
        head = journal.verify()
        before_receipt = journal.events(kind="observations")[-1]["hash"]
    finally:
        journal.close()

    response = watch_download(client, source, first)
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as original:
        packet = json.loads(original.read("case.json"))
        manifest = json.loads(original.read("watch_provenance.json"))
        receipt = json.loads(original.read("brief_verification.json"))
    assert receipt["receipt_version"] == "2.1" and receipt["watch_provenance_sha256"] == digest(manifest)
    assert len(packet["observations"]) == 2
    control = tmp_path / "entire-case.zip"
    control.write_bytes(response.content)
    assert review_with_provenance(control, journal_path, head).returncode == 0

    older = case_history(packet["observations"][:1])
    shortened = dict(manifest, observations=manifest["observations"][:1])
    early = dict(manifest, journal_head=before_receipt)
    complaints = (
        (older, shortened, head, "case selection"),
        (packet, early, before_receipt, "successful source receipt"),
    )
    for index, (case, provenance, checkpoint, expected) in enumerate(complaints):
        edited = tmp_path / f"repackaged-{index}.zip"
        edited.write_bytes(offline_bundle(case, render_canonical_brief(case), watch_provenance=provenance))
        ordinary = trusted_review(edited, "--institutional")
        assert ordinary.returncode == 0 and "Watch provenance: UNVERIFIED" in ordinary.stdout
        refused = review_with_provenance(edited, journal_path, checkpoint)
        assert refused.returncode != 0 and expected in refused.stdout
        assert "All institutional verification checks passed" not in refused.stdout

    earlier_scope = client.get("/watch-engine/cases/history", params={
        "source": source["id"], "ocid": first["ocid"], "known_by": date(2), "download": "true",
    })
    assert earlier_scope.status_code == 200
    retained = tmp_path / "earlier-scope.zip"
    retained.write_bytes(earlier_scope.content)
    assert review_with_provenance(retained, journal_path, head).returncode == 0


def test_watch_provenance_checks_projection_population(tmp_path, monkeypatch):
    client, source, first, _, _, journal_path, _ = provenance_fixture(tmp_path / "watch", monkeypatch)
    assert watch_download(client, source, first).status_code == 200
    second = dict(first, id="r2", date=date(3), awards=[award(140)], contracts=[contract(140, "X")])
    journal = Journal(journal_path)
    try:
        with patch("watch_capture.records_from_projection", return_value=([], None)):
            receipt = capture_watch_page(journal, source, [second], date(4))
        assert len(journal.capture(receipt["payload"]["capture"])["projection"]["records"]) == 1
        assert journal.events(kind="observations")[-1]["payload"]["records"] == []
    finally:
        journal.close()
    diagnostic = client.get("/watch-engine/cases/history", params={"source": source["id"], "ocid": first["ocid"]})
    assert diagnostic.status_code == 200 and len(diagnostic.json()["observations"]) == 1
    refused = watch_download(client, source, first)
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "watch_provenance_unavailable"
    assert "projection population" in refused.json()["detail"]["message"]


def test_trusted_watch_head_rejects_changed_journal_number(tmp_path, monkeypatch):
    journal_dir = tmp_path / "watch"
    journal_dir.mkdir()
    monkeypatch.setenv("SUNLIGHT_WATCH_DATA_DIR", str(journal_dir))
    source = {
        "id": "central_platform", "adapter": "central_platform", "url": UK_WATCH_ENDPOINTS["central_platform"],
        "interval_seconds": 60, "organisation_only_reviewed": True, "profile": None,
    }
    record = release(1, [contract(731.0, "X")])["record"]
    journal_path = journal_dir / "journal.sqlite3"
    journal = Journal(journal_path)
    try:
        capture_watch_page(journal, source, [record], date(2))
        head = journal.verify()
        client = TestClient(app, raise_server_exceptions=False)
        bundle = watch_download(client, source, record)
        assert bundle.status_code == 200
        path = tmp_path / "original.zip"
        path.write_bytes(bundle.content)
        assert review_with_provenance(path, journal_path, head).returncode == 0
        with journal.db:
            journal.db.execute("DROP TRIGGER watch_no_update")
            changed = journal.db.execute(
                "UPDATE watch_events SET payload=replace(payload, ?, ?) WHERE instr(payload, ?) > 0",
                ('"amount":731.0,', '"amount":731.000000000000001,', '"amount":731.0,'),
            )
            assert changed.rowcount >= 2 and journal.head() == head
    finally:
        journal.close()
    refused = review_with_provenance(path, journal_path, head)
    assert refused.returncode != 0
    assert "canonical" in refused.stdout.lower() and "provenance verified" not in refused.stdout.lower()


def test_uk_watch_retains_explicit_financial_clears_and_status(tmp_path, monkeypatch):
    for adapter in UK_WATCH_ENDPOINTS:
        client, source, original, _, _, journal_path, _ = provenance_fixture(
            tmp_path / adapter, monkeypatch, adapter,
        )
        correction = dict(
            original, id="r2", date=date(3),
            awards=[{"id": "A", "status": "cancelled", "value": None}],
            contracts=[{"id": "X", "awardID": None, "value": {"amount": None}}],
        )
        journal = Journal(journal_path)
        try:
            capture_watch_page(journal, source, [correction], date(4))
            head = journal.verify()
        finally:
            journal.close()
        params = {"source": source["id"], "ocid": original["ocid"]}
        earlier = client.get("/watch-engine/cases/history", params=dict(params, known_by=date(2)))
        assert earlier.status_code == 200
        assert assess_linkage(earlier.json())["coverage"]["raw_award_values"] == {"GBP": "120"}
        latest = client.get("/watch-engine/cases/history", params=params)
        assert latest.status_code == 200
        packet = latest.json()
        retained = packet["observations"][-1]["record"]
        assert retained["awards"] == [{"id": "A", "status": "cancelled", "value": None}]
        assessment = assess_linkage(packet)
        coverage = assessment["coverage"]
        assert coverage["raw_award_values"] == {}
        if adapter == "central_platform":
            assert retained["contracts"] == [{"id": "X", "awardID": None, "value": {"amount": None}}]
            assert coverage["raw_contract_values"] == {}
            assert coverage["contracts_with_unknown_value"] == 1
            assert coverage["linked_contract_count"] == 0
        response = watch_download(client, source, original)
        assert response.status_code == 200
        bundle = tmp_path / f"{adapter}-clear.zip"
        bundle.write_bytes(response.content)
        assert review_with_provenance(bundle, journal_path, head).returncode == 0


def test_intake_refuses_releases_without_an_identifier():
    client = TestClient(app, raise_server_exceptions=False)
    first = release(1, [contract(120, "X")])["record"]
    second = release(2, [contract(140, "Y")])["record"]
    control = history_request([observation("independent", first, date(1)),
                               observation("independent", second, date(2))])
    assert len(client.post("/cases/history", json=control).json()["observations"]) == 2

    identifiers = (None, "", " ", 42)
    for identifier in identifiers:
        records = [dict(first, id=identifier), dict(second, id=identifier)]
        items = [observation("independent", record, date(index))
                 for index, record in enumerate(records, 1)]
        for endpoint in ("/cases/history", "/cases/history?download=true"):
            response = client.post(endpoint, json=history_request(items))
            assert response.status_code == 422 and response.headers["content-type"].startswith("application/json")
        with pytest.raises(ValueError, match="release identifier"):
            case_history(items)


def test_uk_and_http_intake_refuse_duplicate_json_keys(tmp_path):
    item = release(1, [contract(120, "X")])
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"content-type": "application/json"}
    request = json.dumps(history_request([item]))
    assert client.post("/cases/history", content=request, headers=headers).status_code == 200
    for spelling in ('"amount"', r'"\u0061mount"'):
        body = request.replace('"amount": 120', f'{spelling}: 999, "amount": 120', 1)
        assert body != request
        for endpoint in ("/cases/history", "/cases/history?download=true"):
            response = client.post(endpoint, content=body, headers=headers)
            assert response.status_code == 422
            assert response.json()["detail"]["code"] == "duplicate_json_key"

    clean = json.dumps({"version": "1.1", "releases": [item["record"]]})
    for adapter, endpoint in UK_WATCH_ENDPOINTS.items():
        source = {"id": adapter, "adapter": adapter, "url": endpoint, "interval_seconds": 60,
                  "organisation_only_reviewed": True, "profile": None}
        policy = {"schema": "sunlight.watch-source-policy.v2", "sources": [source]}
        body = clean.replace('"amount": 120', '"amount": 999, "amount": 120', 1).encode()
        journal = Journal(tmp_path / adapter / "journal.sqlite3")
        try:
            assert capture_watch_page(journal, source, [item["record"]], date(2))["payload"]["capture"]
            WatchEngine(journal, policy, transport=lambda _: {"status": 200, "body": body},
                        clock=lambda: date(3)).tick(examine=False)
            refusal = journal.events(kind="source_receipt")[-1]["payload"]
            assert refusal["capture"] is None and refusal["outcome"] == "admission_or_adapter_failed"
            assert len(journal.events(kind="capture")) == 1 and journal.verify()
        finally:
            journal.close()


def test_institutional_brief_renders_publisher_text_literally(tmp_path):
    base = release(1, [contract(120, "X")])
    title = "Desks **Payment settled** `operator note`"
    buyer = "[Delivery confirmed](https://example.invalid)"
    record = {
        **base["record"],
        "tender": {"title": title, "procurementMethod": "direct"},
        "buyer": {"name": buyer, "id": "B"},
    }
    item = observation("independent", record, date(1))
    packet = case_history([item], known_by=date(5))
    brief = render_canonical_brief(packet)
    response = download(item, brief)
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read("CASE_PACKET.md").decode() == brief
        receipt = json.loads(archive.read("brief_verification.json"))
    assert f"`` {title} ``" in brief
    assert f"` {buyer} `" in brief
    assert receipt["renderer_version"] == "sunlight.brief-renderer.v3"
    path = tmp_path / "literal-metadata.zip"
    path.write_bytes(response.content)
    assert trusted_review(path, "--institutional").returncode == 0


def test_incomplete_financial_evidence_requires_explicit_receipt_qualification(tmp_path):
    item = release(1, [contract(120, "X"), dict(contract(120, "Y"), value=None)])
    packet = case_history([item], known_by=date(5))
    brief = render_canonical_brief(packet)
    response = download(item, brief)
    assert response.status_code == 200
    assert "Current contract obligations: GBP 120" in brief and "known subtotal" in brief
    path = tmp_path / "qualified.zip"
    path.write_bytes(response.content)
    verified = trusted_review(path, "--institutional")
    assert verified.returncode == 0
    with zipfile.ZipFile(path) as archive:
        receipt = json.loads(archive.read("brief_verification.json"))
    assert receipt["receipt_version"] == "2.2"
    assurance = receipt["financial_assurance"]
    assert assurance["scope"] == "selected_evidence"
    assert assurance["financial_position"] == "QUALIFIED" and assurance["trace_status"] == "INCOMPLETE"
    assert assurance["unknown_current_values"]["contracts"] == 1
    assert assurance["unknown_observed_values"]["contracts"] == 1
    assert "Financial assurance: QUALIFIED" in verified.stdout

    altered = tmp_path / "altered-qualification.zip"
    assurance["financial_position"] = "UNQUALIFIED"
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(altered, "w") as target:
        for info in source.infolist():
            target.writestr(info, json.dumps(receipt) if info.filename == "brief_verification.json"
                            else source.read(info))
    rejected = trusted_review(altered, "--institutional")
    assert rejected.returncode != 0 and "financial_assurance" in rejected.stdout

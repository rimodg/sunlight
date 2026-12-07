"""Independent synthetic acceptance cases. Expected amounts come from the inputs."""
import io
import subprocess
import sys
import zipfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import economic_state as es
from api import app
from brief_verify import render_canonical_brief
from case_history import case_history, observation, offline_bundle
from linkage_assessment import assess_linkage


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

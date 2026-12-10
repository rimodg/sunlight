"""Check versioned replay with genuine historical and current synthetic archives."""
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from brief_verify import render_canonical_brief
from case_history import case_history, observation, offline_bundle


BASELINE = "a763194b427169492897d69c594261c461622c0c"
PHASE1A = "16a6195e18d6065a19475af42d399c645fbc3b1b"
PHASE1A_CLOSURE = "e964f5a7e91a80b1e1e1f978ef513db64093a4fc"
PHASE1B_PROVENANCE = "4f2bbde5185f911e3460da322f0da3cacbc97847"
ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "case_history.py", "award_finance.py", "evidence_reference.py", "watch_identity.py",
    "watch_journal.py", "brief_verify.py", "linkage_assessment.py", "monetary.py",
    "economic_state.py", "financial_observation.py",
)
TIMESTAMP = "2026-04-01T12:00:00Z"
STANDALONE_ENV = {"PYTHONNOUSERSITE": "1"}
BUILD_LEGACY = """
import json, sys
from pathlib import Path
from brief_verify import render_canonical_brief
from case_history import case_history, observation, offline_bundle

record = json.load(sys.stdin)
packet = case_history([observation("independent", record, record["date"])])
Path(sys.argv[1]).write_bytes(offline_bundle(packet, render_canonical_brief(packet)))
"""


def value(amount):
    return {"amount": amount, "currency": "GBP"}


def award(identifier, amount):
    return {"id": identifier, "status": "active", "date": TIMESTAMP,
            "suppliers": [{"id": "S", "name": "Supplier S"}], "value": value(amount)}


def contract(amount):
    return {"id": "X", "awardID": "B", "status": "active", "value": value(amount)}


def release(awards, contracts):
    return {"ocid": "ocds-institutional-compatibility", "id": "r1", "date": TIMESTAMP,
            "tag": ["award", "contract"], "language": "en", "awards": awards,
            "contracts": contracts, "buyer": {"id": "R", "name": "Buyer R"},
            "tender": {"id": "T", "title": "Desks", "procurementMethod": "direct"}}


@pytest.fixture(scope="module")
def trusted_verifiers(tmp_path_factory):
    baseline = tmp_path_factory.mktemp("baseline-verifier")
    current = tmp_path_factory.mktemp("current-verifier")
    for name in MODULES:
        (baseline / name).write_bytes(subprocess.check_output(
            ["git", "show", f"{BASELINE}:code/{name}"], cwd=ROOT,
        ))
        (current / name).write_bytes((ROOT / "code" / name).read_bytes())
    return baseline, current


def verify(implementation, archive, *flags):
    return subprocess.run(
        [sys.executable, "-B", "case_history.py", str(archive), *flags],
        cwd=implementation, env=STANDALONE_ENV, capture_output=True, text=True, timeout=30,
    )


def legacy_archive(implementation, path, record):
    result = subprocess.run(
        [sys.executable, "-B", "-c", BUILD_LEGACY, str(path)], input=json.dumps(record),
        cwd=implementation, env=STANDALONE_ENV, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    expected = verify(implementation, path, "--institutional")
    assert expected.returncode == 0, expected.stdout + expected.stderr


def copy_historical_verifier(revision, directory):
    for name in MODULES:
        (directory / name).write_bytes(subprocess.check_output(
            ["git", "show", f"{revision}:code/{name}"], cwd=ROOT,
        ))


@pytest.fixture(scope="module", params=[
    pytest.param((BASELINE, "sunlight.linkage-assessment.v2"), id="assessment-v2"),
    pytest.param((PHASE1A, "sunlight.linkage-assessment.v3"), id="assessment-v3"),
    pytest.param((PHASE1A_CLOSURE, "sunlight.linkage-assessment.v4"), id="assessment-v4"),
])
def genuine_historical_archive(request, tmp_path_factory):
    revision, expected_profile = request.param
    checkout = tmp_path_factory.mktemp("historical-verifier")
    copy_historical_verifier(revision, checkout)

    archive = checkout / "genuine.zip"
    legacy_archive(checkout, archive, release([award("B", 100)], [contract(100)]))
    with zipfile.ZipFile(archive) as bundle:
        receipt = json.loads(bundle.read("brief_verification.json"))
    assert receipt["assessment_version"] == expected_profile
    assert type(receipt["claims_verified"]) is int and receipt["claims_verified"] > 0
    assert receipt["verified"] is True and receipt["errors"] == []
    return archive, receipt


def test_trusted_verifier_accepts_unchanged_historical_archive(trusted_verifiers, genuine_historical_archive):
    _, current = trusted_verifiers
    archive, _ = genuine_historical_archive
    verified = verify(current, archive, "--institutional")

    assert verified.returncode == 0, verified.stdout + verified.stderr
    assert "All institutional verification checks passed" in verified.stdout


@pytest.mark.parametrize("edit", [
    "wrong-count", "noninteger-count", "verified", "errors", "warnings", "missing-warnings",
])
def test_trusted_verifier_rechecks_historical_receipt_results(
    trusted_verifiers, genuine_historical_archive, tmp_path, edit,
):
    _, current = trusted_verifiers
    archive, genuine_receipt = genuine_historical_archive
    receipt = dict(genuine_receipt)
    if edit == "wrong-count":
        receipt["claims_verified"] += 1
        field = "claims_verified"
    elif edit == "noninteger-count":
        receipt["claims_verified"] = float(receipt["claims_verified"])
        field = "claims_verified"
    elif edit == "verified":
        receipt["verified"] = False
        field = "verified"
    elif edit == "missing-warnings":
        del receipt["warnings"]
        field = "warnings"
    else:
        receipt[edit] = ["Altered receipt result"]
        field = edit

    edited = tmp_path / "altered.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(edited, "w") as target:
        for entry in source.namelist():
            contents = (json.dumps(receipt) if entry == "brief_verification.json" else source.read(entry))
            target.writestr(entry, contents)

    refused = verify(current, edited, "--institutional")
    output = refused.stdout + refused.stderr
    assert refused.returncode != 0, output
    assert "All institutional verification checks passed" not in output
    if field == "verified":
        assert "verified" in output or "brief verification failed" in output
    else:
        assert field in output


@pytest.mark.parametrize(("record", "should_pass"), [
    pytest.param(release([award("B", 100)], [contract(100)]), True, id="clean"),
    pytest.param(release([award("B", 100), award("B", "100.00")],
                         [contract(100), contract("100.000")]), True, id="equivalent-repeats"),
    pytest.param(release([award("A", 45), award("A", 75), award("B", 100)],
                         [contract(100)]), False, id="contradictory-award"),
    pytest.param(release([award("B", 100)], [contract(45), contract(75)]),
                 False, id="contradictory-contract"),
])
def test_trusted_verifier_rechecks_legacy_archive_assurance(trusted_verifiers, tmp_path, record, should_pass):
    baseline, current = trusted_verifiers
    path = tmp_path / "legacy.zip"
    legacy_archive(baseline, path, record)

    result = verify(current, path, "--institutional")
    if should_pass:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "All institutional verification checks passed" in result.stdout
    else:
        assert result.returncode != 0
        assert "ambiguous_economic_identity" in result.stdout, result.stdout + result.stderr
        assert "All institutional verification checks passed" not in result.stdout


def test_trusted_verifier_rejects_edited_legacy_assessment_digest(trusted_verifiers, tmp_path):
    baseline, current = trusted_verifiers
    original = tmp_path / "legacy.zip"
    legacy_archive(baseline, original, release([award("B", 100)], [contract(100)]))
    edited = tmp_path / "edited.zip"
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(edited, "w") as target:
        for name in source.namelist():
            contents = source.read(name)
            if name == "brief_verification.json":
                receipt = json.loads(contents)
                receipt["assessment_sha256"] = "0" * 64
                contents = json.dumps(receipt)
            target.writestr(name, contents)

    result = verify(current, edited, "--institutional")
    assert result.returncode != 0
    assert "assessment_sha256 mismatch" in result.stdout, result.stdout + result.stderr


def test_diagnostic_archive_preserves_brief_without_institutional_receipt(trusted_verifiers, tmp_path):
    _, current = trusted_verifiers
    record = release([award("A", 45), award("A", 75), award("B", 100)], [contract(100)])
    packet = case_history([observation("independent", record, TIMESTAMP)])
    brief = render_canonical_brief(packet)
    bundle = offline_bundle(packet, brief, require_institutional_valid=False)
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        assert archive.read("CASE_PACKET.md").decode("utf-8") == brief
        assert "brief_verification.json" not in archive.namelist()
    path = tmp_path / "diagnostic.zip"
    path.write_bytes(bundle)

    diagnostic = verify(current, path)
    assert diagnostic.returncode == 0 and "Brief verified: True" in diagnostic.stdout
    institutional = verify(current, path, "--institutional")
    assert institutional.returncode != 0
    assert "ambiguous_economic_identity" in institutional.stdout


def test_phase1a_archives_replay_with_original_amounts_and_current_assurance(trusted_verifiers, tmp_path):
    _, current = trusted_verifiers
    prior = tmp_path / "phase1a-verifier"
    prior.mkdir()
    copy_historical_verifier(PHASE1A, prior)

    clean = tmp_path / "phase1a-clean.zip"
    legacy_archive(prior, clean, release([award("B", 100)], [contract(100)]))
    accepted = verify(current, clean, "--institutional")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr

    rounded = tmp_path / "phase1a-rounded.zip"
    disputed = dict(contract("0.01"), id="Y")
    legacy_archive(prior, rounded, release([award("B", "1e50")], [contract("1e50"), disputed]))
    replay = verify(current, rounded)
    assert replay.returncode == 0 and "Brief verified: True" in replay.stdout
    refused = verify(current, rounded, "--institutional")
    assert refused.returncode != 0 and "historical_financial_position_changed" in refused.stdout


def test_phase1b_renderer_v2_replays_and_reports_the_current_qualification(trusted_verifiers, tmp_path):
    _, current = trusted_verifiers
    prior = tmp_path / "phase1b-verifier"
    prior.mkdir()
    copy_historical_verifier(PHASE1B_PROVENANCE, prior)
    for name in ("watch_provenance.py", "watch_capture.py", "watch_projection.py"):
        (prior / name).write_bytes(subprocess.check_output(
            ["git", "show", f"{PHASE1B_PROVENANCE}:code/{name}"], cwd=ROOT,
        ))

    archive = tmp_path / "historical-qualified.zip"
    unknown = dict(contract(None), id="Y")
    legacy_archive(prior, archive, release([award("B", 100)], [contract(100), unknown]))
    with zipfile.ZipFile(archive) as bundle:
        receipt = json.loads(bundle.read("brief_verification.json"))
    assert receipt["renderer_version"] == "sunlight.brief-renderer.v2"
    assert receipt["receipt_version"] == "2.0" and "financial_assurance" not in receipt

    for flags in ((), ("--require-brief",), ("--institutional",)):
        result = verify(current, archive, *flags)
        assert result.returncode == 0 and "Brief verified: True" in result.stdout, result.stdout + result.stderr
        if "--institutional" in flags:
            assert "Financial assurance: QUALIFIED" in result.stdout

"""Checks on the mechanism that decides whether acceptance actually ran."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

spec = spec_from_file_location("engineering_gate", Path(__file__).resolve().parents[1] / "scripts/engineering_gate.py")
gate = module_from_spec(spec)
spec.loader.exec_module(gate)


@pytest.mark.parametrize("violation", ["missing", "duplicate", "owner", "orphan"])
def test_invalid_traceability_is_rejected(tmp_path, violation):
    row = "G-01,case_history.case_history,test_subject,Explain this check\n"
    if violation == "owner":
        row = row.replace("case_history.case_history", "case_history.missing")
    if violation == "duplicate":
        row += row
    if violation == "missing":
        row = ""
    (tmp_path / "requirements.csv").write_text("id,owner,test,requirement\n" + row)
    name = "test_orphan" if violation == "orphan" else "test_subject"
    (tmp_path / "test_contracts.py").write_text(f"def {name}():\n    assert 2 + 2 == 4\n")
    with pytest.raises(ValueError):
        gate.requirements(tmp_path)


def test_a_green_exit_alone_is_insufficient():
    results = gate.Evidence()
    manifest = [{"test": "test_subject"}]
    assert not results.valid(manifest)
    results.calls["test_subject"] = "passed"
    assert not results.valid(manifest)
    results.assertions["test_subject"] = 1
    assert results.valid(manifest)
    results.unexpected.append("skipped requirement")
    assert not results.valid(manifest)

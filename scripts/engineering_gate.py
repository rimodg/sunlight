"""Run every registered contract on the checkout, optionally also using a frozen Git baseline."""
import argparse
import ast
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASES = Path("acceptance/engineering")
FILES = ("requirements.csv", "test_contracts.py")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def requirements(folder):
    with (folder / FILES[0]).open(newline="", encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    if not rows or any(not all(row.get(k, "").strip() for k in ("id", "owner", "test", "requirement"))
                       for row in rows):
        raise ValueError("Missing or incomplete requirement")
    for key in ("id", "test"):
        if len({row[key] for row in rows}) != len(rows):
            raise ValueError(f"Duplicate {key}")
    tests = ast.parse((folder / FILES[1]).read_text())
    names = [n.name for n in tests.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    if sorted(names) != sorted(r["test"] for r in rows):
        raise ValueError("Every acceptance test needs exactly one registered requirement")
    for row in rows:
        module, name = row["owner"].split(".")
        if not module.isidentifier() or not name.isidentifier():
            raise ValueError(f"Invalid owner {row['owner']}")
        tree = ast.parse((ROOT / "code" / f"{module}.py").read_text())
        if sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name
               for n in tree.body) != 1:
            raise ValueError(f"Missing or duplicate production owner {row['owner']}")
    return rows


class Evidence:
    """Require a successful assertion executed in each test, not just an exit code."""
    def __init__(self):
        self.assertions = {}
        self.calls = {}
        self.unexpected = []

    def pytest_assertion_pass(self, item, lineno, orig, expl):
        self.assertions[item.name] = self.assertions.get(item.name, 0) + 1

    def pytest_runtest_logreport(self, report):
        if report.skipped or report.failed or hasattr(report, "wasxfail"):
            self.unexpected.append(report.nodeid)
        if report.when == "call":
            name = report.nodeid.split("::")[-1]
            if name in self.calls:
                self.unexpected.append(report.nodeid)
            self.calls[name] = report.outcome

    def valid(self, rows):
        return (not self.unexpected and self.calls == {r["test"]: "passed" for r in rows}
                and all(self.assertions.get(r["test"], 0) for r in rows))


def run(folder, reference):
    rows = requirements(folder)
    plugin = Evidence()
    result = pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short",
                          "-o", "enable_assertion_pass_hook=true", str(folder / FILES[1])],
                         plugins=[plugin])
    for row in rows:
        name = row["test"]
        row.update(outcome=plugin.calls.get(name, "not executed"),
                   assertions=plugin.assertions.get(name, 0))
        print(row["id"], name, row["outcome"], row["assertions"], "assertions")
    return {"baseline": reference, "passed": result == 0 and plugin.valid(rows),
            "sha256": {f: hashlib.sha256((folder / f).read_bytes()).hexdigest() for f in FILES},
            "unexpected": plugin.unexpected, "requirements": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--baseline", help="Run the suite stored at this git ref against current production")
    args = parser.parse_args()
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / "code"))
    os.environ["SUNLIGHT_AUTH_ENABLED"] = "false"
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    os.environ.pop("PYTEST_ADDOPTS", None)
    with tempfile.TemporaryDirectory() as td:
        sys.pycache_prefix = td  # no stale pytest rewrites lacking assertion counters
        folder = ROOT / CASES
        reference = "working tree"
        if args.baseline:
            reference = git("rev-parse", "--verify", args.baseline + "^{commit}").decode().strip()
            folder = Path(td)
            for f in FILES:
                (folder / f).write_bytes(git("show", f"{reference}:{CASES}/{f}"))
        report = run(folder, reference)
    report["commit"] = git("rev-parse", "HEAD").decode().strip()
    report["tracked_changes"] = bool(git("status", "--porcelain", "--untracked-files=no"))
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
    if not report["passed"]:
        raise SystemExit("Acceptance blocked: missing, skipped, failed or assertion-free contract")
    print("Engineering gate passed", report["commit"], reference)


if __name__ == "__main__":
    main()

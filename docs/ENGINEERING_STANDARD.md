# Sunlight engineering standard

A change is ready for review when someone outside the implementation can reproduce the outcome and its limits from the tracked repository. The user decides acceptance. A push records a development checkpoint.

## Before changing code

1. Record the request, scope exclusions, starting commit, branch, remotes and existing changes. Keep an item for every requested outcome. Flag conflicts with earlier behavior.
2. For each item, name the production entry point, source of truth, affected consumers, observable outcome, negative control, evidence needed and reviewer. Explain assumptions about money, identity, time and missing data. Do not infer new facts from absent evidence.
3. Reproduce the failure or record a working control. Freeze acceptance inputs and expected values independently of production code. Commit new acceptance cases separately before the fix. Never include client records, secrets or local machine paths.
4. For new institutional guarantees, add an ID, owning Python function, unique test and plain-language requirement in [the register](../acceptance/engineering/requirements.csv). Put independent black-box cases in [the acceptance suite](../acceptance/engineering/test_contracts.py). Keep component tests in the normal test suite. For non-Python changes identify the equivalent build, test or manual evidence in the review.

## Invariants

- Each financial occurrence in the selected evidence has a source digest and record path. An occurrence has no economic ID when the publisher supplied none. Preserve that amount separately. Repeated observations are not additional obligations.
- Reconcile source identities before and after resolution. Missing, unexpected and duplicate outputs block institutional export, even if remaining arithmetic balances. Disclose incomplete identification and unknown values. Never sum currencies or add awards to contracts as expenditure.
- Apply both cutoffs before recapture selection. Reject conflicting versions tied at the same latest capture time. Later knowledge cannot alter an earlier snapshot.
- Separate structural linkage, currency reconciliation, evidence completeness and publisher authenticity. A matching checksum establishes integrity relative to a reference. It cannot prove a publisher, payment or delivery.
- Exercise the real export and the shipped verifier in isolation. Use synthetic inputs. Test both intact and edited content. Never run executable files from an untrusted ZIP.

## Verification and review

From the repository root with the project dependencies and pytest installed, run the following. Use the full starting SHA in place of START_SHA.

```sh
python scripts/engineering_gate.py --report /tmp/sunlight-current.json
python scripts/engineering_gate.py --baseline START_SHA --report /tmp/sunlight-previous.json
python -m pytest tests/ -q
git diff --check
git diff --cached --check
```

The baseline command reads the registered cases at the given Git revision and runs them against current production. The first installation has no earlier register. CI runs the current register and, when present, the push predecessor or PR base register. It also runs regression, container, build and determinism jobs. The Python suite fails on missing owners, duplicate mappings, missing cases, failed or skipped tests, expected failures and tests without executed assertions. Use plain pytest functions with direct assertions. The assertion counter cannot judge whether a claim is meaningful.

Changes to the register, checker, workflow or an expected result require explicit reviewer scrutiny. Never edit historical expectations simply to make a failure disappear. Explain any changed contract and provide a migration or compatibility test. Keep one owner per business decision. Run adversarial checks through public interfaces. A maintainer distinct from the implementer should inspect the diff, challenge the assumptions and supply an unseen counterexample. An agent cannot certify its own independence.

## Handoff

For each requested item report its requirement ID or task reference, production location, before and after result, tests executed, evidence and remaining limitations. Distinguish new tests from existing tests. Give exact totals for passes, failures, skips and deselections. State which scenarios were not run and why. Preserve failure evidence. Do not mark an unexecuted item complete.

Report the tested commit, remote branch tip, GitHub check results and any local-only changes. Distinguish ready for review, blocked and accepted. A passing gate covers registered cases only. Do not claim universal correctness or production readiness.

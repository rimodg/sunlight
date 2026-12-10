# Phase 1A procurement accounting

Phase 1A accounts for the evidence selected for one publisher and one
contracting process. The case packet is a replay of retained releases.
The accounting assessment resolves the applicable award and contract fields
and identifies the exact retained locations that supply those fields.

| Guarantee | Evidence |
| --- | --- |
| The publication and knowledge cutoffs apply before recapture selection. A conflicting latest capture at the same instant fails. | TIME-01, TIME-02, TIME-04, TIME-06, TIME-08, WATCH-01 |
| A publication must carry a nonblank release identifier. Case history and UK Watch refuse evidence JSON with duplicate object keys before retaining it. | OBS-06, WATCH-04 |
| Observed sums count selected source occurrences. Current sums count eligible, distinct identities. Unidentified or conflicting source rows remain visible with their paths. | OBS-01 through OBS-05, POP-03, POP-04 |
| An amount, reference or status can come from an earlier release when a later release omits the field. An explicit null clears it. Contradictory changes at the same publication instant remain disputed. | POP-07, TIME-07, TIME-09, TIME-10 |
| The UK Watch v2 projections preserve explicit clears and award or contract status where the adapter retains those records. Previously retained v1 projections replay as captured. | WATCH-03 |
| Pending, unsuccessful, cancelled and terminated rows remain observations. Only active records contribute to current totals. A record with no explicit status retains Sunlight's existing active default. | STATE-01, TIME-07 |
| The source and current monetary sums are exact within the supported range. Missing or malformed denominations cannot be promoted to known currency balances. Intake refuses JSON amount tokens that would change during float retention. | MONEY-01 through MONEY-03, WATCH-02 |
| The export boundary rejects lost, duplicated, forged, stale and incorrectly classified economic identities. A diagnostic history remains available when the retained evidence itself contains a conflict. | POP-01 through POP-08, ZIP-01, ZIP-02 |
| A trusted verifier can replay historical archives using their original assessment profile. The `16a6195` profile also has to agree with the current monetary position and trace for institutional verification. | `tests/test_institutional_archive_compatibility.py` |

The amount's adjusted decimal position and stored exponent must both lie
within ±256. Finite sums use an arithmetic context sized for the full
supported range and its carries. Coverage ratios use a separate 50-digit
context. A usable denomination has the three-uppercase-letter shape.
Publisher-specific currency authorization and cross-currency equivalence
require separate evidence. [OCDS release merging](https://standard.open-contracting.org/latest/en/schema/merging/)
· [OCDS status and currency definitions](https://standard.open-contracting.org/latest/en/schema/codelists/)

## Institutional use

Current contract values describe the selected procurement evidence. Payment,
delivery, outstanding liability, and completeness of the publisher's records
require evidence outside this calculation. Each currency stands on its own.
Test results apply to their inputs and execution environment.

The operator-local U.S. federal reference corpus exercises a separate scoring
pipeline. It supplies a general regression control, while UK retained
captures and synthetic accounting cases exercise this resolver. Missing
values in a retained UK capture need independent publisher or institutional
records to establish the original amounts. Phase 1B covers the completed
institutional decision, receipt checks and publisher provenance.

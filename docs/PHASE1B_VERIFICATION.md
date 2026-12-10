# Phase 1B institutional verification

Economic eligibility comes from the Phase 1A linkage assessment.
The assessment exposes it as `economic_eligibility.eligible`.
The older linkage field `institutional_verification.institutional_valid`
continues to report economic eligibility for existing callers.
Use `institutional_verdict` to read the verification outcome.
At assessment time, the artifact checks are unexecuted.

| Required check | Evidence checked at issuance and offline |
| --- | --- |
| Replay | Selected observations reproduce the case packet with the same values and types. |
| Integrity | The replayed packet digest matches the checksum for the packet. |
| Assessment | The supported assessment profile produces the digest bound by the receipt. |
| Brief | The canonical renderer and verifier reproduce the brief and its verified claims. |
| Receipt | The receipt binds the packet, assessment, brief, selected evidence, cutoffs and recomputed claim results. |

Institutional approval requires economic eligibility and a pass for every
check. Receipt 2.0 records the completed verdict. Receipt 2.1 also binds a
Watch manifest. Receipt 2.2 explicitly scopes qualified financial assurance
to the selected evidence and records the missing-value counts and trace status.
The trusted verifier
computes that verdict from the archive and compares it with the recorded
one. A replay download without a brief carries only the evidence packet
and checksum as verification inputs.

Run the verifier from a separately trusted Sunlight checkout.

```sh
python code/case_history.py case.zip --institutional
```

The default mode checks replay and checksum and reports the result of
checking a brief when present. The `--require-brief` mode requires a brief
and its receipt metadata and checks the canonical brief with the declared
profile. Full receipt and verdict checks run in `--institutional` mode.

Current assessment v5 uses the brief renderer v3, which displays
publisher-controlled text literally. The verifier also supports v5
archives rendered with v2 and reconstructs the original assessment for
supported v2, v3 and v4 archives using receipt 1.0. It applies current
eligibility and discloses qualified financial coverage for archived
receipts as well. In all supported receipt versions,
verified claim counts, errors and warnings must match the verifier's
results. Input decoding refuses ambiguous duplicate archive members,
duplicate JSON keys and numeric values that would change during decoding.

These checks establish internal consistency against the supplied case and
receipt. A separately trusted digest can detect replacement of the entire
archive. UK Watch archives can additionally be checked against a trusted
collector journal and checkpoint. [UK Watch provenance](PHASE1B_WATCH_PROVENANCE.md)

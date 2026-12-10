# UK Watch provenance

An institutional reviewer can verify that a case contains the selected
organizational projections recorded by a trusted Watch operator. The trust
anchor is a Watch journal head obtained independently of the case ZIP.
The reviewer also needs read access to that journal or a consistent snapshot.

## Source scope

The supported Watch adapters use the Contracts Finder OCDS search API and
the Find a Tender OCDS release packages API. The verifier checks the exact
approved HTTPS origin and path, the recorded source policy, and the
request filters allowed by that policy. A source name supplied to the
general case API carries unverified origin. [GOV.UK Open Contracting](https://www.gov.uk/government/publications/open-contracting)

Watch retains an organizational projection, the recorded digest of the
original response and a receipt for the collector's successful request.
The journal and checkpoint establish what the operator recorded.
Publisher signatures, independent publication time and completeness of
the publisher's dataset require separate evidence. The original response
digest is a recorded assertion because this workflow retains the projection
under the organizational data policy.

## Export and independent review

Request `/watch-engine/cases/history?download=true` with the case's
`source`, `ocid` and any `published_by` or `known_by` cutoffs.
Receipt 2.1 binds `watch_provenance.json` to the case. A qualified
case uses receipt 2.2 with the same binding. The manifest names
the retained record path, capture, observation, request receipt, policy
and archive checkpoint. It carries page admission counts and the retention
mode alongside the hashes.

Obtain the checkpoint through an independent trusted channel. For example,
an authorized reviewer can record the journal head from the operator's
authenticated Watch status endpoint and receive read access to a consistent
SQLite snapshot through the institution's custody process. A checkpoint
copied from the ZIP supplies no independent trust.

```sh
python code/case_history.py case.zip --institutional \
  --trusted-watch-journal /trusted/watch/journal.sqlite3 \
  --trusted-watch-head CHECKPOINT_SHA256
```

The verifier reads the journal through that checkpoint, checks its canonical
encoding and hash chain, and reconciles the retained projection population
against the recorded observations. It applies the case's declared
cutoffs and requires the same selected records. Later appended events sit
outside the checkpoint. A missing release, inconsistent projection, missing
successful request receipt, or mismatched origin prevents approval in this
mode. Reviewers should compare the declared cutoffs with the period they
asked to examine.

Both UK adapters now emit v2 projections that preserve explicit financial
clears and status. For an older v1 projection, provenance applies to the
fields that version kept. The manifest identifies the version, so the
reader can distinguish historical retention from current capture behavior.

Ordinary institutional verification continues to check case, brief and
receipt integrity. That mode reports Watch provenance as unverified.
Genuine older archives remain eligible for their original verification
profile. Legacy archives without a Watch manifest cannot establish
trusted Watch provenance.

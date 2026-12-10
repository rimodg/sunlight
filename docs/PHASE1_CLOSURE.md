# Phase 1 engineering closure

Recorded December 10, 2026, for the UK structured procurement scope. The
production and test baseline is [`762abb5`](https://github.com/rimodg/sunlight/commit/762abb575dc007f58f6609969466a111a76a856a)
on `codex/investigative-case-review`. This record closes the engineering
work requested for Phase 1 and records the evidence available for owner
acceptance.

## Delivered contracts

| Scope | Verified behavior |
| --- | --- |
| [Phase 1A accounting](PHASE1A_ACCOUNTING.md) | Case history applies publication and knowledge cutoffs before recapture selection. The resolver reconciles observed rows and distinct current identities, keeps disputed and unidentified evidence visible, and accounts for exact retained amounts separately by currency. |
| [Phase 1B institutional verification](PHASE1B_VERIFICATION.md) | The institutional receipt binds executed checks. Conflicts deny institutional export while preserving diagnostic history. Incomplete financial evidence carries a qualification in the verified brief and receipt. Supported older archives replay under their original assessment and brief profiles. |
| [Phase 1B UK Watch provenance](PHASE1B_WATCH_PROVENANCE.md) | Find a Tender and Contracts Finder projections retain financial clears and status. A trusted off-archive journal and checkpoint let a reviewer reproduce the selected evidence and verify collector provenance. |

The final review reproduced missing release identifiers and duplicate JSON
keys at intake, dropped financial clears and status in Watch, publisher
text rendered as brief formatting, and receipts with insufficient
qualification. The frozen controls for these paths run in the [engineering
gate](../acceptance/engineering/requirements.csv) as OBS-06, WATCH-03,
WATCH-04, REPORT-03 and INV-06. A separate regression exercises a genuine
prior archive in default, brief-required and institutional modes.

## Executed verification

| Check | Result |
| --- | --- |
| Current institutional acceptance register | 51 passed on each of Python 3.12 and 3.14 |
| Frozen predecessor register at `4f2bbde` | 46 passed on each runtime |
| Earlier frozen registers | 12 at `a763194` and 25 at `16a6195` passed on both runtimes. The `e964f5a` and `4aca34b` registers passed all 34 and 39 cases, respectively. |
| Local regression with the read-only reference database | 2,709 passed and 24 subtests passed on each runtime, with zero failures. The Linux-only Watch refusal test ran in CI. |
| GitHub Linux regression | 2,707 passed and 24 subtests passed on each runtime. Three operator-database tests were skipped on each GitHub runner. |
| Live container verification | 10 passed locally in an isolated Compose project. 10 passed on GitHub Linux. Both runs had zero skips and failures. |

All six [GitHub jobs for the production commit](https://github.com/rimodg/sunlight/actions/runs/48600741024) passed, including the exact Watch lock, analysis determinism and evidence workspace build.

The regression runs excluded both Docker test files. The live container
runs exercised them separately. GitHub did not have the operator-local reference
database. Those three reference tests ran on each local runtime, and the
database digest was unchanged after the runs. The repository's
[engineering standard](ENGINEERING_STANDARD.md) records the gate commands
and review process.

## Retained UK evidence

The read-only recount covered 644 retained cases from two pinned journal
snapshots. It reproduced the selected releases and independently
reconciled observed sums from the retained rows. It also checked current
sums independently in each group whose rows had one occurrence per
identity. The original inputs remain under the operator's custody.

| Feed | Retained cases | Fully assessable from retained evidence | Sampled ZIPs verified against an independently pinned head |
| --- | ---: | ---: | ---: |
| Find a Tender | 502 | 261 | 5 |
| Contracts Finder | 142 | 142 | 5 |

The same ten cases verified on both Python runtimes. ZIPs generated for
those cases by the prior production commit `4f2bbde` also verified with
the current trusted verifier. All 295 Find a Tender contract occurrences
in the snapshot lacked a usable denominated amount. The accounting kept
those amounts unknown.

The audit used these journal heads.

- Find a Tender `54d4fe7f4196c3d8f9728354be01cc9dca4e6f455259e35d4306f6cd57634e59`
- Contracts Finder `c8715876409664283e39501c2a664505a6067fceadb626115f72819268f35f50`

## Scope of reliance and next phase

Phase 1 supports review of what Sunlight retained, how it selected and
reconciled that evidence, and which checks ran. UK Watch provenance
establishes what the trusted collector recorded. Publisher identity
attestation, source completeness, payment, delivery and outstanding
liability require separate evidence. The development branch currently
runs GitHub checks without required branch protection. Maintainer
acceptance and any institutional deployment decision are separate from
this engineering record.

Phase 2 begins with unstructured financial evidence. Its first bounded
UK case can reconcile a retained contract with a purchase order and an
invoice, with separate outcomes for missing or conflicting evidence.

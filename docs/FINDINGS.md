# Observed findings

## WATCH-001: portal identifiers limit external supplier coverage

**Recorded:** November 12, 2026. **Status:** observed coverage limitation in the
captured population, not a field-accuracy estimate.

**Population and dates:** Contracts Finder's October 2026 award window, queried
with `publishedFrom=2026-10-01` and `publishedTo=2026-11-01`. The 28-page traversal
completed November 10, 2026 at 22:52:23 Eastern (November 11 at 03:52:23 UTC).
The supplier-only recount was measured November 12, 2026. It covers 2,799
admitted release versions and 2,845 award rows; no releases were refused.

| Finding basis | Count |
|---|---:|
| Supplier appearances | 3,121 |
| Appearances publishing GB-COH | 1,203 |
| Appearances with valid GB-COH under the current normalizer | 1,191 |
| Appearances carrying only GB-CFS | 1,911 |
| Appearances with nothing joinable under the current policy | 1,930 |
| Distinct normalized company identifiers, GB-COH | 724 |

The 724 is the company count at the level of cited normalized registry
identifiers. It is not an independent registry verification of 724 companies,
a beneficial-ownership count or proof of 724 cross-source matches. Appearances
repeat across awards. Only-GB-CFS is included in nothing-joinable; those counts
must not be added together. The other 19 nonjoinable appearances comprise seven
GB-CHC identifiers unsupported by the current join policy and 12 GB-COH
identifiers that fail its normalizer.

**What this means:** the watch has usable company registry identifiers for
roughly a third of supplier appearances: **1,191 / 3,121 = 38.2%**. This is its
potential identifier-based follow-up coverage beyond the portal in this month.
The remaining **61.8%** cannot be followed beyond the portal through the current
supported registry joins. Capturing the whole queried population therefore does
not mean resolving its suppliers across systems. Internal GB-CFS identifiers
support portal-local references but do not establish an external company join.

An identifier makes an external lookup possible; the external source must still
publish a matching cited identifier. The separate live proof establishes one
actual cross-source organization match, not matches for every usable identifier.
This finding does not imply that unsupported schemes are intrinsically
unjoinable or that another month has the same distribution.

**Operational consequence:** disclose this coverage gap alongside findings and
keep unresolved supplier references visible. Increasing captured volume alone
will not fix it. Extending coverage requires published registry identifiers or
a separately reviewed identifier mapping; names are not a substitute for a
cited join, and missing identity is not evidence of wrongdoing.

**Evidence:** [supplier aggregate](../reports/reference-2026-11-12/october-supplier-summary.json),
[method and identity proof](TASK5_IDENTITY_2026-11-12.md), and the completed
October journal with head
`1b9550e83d03391fc1d7024e38ab345286c7d3522dbf84ba29de3e4283bbfdac`.
The source is mutable; this completed traversal is not a publisher-guaranteed
consistent snapshot.

## GHANA-PRODUCER-SHARE: UNASSESSABLE; parked, not dropped

Recorded November 12, 2026. Task 1 remains open; the owner is obtaining the Act.

1. The enacted text of Act 1182 has not been obtained from an official source.
2. The September release declares 71.18%, but a numerical realised-FOB
   denominator was **not found in the release**. This does not mean it has not
   been published anywhere.

No statutory HOLDS or BREAKS finding is made. The source note retains the
three corrections: the intervening GHS58,000 price setting, the missing
denominator and circular-reconstruction risk, and the unresolved tonne/bag
pricing convention. See [the source gate](PRODUCER_SHARE_SOURCE_GATE_2026-11-12.md).
## WATCH-002: identifiers do not yet support a publication-order event pair

Recorded November 13, 2026. Fixed population: 96 captured release versions
through journal sequence 868 (94 distinct award IDs, 93 procurement OCIDs),
from the November 12-14 query. The retained projection alone establishes no
regime. Later identifier-linked primary evidence supports PCR2015 for nine
records; zero are affirmatively PA2023 and 87 remain UNDETERMINED.

Six records (6.25%) link to three parent FTS framework/DPS notices. **Zero of
96 (0%) have an admitted corresponding award-notice match**, so zero are
assessable under either proposed publication-order norm. A parent match is
not an award event pair. Missing matches are not evidence of missing notices
or misconduct; the bounded search is not an all-time census. This is a
coverage finding: more CF captures alone will not supply the omitted regime,
parent identifiers and corresponding notice identity. See the
[measurement and per-record evidence](NOTICE_REGIME_MEASUREMENT_2026-11-13.md).

## WATCH-003: a full elapsed day contained substantial source silence

Recorded November 13, 2026. First completion November 12 at 09:38:16.817
Eastern; first completion beyond 24 hours November 13 at 09:42:36.631.
241 completed scheduler runs, 21 failed runs, 20 CF and 21 d-portal unavailable
attempts, and no explicit record refusals. The longest observed reach gap was
about 5h 13m for both sources. Both recovered without intervention; native
verification later passed with post-reboot PID 1155. The reboot completion gap
was 7m 3.381s, not an exact shutdown-to-recovery downtime measurement.

This demonstrates an elapsed reporting day, not continuous successful capture.
The retained receipts do not identify the unavailable attempts' network root
cause. See the [full operational report](WATCH_FIRST_DAY_2026-11-13.md) and
WATCH-OPS-001 for the remaining reliability investigation.

## WATCH-004: available signature dates do not establish the legal entry date

Recorded November 13, 2026, issue #20. The completed FTS update-window scan
from November 12 00:00 through November 13 00:00 returned 430 releases, with
126 contract-details releases and 150 contract/notice rows. All 150 carry
`dateSigned` and the notice's `datePublished`; 45 are labelled above threshold
and 105 below threshold. The protected adapter admitted all 430 releases and
refused zero. A second completed scan through the production adapter retained
the same counts. These are release/contract appearances, not 150 independent
procurements or a national census.

**Legal assessability: 0/150 assessable, 150/150 UNASSESSABLE.** None has an
admitted source explicitly establishing its legal contract-entry date. The
platform publishes the signature field; section 53 counts from contract entry.
Their equivalence is not established by the admitted fields. This does not
claim that entry evidence is unpublished everywhere or absent from every
contract attachment. Complete scope also remains to be admitted; the 105
below-threshold flags cannot justify section 53's fixed deadline.

Signature-to-publication gaps in the stated civil-date measurement range from
0 to 447 days, with no negative gaps in these rows. For the 45 above-threshold
rows the range is 0 to 349 days. These are **plain measurements, not legal
assessments**, lateness findings, or bounds on the entry date. The rule does
not infer a fixed order between signature and entry. HOLDS/BREAKS require
explicit entry evidence and reviewed scope; a late public timestamp alone
also does not exclude an earlier legally qualifying publication event.

[Full source note, arithmetic, tests and limits](SECTION53_2026-11-13.md);
[protected results](../research/section53_2026-11-13/adapter-run/results.json);
[future legal-review question](LEGAL_REVIEW_QUESTIONS.md).

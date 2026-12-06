# Portable Case Packet — Sunlight UK Procurement Integrity Verification

**Case ID:** `ocds-h6vhtk-07912e`  
**Title:** Procurement of Multiplex Ligation-Dependent Probe Amplification (MLPA) Reagents  
**Generated:** 2026-12-04T00:00:00Z  
**Schema:** `sunlight.case-history.v1`  
**Verifier:** `python3 case_history.py case.json` → compare with `case.sha256`

---

## 1. The Question

> **Can we establish the award-to-contract chain for this Find a Tender process and assess procurement integrity risk?**

- What was authorized? → Direct award (Direct award) under 2023/54 (UKPGA) 669,612 GBP
- What was awarded? → Award ID `1` 669,612 GBP to MRC Holland
- What changed? → Contract notice references Award ID `2` (different ID), value in EUR 669,612
- What was paid? → No payment transactions observed in captured releases
- What was delivered? → Contract period 2026-11-24T00:00:00Z to TBD, delivery not yet due
- Who reported each fact? → Find a Tender (both award and contract notices)
- What could an investigator establish? → **No cross-release award-contract link via awardID**; **currency mismatch (GBP vs EUR)**; **award ID mismatch (1, 2)**

---

## 2. Verified Result

| Dimension | Finding | Evidence | Confidence |
|-----------|---------|----------|------------|
| **Award-Contract Link** | **UNRESOLVED** — Cross-release award-contract link unresolved | Core financial_links: award ID mismatch across releases (award 1 in release 107401-2026 vs contract award 2 in release 111036-2026) | High |
| **Currency Consistency** | **MISMATCH** — Award in GBP 669,612, Contract in EUR 669,612 | Release 1 award.value.currency=GBP; Release 2 contract.value.currency=EUR | High |
| **Procurement Method** | **DIRECT AWARD** — Single supplier, intellectual property exemption (PA23 Sch.5) | tender.procurementMethod=direct; rationale=2023/54 | High |
| **Competition** | **NOT APPLICABLE** — Direct award, no competition expected | procurementMethod=direct, 1 tenderer implied | High |
| **Financial Trace** | **INCOMPLETE** — No cross-release link | release_finance: 2 releases, 0 cross-release links | High |

**Overall Structural Verdict:** UNRESOLVED — The 2 Find a Tender releases for this OCID do not establish a verifiable award-to-contract chain via awardID.

---

## 3. Source Trail

| # | Source | Publisher | Notice Type | Published | Captured | OCID | Release ID | Key Fields |
|---|--------|-----------|-------------|-----------|----------|------|------------|------------|
| 1 | Find a Tender | `find-tender.service.gov.uk` | Award notice | 2026-11-12T09:45:47Z | 2026-11-12T09:45:47Z | `ocds-h6vhtk-07912e` | `107401-2026` | tender.procurementMethod=direct, award.id=1, award.value={amount:669612.0,currency:GBP}, supplier=MRC Holland |
| 2 | Find a Tender | `find-tender.service.gov.uk` | Award notice | 2026-11-24T11:03:50Z | 2026-11-24T11:03:50Z | `ocds-h6vhtk-07912e` | `111036-2026` | tender.procurementMethod=direct, award.id=2, contracts[0].awardID=2, contracts[0].value={amount:669612.0,currency:EUR}, supplier=MRC Holland |

**Evidence References:**
- Obs 1: `sunlight.evidence-reference.v1` source=find-a-tender identifier=107401-2026 retained_sha256=<computed> published_at=2026-11-12T09:45:47Z captured_at=2026-11-12T09:45:47Z
- Obs 2: `sunlight.evidence-reference.v1` source=find-a-tender identifier=111036-2026 retained_sha256=<computed> published_at=2026-11-24T11:03:50Z captured_at=2026-11-24T11:03:50Z

---

## 4. Financial Links

```
Release 1 (Award Notice): 107401-2026
  Award: ocds-h6vhtk-07912e-1 (GBP 669,612)
    │
    ├─ Published: 2026-11-12 (Find a Tender)
    ├─ Supplier: MRC Holland (PRWG-4369-GJNP)
    └─ Status: No linked contract in this release

Release 2 (Contract Notice): 111036-2026
  Award: ocds-h6vhtk-07912e-2 (no value in this release)
    │
  Contract: 2 (EUR 669,612)
    │
    ├─ Signed: 2026-11-24 (Find a Tender)
    ├─ Above threshold: Yes
    ├─ Status: Active
    ├─ AwardID: 2 ✓ MATCHES award in SAME release
    └─ Currency: EUR (MISMATCH with award in GBP)

```

**Cross-release link: NONE** — Award ID `1` ≠ Award ID `2`. Contract references award ID `2` which only exists in a later release.

---

## 5. Competing Explanations

**Award ID Mismatch (1 vs 2):**
- **Explanation A (Correction):** Release 2 supersedes Release 1; award was re-issued with new ID `2`. The contract correctly references the current award.
- **Explanation B (Error):** Release 2 incorrectly uses a different award ID. The contract should reference award ID `1` from Release 1.
- **Explanation C (Separate Awards):** Two separate awards under same OCID (e.g., different lots). But both releases have single lot.

**Currency Mismatch (GBP vs EUR):**
- **Explanation A (Conversion):** Contract value converted at signing. But same numeric value (669,612) suggests no conversion applied.
- **Explanation B (Error):** Currency field incorrectly set in contract notice.
- **Explanation C (Reporting):** Contract may be denominated in EUR for commercial reasons.

**Investigator Action:** 
1. Contact Manchester University NHS Foundation Trust to clarify award ID change between releases
2. Verify contract currency with both buyer and supplier (MRC Holland)
3. Confirm whether the later release supersedes the earlier release
4. Monitor for payment transactions in future contract implementation updates

---

## 6. Remaining Unknowns

| Unknown | Impact | How to Resolve |
|---------|--------|----------------|
| Why award ID changed from 1 to 2 | Cross-release link unresolved | Query buyer/publisher for release relationship |
| Contract currency EUR vs award GBP | Financial reconciliation blocked | Verify with buyer/supplier which is correct |
| Whether later release supersedes earlier release | Determines which award is authoritative | Check publication dates and notice types |
| Payment transactions | Financial trace incomplete | Monitor future implementation.transactions |

---

## 7. What Would Change the Conclusion

| New Evidence | Effect |
|--------------|--------|
| Official confirmation later release supersedes earlier release | Award ID from later release becomes authoritative; link resolved within that release |
| Contract currency corrected to match award currency | Currency mismatch resolved; financial trace consistent |
| Payment transaction linking to contract | Financial trace extended to payment |
| Evidence of competitive process | Would reassess procurement method classification |

---

## 8. Offline Verification

```bash
# 1. Extract bundle
unzip sunlight-case-replay.zip -d case_packet
cd case_packet

# 2. Run verifier (no network, no Sunlight installation needed)
python3 case_history.py case.json
# Output: <SHA-256 digest>

# 3. Compare with case.sha256
cat case.sha256
# Must match exactly

# 4. Tamper detection
# Edit case.json → change any field → re-run verifier
# Digest will differ → detects replacement or corruption
```

**Trusted Digest:** Keep a separate, offline copy of `case.sha256` (e.g., printed, stored in separate system) to detect full-bundle replacement.

---

## 9. Professional Brief for Procurement Analyst

**Subject:** Structural verification of Multiplex (ocds-h6vhtk-07912e)

**Executive Summary:**  
The award-to-contract chain for this Find a Tender process **cannot be verified** across the 2 published releases. 
The award notice (Release 107401-2026) contains Award ID `1` valued at GBP 669,612. 
The contract notice (Release 111036-2026) contains a different Award ID `2` and a contract referencing that ID, valued at EUR 669,612. 
The numeric values match but currencies differ, and the award IDs don't match across releases.

**Risk Indicators (not allegations):
- ⚠️ **Cross-release link UNRESOLVED:** Award ID `1` ≠ Award ID `2` — no verifiable chain
- ⚠️ **Currency MISMATCH:** Award GBP 669,612 vs Contract EUR 669,612 — same numeric value, different currency
- ✅ **Direct award properly justified:** 2023/54 exemption documented

**Recommended Actions:**
1. Contact Manchester University NHS Foundation Trust to clarify award ID change between releases
2. Verify contract currency with both buyer and supplier (MRC Holland)
3. Confirm whether the later release supersedes the earlier release
4. Monitor for payment transactions in future contract implementation updates

**Evidence Preservation:** This case packet is offline-replayable. The SHA-256 digest in `case.sha256` binds the evidence, rules, and conclusion. Any tampering with `case.json` will be detected on verification.

---

*This packet is a structural risk indicator, not an allegation of wrongdoing. Human investigation required for any flagged items.*
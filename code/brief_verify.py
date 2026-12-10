"""Verify human-readable briefs against case evidence."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional

from watch_identity import digest
from linkage_assessment import assess_linkage, ASSESSMENT_VERSION, FINANCIAL_COVERAGE_VERSION

LEGACY_RENDERER_VERSION = "sunlight.brief-renderer.v1"
ARCHIVED_RENDERER_VERSION = "sunlight.brief-renderer.v2"
RENDERER_VERSION = "sunlight.brief-renderer.v3"

# Mapping of new linkage assessment enum values to expected text for brief verification
LINK_STATUS_TO_EXPECTED = {
    'FULLY_LINKED': 'resolved',
    'PARTIALLY_LINKED': 'unresolved',
    'UNRESOLVED': 'unresolved',
    'AMBIGUOUS': 'unresolved',
    'NO_CONTRACT_OBSERVED': 'not applicable',
    'NO_AWARD_OBSERVED': 'not applicable',
    'UNASSESSABLE': 'unresolved',
    # Legacy values for backward compatibility
    'RESOLVED': 'resolved',
    'NOT_APPLICABLE': 'not applicable',
    # Display format values (with spaces) - map to same expected values
    'FULLY_LINKED': 'resolved',
    'PARTIALLY_LINKED': 'unresolved',
    'NOT APPLICABLE': 'not applicable',
}

# Display mapping for brief rendering - human-readable values for the brief text
LINK_STATUS_TO_DISPLAY = {
    'FULLY_LINKED': 'FULLY LINKED',
    'PARTIALLY_LINKED': 'PARTIALLY LINKED',
    'UNRESOLVED': 'UNRESOLVED',
    'AMBIGUOUS': 'AMBIGUOUS',
    'NO_CONTRACT_OBSERVED': 'NOT APPLICABLE',
    'NO_AWARD_OBSERVED': 'NOT APPLICABLE',
    'UNASSESSABLE': 'UNASSESSABLE',
    # Legacy values for backward compatibility
    'RESOLVED': 'RESOLVED',
    'NOT_APPLICABLE': 'NOT APPLICABLE',
}

CROSS_RELEASE_STATUS_TO_EXPECTED = {
    'RESOLVED': 'resolved',
    'UNRESOLVED': 'unresolved',
    'AMBIGUOUS': 'unresolved',
    'NOT_APPLICABLE': 'not applicable',
}

CROSS_RELEASE_STATUS_TO_DISPLAY = {
    'RESOLVED': 'RESOLVED',
    'UNRESOLVED': 'UNRESOLVED',
    'AMBIGUOUS': 'AMBIGUOUS',
    'NOT_APPLICABLE': 'NOT APPLICABLE',
}

TRACE_STATUS_TO_EXPECTED = {
    'COMPLETE': 'complete',
    'INCOMPLETE': 'incomplete',
    'NOT_APPLICABLE': 'not applicable',
}

TRACE_STATUS_TO_DISPLAY = {
    'COMPLETE': 'COMPLETE',
    'INCOMPLETE': 'INCOMPLETE',
    'NOT_APPLICABLE': 'NOT APPLICABLE',
}


def _link_status_to_expected(link_status: str) -> str:
    """Map link_status enum to expected text for brief verification."""
    return LINK_STATUS_TO_EXPECTED.get(link_status, 'unresolved')


def _link_status_to_display(link_status: str) -> str:
    """Map link_status enum to display text for brief rendering."""
    return LINK_STATUS_TO_DISPLAY.get(link_status, link_status)


def _cross_release_status_to_expected(cross_release_status: str) -> str:
    """Map cross_release_status enum to expected text for brief verification."""
    return CROSS_RELEASE_STATUS_TO_EXPECTED.get(cross_release_status, 'unresolved')


def _cross_release_status_to_display(cross_release_status: str) -> str:
    """Map cross_release_status enum to display text for brief rendering."""
    return CROSS_RELEASE_STATUS_TO_DISPLAY.get(cross_release_status, cross_release_status)


def _trace_status_to_expected(trace_status: str) -> str:
    """Map trace_status enum to expected text for brief verification."""
    return TRACE_STATUS_TO_EXPECTED.get(trace_status, 'incomplete')


def _trace_status_to_display(trace_status: str) -> str:
    """Map trace_status enum to display text for brief rendering."""
    return TRACE_STATUS_TO_DISPLAY.get(trace_status, trace_status)


@dataclass
class Claim:
    """A verifiable claim extracted from a brief."""
    claim_id: str
    subject: str
    claim_type: str
    value: Any
    evidence_ref: str
    field_path: str
    support_level: str  # 'verified', 'unresolved', 'indicator', 'unsupported'


@dataclass
class VerificationResult:
    """Result of brief verification."""
    verified: bool
    claims: list[Claim]
    errors: list[str]
    warnings: list[str]


def parse_brief(brief_text: str) -> list[Claim]:
    """Extract verifiable claims from a human-readable brief.
    
    Parses the structured sections of a Sunlight case brief and extracts
    claims that can be verified against case evidence.
    """
    claims = []
    
    # Claim ID counter
    claim_counter = 0
    
    def next_claim_id() -> str:
        nonlocal claim_counter
        claim_counter += 1
        return f"CLM-{claim_counter:03d}"
    
    # Parse the Verified Result table
    verified_result_match = re.search(
        r'## 2\. Verified Result\n(.*?)\n##',
        brief_text,
        re.DOTALL
    )
    if verified_result_match:
        table_text = verified_result_match.group(1)
        # Parse markdown table rows
        for line in table_text.split('\n'):
            if '|' in line and not line.strip().startswith('|---'):
                parts = [p.strip() for p in line.split('|')]
                if len(parts) >= 5 and parts[1] != 'Dimension':
                    dimension = parts[1]
                    finding = parts[2]
                    evidence = parts[3]
                    confidence = parts[4]
                    
                    # Extract just the status part (before em dash or full text if no em dash)
                    if '—' in finding:
                        status_part = finding.split('—')[0].strip()
                    else:
                        status_part = finding.strip()
                    # Remove markdown bold formatting
                    status_part = status_part.replace('**', '').strip()
                    
                    claim = Claim(
                        claim_id=next_claim_id(),
                        subject=dimension,
                        claim_type='verified_result',
                        value=status_part,
                        evidence_ref=evidence,
                        field_path='',
                        support_level=confidence.lower().split()[0] if confidence else 'unknown'
                    )
                    claims.append(claim)
    
    # Parse Financial Links section
    financial_links_match = re.search(
        r'## 4\. Financial Links\n(.*?)\n##',
        brief_text,
        re.DOTALL
    )
    if financial_links_match:
        fl_text = financial_links_match.group(1)
        # Extract key financial facts
        # Award ID and amount - look for the specific pattern in the brief
        # Pattern: "Award: ocds-h6vhtk-07912e-1 (GBP 669,612)"
        award_match = re.search(r'Award:\s*([^\s\(]+)\s*\(([^\)]+)\)', fl_text)
        if award_match:
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='award_id',
                claim_type='financial_link',
                value=award_match.group(1),
                evidence_ref='financial_links section',
                field_path='financial_links[0].award_id',
                support_level='verified'
            ))
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='award_amount',
                claim_type='financial_link',
                value=award_match.group(2).replace(',', ''),
                evidence_ref='financial_links section',
                field_path='financial_links[0].award_observations[0].award_value',
                support_level='verified'
            ))
        # Contract value - "Contract: contract-2 (EUR 669,612)"
        contract_match = re.search(r'Contract:\s*[^\(]+\(([^\)]+)\)', fl_text)
        if contract_match:
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='contract_value',
                claim_type='financial_link',
                value=contract_match.group(1).replace(',', ''),
                evidence_ref='financial_links section',
                field_path='financial_links[0].contract.value',
                support_level='verified'
            ))
        # Cross-release link status
        if 'Cross-release link: NONE' in fl_text:
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='cross_release_link',
                claim_type='financial_link',
                value='UNRESOLVED',
                evidence_ref='financial_links section',
                field_path='financial_links cross-release',
                support_level='unresolved'
            ))
        elif 'Cross-release link:' in fl_text:
            # Extract the actual status from the brief (handles NOT APPLICABLE, UNRESOLVED, AMBIGUOUS, RESOLVED)
            match = re.search(r'Cross-release link:\s*([A-Z\s_]+)', fl_text)
            if match:
                status = match.group(1).strip().upper().replace(' ', '_')
            else:
                status = 'LINKED'
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='cross_release_link',
                claim_type='financial_link',
                value=status,
                evidence_ref='financial_links section',
                field_path='financial_links cross-release',
                support_level='verified'
            ))
    
    # Parse Source Trail table
    source_trail_match = re.search(
        r'## 3\. Source Trail\n(.*?)\n##',
        brief_text,
        re.DOTALL
    )
    if source_trail_match:
        st_text = source_trail_match.group(1)
        # Extract release IDs and types
        release_ids = re.findall(r'`([^`]+)`', st_text)
        for rid in release_ids:
            if re.match(r'\d{6}-\d{4}', rid):
                claims.append(Claim(
                    claim_id=next_claim_id(),
                    subject='release_id',
                    claim_type='source_trail',
                    value=rid,
                    evidence_ref='source_trail section',
                    field_path='observations[*].reference.identifier',
                    support_level='verified'
                ))
    
    # Parse Executive Summary for key claims
    exec_summary_match = re.search(
        r'## 10\. Professional Brief.*?\n(.*?)(?:\n##|\Z)',
        brief_text,
        re.DOTALL
    )
    if exec_summary_match:
        es_text = exec_summary_match.group(1)
        # Award value
        award_val_match = re.search(r'Award.*?(\d[\d,]*)\s*(GBP|EUR|USD)', es_text, re.IGNORECASE)
        if award_val_match:
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='award_value',
                claim_type='executive_summary',
                value=f"{award_val_match.group(1)} {award_val_match.group(2)}",
                evidence_ref='executive summary',
                field_path='awards[0].value',
                support_level='verified'
            ))
        # Supplier - look for "Foreign supplier: NAME" or "supplier NAME"
        supplier_match = re.search(r'(?:foreign\s+)?supplier[:\s]*\*?\*?\s*([A-Z][A-Za-z0-9\s&.]+?)(?:\s*\(|\n|$)', es_text, re.IGNORECASE)
        if not supplier_match:
            # Try alternative: "supplier (NAME)" or "supplier NAME"
            supplier_match = re.search(r'supplier\s*[\(\:]?\s*([A-Z][A-Za-z0-9\s&.]+?)(?:\s*\)|\n|$)', es_text, re.IGNORECASE)
        if supplier_match:
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='supplier',
                claim_type='executive_summary',
                value=supplier_match.group(1).strip(),
                evidence_ref='executive summary',
                field_path='parties[*].name (supplier)',
                support_level='verified'
            ))
        # Buyer - look for "Contact BUYER" or "buyer NAME"
        buyer_match = re.search(r'Contact\s+([A-Z][A-Za-z0-9\s&.]+?)(?:\s+to|\n|$)', es_text, re.IGNORECASE)
        if not buyer_match:
            buyer_match = re.search(r'buyer\s+(?:and\s+)?(?:supplier\s+)?\(?([A-Z][A-Za-z0-9\s&.]+?)\)?(?:\s|$)', es_text, re.IGNORECASE)
        if buyer_match:
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='buyer',
                claim_type='executive_summary',
                value=buyer_match.group(1).strip(),
                evidence_ref='executive summary',
                field_path='buyer.name',
                support_level='verified'
            ))
        # Procurement title - from Subject line
        subject_match = re.search(r'Subject:.*?verification of\s+([^\(]+)\s*\(', es_text)
        if subject_match:
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='procurement_title',
                claim_type='executive_summary',
                value=subject_match.group(1).strip(),
                evidence_ref='executive summary',
                field_path='tender.title',
                support_level='verified'
            ))
        # Procurement method
        proc_match = re.search(r'(direct award|selective procedure|open procedure)', es_text, re.IGNORECASE)
        if proc_match:
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='procurement_method',
                claim_type='executive_summary',
                value=proc_match.group(1),
                evidence_ref='executive summary',
                field_path='tender.procurementMethod',
                support_level='verified'
            ))
        # Check for payment claims (to catch appended false sentences)
        # Search the entire brief text, not just executive summary
        # Handle both "paid 240,000 GBP" and "paid GBP 240,000" formats
        payment_match = re.search(r'paid\s+(?:(\d[\d,]*)\s*(GBP|EUR|USD)|(GBP|EUR|USD)\s*(\d[\d,]*))', brief_text, re.IGNORECASE)
        if payment_match:
            if payment_match.group(1):  # Format: "paid 240,000 GBP"
                amount, currency = payment_match.group(1), payment_match.group(2)
            else:  # Format: "paid GBP 240,000"
                currency, amount = payment_match.group(3), payment_match.group(4)
            claims.append(Claim(
                claim_id=next_claim_id(),
                subject='payment',
                claim_type='executive_summary',
                value=f"{amount} {currency}",
                evidence_ref='executive summary',
                field_path='contracts[*].implementation.transactions[*].value',
                support_level='verified'
            ))
    
    return claims


def verify_claims_against_evidence(
    claims: list[Claim], case_packet: dict, *, assessment_override: dict | None = None
) -> VerificationResult:
    """Verify extracted claims against the case packet evidence."""
    errors = []
    warnings = []
    verified_claims = []
    
    for claim in claims:
        try:
            if claim.claim_type == 'verified_result':
                verified = _verify_verified_result_claim(claim, case_packet, assessment_override)
            elif claim.claim_type == 'financial_link':
                verified = _verify_financial_link_claim(claim, case_packet, assessment_override)
            elif claim.claim_type == 'source_trail':
                verified = _verify_source_trail_claim(claim, case_packet)
            elif claim.claim_type == 'executive_summary':
                verified = _verify_executive_summary_claim(claim, case_packet)
            else:
                warnings.append(f"Unknown claim type: {claim.claim_type}")
                verified = False
            
            if verified:
                verified_claims.append(claim)
            else:
                errors.append(f"Claim {claim.claim_id} ({claim.subject}): verification failed - {claim.value}")
        except Exception as e:
            errors.append(f"Claim {claim.claim_id} ({claim.subject}): verification error - {e}")
    
    return VerificationResult(
        verified=len(errors) == 0,
        claims=verified_claims,
        errors=errors,
        warnings=warnings
    )


def _normalize_to_raw_enum(value: str) -> str:
    """Normalize a claim value to raw enum format (uppercase, underscores)."""
    # Handle display format (spaces) -> raw enum (underscores)
    # Strip markdown bold/italic formatting
    stripped = value.replace('**', '').replace('*', '')
    # Handle display format (spaces) -> raw enum (underscores)
    normalized = stripped.upper().replace(' ', '_')
    # Handle known mappings
    mappings = {
        'FULLY_LINKED': 'FULLY_LINKED',
        'PARTIALLY_LINKED': 'PARTIALLY_LINKED',

        'NO_CONTRACT_OBSERVED': 'NO_CONTRACT_OBSERVED',
        'NO_AWARD_OBSERVED': 'NO_AWARD_OBSERVED',
        'FULLY_LINKED': 'FULLY_LINKED',
        'PARTIALLY_LINKED': 'PARTIALLY_LINKED',
        'UNRESOLVED': 'UNRESOLVED',
        'AMBIGUOUS': 'AMBIGUOUS',

        'NO_AWARD_OBSERVED': 'NO_AWARD_OBSERVED',
        'UNASSESSABLE': 'UNASSESSABLE',
    }
    return mappings.get(normalized, normalized)


def _verify_verified_result_claim(
    claim: Claim, case_packet: dict, assessment_override: dict | None = None
) -> bool:
    """Verify a claim from the Verified Result table."""
    subject = claim.subject.lower()
    value = claim.value.lower()
    
    if 'award-contract link' in subject or 'award contract link' in subject:
        # Use core linkage assessment (single source of truth)
        linkage = assessment_override if assessment_override is not None else assess_linkage(case_packet)
        actual_link_status = linkage['link_status']
        
        # Normalize claim value to raw enum format for direct comparison
        claim_raw_enum = _normalize_to_raw_enum(claim.value)
        
        # Handle link_status specific mapping: display "NOT APPLICABLE" maps to NO_CONTRACT_OBSERVED
        if claim_raw_enum == 'NOT_APPLICABLE':
            claim_raw_enum = 'NO_CONTRACT_OBSERVED'
        
        return claim_raw_enum == actual_link_status
    
    elif 'currency' in subject:
        # Use core linkage assessment's currency comparisons (single source of truth)
        linkage = assessment_override if assessment_override is not None else assess_linkage(case_packet)
        coverage = linkage.get('coverage', {})
        currency_comparisons = coverage.get('currency_comparisons', [])
        
        # If no validated currency comparisons exist, brief must report NOT_COMPARABLE
        if not currency_comparisons:
            return 'not_comparable' in value.lower()
        
        has_mismatch = False
        has_unknown = False
        for cc in currency_comparisons:
            status = cc.get('status')
            if status == 'DIFFERENT_CURRENCY':
                has_mismatch = True
            elif status == 'UNKNOWN_CURRENCY':
                has_unknown = True
        
        # The brief reports MISMATCH, UNKNOWN, or MATCH
        if has_mismatch:
            return 'mismatch' in value
        elif has_unknown:
            return 'unknown' in value.lower() or 'mismatch' in value.lower()
        else:
            return 'match' in value or 'consistent' in value
    
    elif 'procurement method' in subject or 'procurement' in subject:
        # Check observations for procurement method
        for obs in case_packet.get('observations', []):
            record = obs.get('record', {})
            tender = record.get('tender', {})
            method = tender.get('procurementMethod', '').lower()
            if method == 'direct':
                return 'direct' in value
            elif method == 'selective':
                return 'selective' in value
            elif method == 'open':
                return 'open' in value
        return False
    
    elif 'competition' in subject:
        # Check expected competition status based on procurement method
        for obs in case_packet.get('observations', []):
            record = obs.get('record', {})
            tender = record.get('tender', {})
            method = tender.get('procurementMethod', '').lower()
            # Determine expected competition status based on procurement method and contract presence
            has_contracts = any(obs.get('record', {}).get('contracts') for obs in case_packet.get('observations', []))
            if method == 'direct':
                expected = 'not applicable'
            elif method == 'selective':
                expected = 'selective' if has_contracts else 'not applicable'
            elif method == 'open':
                expected = 'open' if has_contracts else 'not applicable'
            else:
                expected = 'not applicable'
            # Check if claim value matches expected (case-insensitive, normalized with underscores)
            expected_normalized = expected.upper().replace(' ', '_')
            claim_normalized = value.upper().replace(' ', '_')
            return expected_normalized == claim_normalized
        return False
    
    elif 'financial trace' in subject:
        # Use core linkage assessment (single source of truth)
        linkage = assessment_override if assessment_override is not None else assess_linkage(case_packet)
        
        if linkage['link_status'] == 'NO_CONTRACT_OBSERVED' or linkage['link_status'] == 'NOT_APPLICABLE':
            return 'not applicable' in value.lower() or 'no contract' in value.lower()
        
        actual_trace_status = linkage['trace_status']
        
        # Normalize claim value to raw enum format for direct comparison
        claim_raw_enum = _normalize_to_raw_enum(claim.value)
        actual_trace_raw = actual_trace_status
        
        # Direct comparison of trace status
        return claim_raw_enum == actual_trace_raw
    
    return True


def _normalize_award_id(award_id: str) -> str:
    """Normalize award ID by stripping OCID prefix if present."""
    # Handle both "ocds-xxx-1" and "1" formats
    # OCID format: ocds-xxx-yyy (3 parts total including ocds)
    # Award ID is everything after the OCID (index 3 onwards)
    if award_id.startswith('ocds-'):
        parts = award_id.split('-')
        # OCID is 3 parts: ocds, xxx, yyy
        # Award ID starts at index 3
        if len(parts) > 3:
            return '-'.join(parts[3:])
        else:
            # Fallback: take last part
            return parts[-1]
    return award_id


def _normalize_amount(amount_str: str) -> str:
    """Normalize amount string for comparison (handle decimals, commas, case, currency prefix/suffix)."""
    # Extract numeric value and currency
    # Handle formats like "GBP 669,612", "669,612 GBP", "669612.0 GBP", etc.
    import re
    
    # Find currency code (3 uppercase letters)
    currency_match = re.search(r'\b([A-Z]{3})\b', amount_str.upper())
    currency = currency_match.group(1) if currency_match else ''
    
    # Extract numeric part
    numeric_str = re.sub(r'[A-Z]{3}', '', amount_str, flags=re.IGNORECASE)
    numeric_str = numeric_str.replace(',', '').replace(' ', '')
    
    try:
        val = float(numeric_str)
        # Format without trailing .0 if integer
        if val == int(val):
            num_str = str(int(val))
        else:
            num_str = str(val)
        return f"{num_str} {currency}"
    except ValueError:
        # If not parseable, return lowercase without commas/spaces
        return amount_str.lower().replace(',', '').replace(' ', '')


def _verify_financial_link_claim(
    claim: Claim, case_packet: dict, assessment_override: dict | None = None
) -> bool:
    """Verify a claim from the Financial Links section."""
    # Get OCID from first observation for award ID normalization
    ocid = ''
    observations = case_packet.get('observations', [])
    if observations:
        ocid = observations[0].get('record', {}).get('ocid', '')
    
    def normalize_with_ocid(award_id: str) -> str:
        """Normalize award ID using the known OCID."""
        if award_id.startswith('ocds-') and ocid and award_id.startswith(ocid + '-'):
            # Strip the OCID prefix
            return award_id[len(ocid) + 1:]
        # Fallback to original normalization
        return _normalize_award_id(award_id)
    
    # Check all observations for matching data
    if claim.subject == 'award_id':
        # Check if the mentioned award ID exists in any observation (normalized)
        mentioned_award_id = normalize_with_ocid(claim.value)
        for obs in observations:
            for award in obs['record'].get('awards', []):
                if normalize_with_ocid(str(award.get('id', ''))) == mentioned_award_id:
                    return True
        return False
    elif claim.subject == 'award_amount':
        # Check if the mentioned amount matches any award in observations (normalized)
        mentioned_amount = _normalize_amount(claim.value)
        for obs in case_packet.get('observations', []):
            for award in obs['record'].get('awards', []):
                award_val = award.get('value', {})
                if award_val.get('amount') is not None:
                    expected = f"{award_val.get('amount', '')} {award_val.get('currency', '')}"
                    if _normalize_amount(expected) == mentioned_amount:
                        return True
        return False
    elif claim.subject == 'contract_value':
        # Check if the mentioned contract value matches any contract in observations
        mentioned_amount = _normalize_amount(claim.value)
        for obs in case_packet.get('observations', []):
            for contract in obs['record'].get('contracts', []):
                contract_val = contract.get('value', {})
                if contract_val.get('amount') is not None:
                    expected = f"{contract_val.get('amount', '')} {contract_val.get('currency', '')}"
                    if _normalize_amount(expected) == mentioned_amount:
                        return True
        return False
    elif claim.subject == 'cross_release_link':
        # Use core linkage assessment (single source of truth)
        linkage = assessment_override if assessment_override is not None else assess_linkage(case_packet)
        actual_cross_release_status = linkage['cross_release_status']
        
        # Normalize claim value to raw enum format for direct comparison
        claim_raw_enum = _normalize_to_raw_enum(claim.value)
        return claim_raw_enum == actual_cross_release_status
    elif claim.subject == 'payment':
        # Check if there are any payment transactions in the evidence
        for obs in case_packet.get('observations', []):
            for contract in obs['record'].get('contracts', []):
                impl = contract.get('implementation', {})
                transactions = impl.get('transactions', [])
                if transactions:
                    return True
        return False
    
    return False


def _verify_source_trail_claim(claim: Claim, case_packet: dict) -> bool:
    """Verify a claim from the Source Trail section."""
    obs_ids = [obs['reference']['identifier'] for obs in case_packet.get('observations', [])]
    return claim.value in obs_ids


def _verify_executive_summary_claim(claim: Claim, case_packet: dict) -> bool:
    """Verify a claim from the Executive Summary."""
    # Check against observations
    for obs in case_packet.get('observations', []):
        record = obs.get('record', {})
        
        if claim.subject == 'award_value':
            for award in record.get('awards', []):
                val = award.get('value', {})
                expected = f"{val.get('amount', '')} {val.get('currency', '')}"
                if expected.lower().replace(',', '') == claim.value.lower().replace(',', ''):
                    return True
        
        elif claim.subject == 'supplier':
            # Check parties with supplier role
            for party in record.get('parties', []):
                if 'supplier' in party.get('roles', []):
                    if claim.value.lower() in party.get('name', '').lower():
                        return True
            # Also check award suppliers
            for award in record.get('awards', []):
                for award_supplier in award.get('suppliers', []):
                    if isinstance(award_supplier, dict):
                        if claim.value.lower() in award_supplier.get('name', '').lower():
                            return True
        
        elif claim.subject == 'buyer':
            buyer = record.get('buyer', {})
            if claim.value.lower() in buyer.get('name', '').lower():
                return True
            # Also check parties
            for party in record.get('parties', []):
                if 'buyer' in party.get('roles', []):
                    if claim.value.lower() in party.get('name', '').lower():
                        return True
        
        elif claim.subject == 'procurement_method':
            tender = record.get('tender', {})
            # Match "direct award" against "direct" or "Direct award" against "direct"
            claim_method = claim.value.lower().replace('award', '').strip()
            tender_method = tender.get('procurementMethod', '').lower()
            if claim_method in tender_method or tender_method in claim_method:
                return True
            # Also check procurementMethodDetails
            details = tender.get('procurementMethodDetails', '').lower()
            if claim.value.lower() in details or details in claim.value.lower():
                return True
        
        elif claim.subject == 'procurement_title':
            tender = record.get('tender', {})
            title = tender.get('title', '')
            # Check if key terms from claim are in the title
            claim_terms = claim.value.lower().split()
            title_lower = title.lower()
            # Check if all key terms (excluding stop words) are in title
            key_terms = [t for t in claim_terms if t not in ('procurement', 'of', 'the', 'and', 'for', 'a', 'an')]
            if all(term in title_lower for term in key_terms):
                return True
        
        elif claim.subject == 'payment':
            # Check if there are any payment transactions
            for contract in record.get('contracts', []):
                impl = contract.get('implementation', {})
                transactions = impl.get('transactions', [])
                if transactions:
                    for txn in transactions:
                        val = txn.get('value', {})
                        expected = f"{val.get('amount', '')} {val.get('currency', '')}"
                        if expected.lower().replace(',', '') == claim.value.lower().replace(',', ''):
                            return True
            return False
    
    return False


def verify_brief(
    brief_text: str,
    case_packet: dict,
    *,
    renderer_version: str = RENDERER_VERSION,
    assessment_override: dict | None = None,
) -> VerificationResult:
    """Verify a human-readable brief against case evidence."""
    if renderer_version in (ARCHIVED_RENDERER_VERSION, RENDERER_VERSION):
        expected, facts = _financial_brief(
            case_packet, assessment_override, literal_source_text=renderer_version == RENDERER_VERSION,
        )
        if not facts:
            return VerificationResult(False, [], ["Brief contains no verifiable claims"], [])
        if brief_text.strip() != expected.strip():
            return VerificationResult(
                False, [], ["Brief does not match canonical rendering (extra or missing content)"], []
            )
        return VerificationResult(True, facts, [], [])
    if renderer_version != LEGACY_RENDERER_VERSION:
        return VerificationResult(False, [], [f"Unsupported renderer version {renderer_version}"], [])

    claims = parse_brief(brief_text)
    
    # A brief with no verifiable claims cannot be verified
    if not claims:
        return VerificationResult(
            verified=False,
            claims=[],
            errors=["Brief contains no verifiable claims"],
            warnings=[]
        )
    
    result = verify_claims_against_evidence(claims, case_packet, assessment_override=assessment_override)
    
    # Additional check: brief must match canonical rendering exactly
    # This ensures no extra content (like appended sentences) is present
    canonical_brief = _render_legacy_brief(case_packet, assessment_override)
    if brief_text.strip() != canonical_brief.strip():
        result.verified = False
        result.errors.append("Brief does not match canonical rendering (extra or missing content)")
    
    return result


def _format_amount(amount: float, currency: str) -> str:
    """Format amount with commas and currency."""
    if amount == int(amount):
        return f"{int(amount):,} {currency}"
    return f"{amount:,.2f} {currency}"


def _format_amount_no_currency(amount: Any) -> str:
    """Format amount with commas, no currency. Handles float, int, Decimal, and string inputs.
    Preserves decimal precision from string inputs."""
    if amount is None:
        return "0"
    try:
        # Preserve original string precision for decimal amounts
        if isinstance(amount, str):
            # Check if it's a decimal string with fractional part
            if '.' in amount:
                # Split into integer and fractional parts
                int_part, frac_part = amount.split('.', 1)
                # Remove trailing zeros from fractional part but keep at least one digit
                frac_part = frac_part.rstrip('0')
                if not frac_part:
                    frac_part = '0'
                # Format integer part with commas
                int_val = int(int_part) if int_part else 0
                return f"{int_val:,}.{frac_part}"
            else:
                # Integer string
                int_val = int(amount) if amount else 0
                return f"{int_val:,}"
        # For non-string types (Decimal, float, int), use Decimal formatting
        dec = Decimal(str(amount))
        if dec == dec.to_integral_value():
            return f"{dec:,.0f}"
        # For decimal values, format with 2 decimal places but don't strip trailing zeros
        s = f"{dec:,.2f}"
        return s
    except (ValueError, TypeError, ArithmeticError):
        return str(amount)


def _extract_observation_data(obs: dict) -> dict:
    """Extract all relevant data from a single observation."""
    record = obs.get('record', {})
    reference = obs.get('reference', {})
    
    # Extract buyer
    buyer = record.get('buyer', {})
    buyer_name = buyer.get('name', '')
    buyer_id = buyer.get('id', '')
    buyer_scheme = ''
    buyer_identifier = ''
    if isinstance(buyer.get('identifier'), dict):
        buyer_scheme = buyer['identifier'].get('scheme', '')
        buyer_identifier = buyer['identifier'].get('id', '')
    
    # Also check parties for buyer
    for party in record.get('parties', []):
        if 'buyer' in party.get('roles', []) and not buyer_name:
            buyer_name = party.get('name', '')
            buyer_id = party.get('id', '')
            identifier = party.get('identifier', {})
            if isinstance(identifier, dict):
                buyer_scheme = identifier.get('scheme', '')
                buyer_identifier = identifier.get('id', '')
    
    # Extract supplier(s) from parties
    suppliers = []
    for party in record.get('parties', []):
        if 'supplier' in party.get('roles', []):
            supplier_name = party.get('name', '')
            supplier_id = party.get('id', '')
            supplier_scheme = ''
            supplier_identifier = ''
            supplier_country = ''
            identifier = party.get('identifier', {})
            if isinstance(identifier, dict):
                supplier_scheme = identifier.get('scheme', '')
                supplier_identifier = identifier.get('id', '')
            address = party.get('address', {})
            if isinstance(address, dict):
                supplier_country = address.get('countryName', '')
            # Build full identifier with scheme
            full_identifier = f"{supplier_scheme}-{supplier_identifier}" if supplier_scheme and supplier_identifier else supplier_identifier
            suppliers.append({
                'name': supplier_name,
                'id': supplier_id,
                'scheme': supplier_scheme,
                'identifier': supplier_identifier,
                'full_identifier': full_identifier,
                'country': supplier_country
            })
    
    # Also extract suppliers from awards if not in parties
    for award in record.get('awards', []):
        for award_supplier in award.get('suppliers', []):
            if isinstance(award_supplier, dict):
                supplier_name = award_supplier.get('name', '')
                supplier_id = award_supplier.get('id', '')
                if supplier_name and not any(s['name'] == supplier_name for s in suppliers):
                    suppliers.append({
                        'name': supplier_name,
                        'id': supplier_id,
                        'scheme': '',
                        'identifier': '',
                        'country': ''
                    })
    
    # Extract tender info
    tender = record.get('tender', {})
    tender_title = tender.get('title', '')
    tender_description = tender.get('description', '')
    procurement_method = tender.get('procurementMethod', '')
    procurement_method_details = tender.get('procurementMethodDetails', '')
    legal_basis = tender.get('legalBasis', {})
    legal_basis_id = ''
    legal_basis_scheme = ''
    if isinstance(legal_basis, dict):
        legal_basis_id = legal_basis.get('id', '')
        legal_basis_scheme = legal_basis.get('scheme', '')
    tender_value = tender.get('value', {})
    tender_amount = tender_value.get('amount', 0)
    tender_currency = tender_value.get('currency', '')
    
    # Extract awards using shared monetary normalization
    from monetary import normalize_monetary
    awards = []
    for award in record.get('awards', []):
        value = award.get('value', {})
        award_suppliers = award.get('suppliers', [])
        supplier_names = [s.get('name', '') for s in award_suppliers if isinstance(s, dict)]
        norm = normalize_monetary(value)
        awards.append({
            'id': award.get('id', ''),
            'date': award.get('date', ''),
            'status': award.get('status', ''),
            'amount': norm.amount,
            'currency': norm.currency,
            'monetary_status': norm.status,
            'suppliers': supplier_names
        })
    
    # Extract contracts using shared monetary normalization
    contracts = []
    for contract in record.get('contracts', []):
        value = contract.get('value', {})
        norm = normalize_monetary(value)
        contracts.append({
            'id': contract.get('id', ''),
            'awardID': contract.get('awardID', ''),
            'amount': norm.amount,
            'currency': norm.currency,
            'monetary_status': norm.status,
            'status': contract.get('status', ''),
            'dateSigned': contract.get('dateSigned', ''),
            'aboveThreshold': contract.get('aboveThreshold', False)
        })
    
    return {
        'ocid': record.get('ocid', ''),
        'release_id': reference.get('identifier', ''),
        'published_at': record.get('date', ''),
        'captured_at': reference.get('captured_at', ''),
        'tag': record.get('tag', [''])[0] if record.get('tag') else '',
        'buyer_name': buyer_name,
        'buyer_id': buyer_id,
        'buyer_scheme': buyer_scheme,
        'buyer_identifier': buyer_identifier,
        'suppliers': suppliers,
        'tender_title': tender_title,
        'tender_description': tender_description,
        'procurement_method': procurement_method,
        'procurement_method_details': procurement_method_details,
        'legal_basis_id': legal_basis_id,
        'legal_basis_scheme': legal_basis_scheme,
        'tender_amount': tender_amount,
        'tender_currency': tender_currency,
        'awards': awards,
        'contracts': contracts,
        'source': reference.get('source', ''),
        'language': record.get('language', '')
    }


def _detect_source_name(source: str) -> tuple[str, str]:
    """Detect source name and publisher domain from source string."""
    if 'find-a-tender' in source.lower() or ('find' in source.lower() and 'tender' in source.lower()):
        return 'Find a Tender', 'find-tender.service.gov.uk'
    elif 'contracts-finder' in source.lower():
        return 'Contracts Finder', 'contractsfinder.service.gov.uk'
    elif 'test-publisher' in source.lower():
        return 'Test Publisher', 'test-publisher'
    else:
        return source, source


def render_canonical_brief(
    packet: dict, *,
    renderer_version: str = RENDERER_VERSION,
    assessment_override: dict | None = None,
) -> str:
    """Render new financial evidence reports or replay the recorded legacy format."""
    if renderer_version in (ARCHIVED_RENDERER_VERSION, RENDERER_VERSION):
        return _financial_brief(
            packet, assessment_override, literal_source_text=renderer_version == RENDERER_VERSION,
        )[0]
    if renderer_version == LEGACY_RENDERER_VERSION:
        return _render_legacy_brief(packet, assessment_override)
    raise ValueError(f"Unsupported renderer version {renderer_version}")


_DIRECTION_CONTROLS = str.maketrans("", "", "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
                                   "\u2066\u2067\u2068\u2069")


def _literal_source_text(value):
    text = value.translate(_DIRECTION_CONTROLS)
    delimiter = "`" * (1 + max(map(len, re.findall(r"`+", text)), default=0))
    return f"{delimiter} {text} {delimiter}" if text else ""


def _financial_brief(packet: dict, assessment: dict | None = None, *,
                     literal_source_text: bool) -> tuple[str, list[Claim]]:
    """Render financial claims directly from the assessed state and selected evidence."""
    observations = packet.get("observations", [])
    if not observations:
        return "# Evidence review\n\nNo evidence was available within the selected cutoffs.\n", []
    linkage = assessment if assessment is not None else assess_linkage(packet)
    coverage = linkage["coverage"]
    facts: list[Claim] = []
    lines = ["# Portable Case Packet — Sunlight Procurement Evidence Review", ""]

    def add_fact(subject, value, field_path):
        facts.append(Claim(
            f"CLM-{len(facts) + 1:03d}", subject, "canonical_financial", value,
            "Selected procurement evidence", field_path, "verified",
        ))

    def text(value):
        return " ".join(value.split()) if isinstance(value, str) else ""

    def display(value):
        return _literal_source_text(text(value)) if literal_source_text else value

    def amounts(values):
        amounts_by_currency = [
            f"{code} {Decimal(amount):,f}"
            if Decimal(amount) != Decimal(amount).to_integral_value()
            else f"{code} {Decimal(amount):,.0f}"
            for code, amount in sorted(values.items()) if code != "UNKNOWN"
        ]
        return ", ".join(amounts_by_currency) if amounts_by_currency else "No known amount"

    first = observations[0]["record"]
    ocid = text(first.get("ocid"))
    lines.extend([f"**Case ID:** {display(ocid)}", ""])
    add_fact("case_id", ocid, "observations[0].record.ocid")
    for obs in observations:
        record = obs["record"]
        tender = record.get("tender") or {}
        if not isinstance(tender, dict):
            continue
        title = text(tender.get("title"))
        if title:
            lines.append(f"**Subject:** Structural verification of {display(title)} ({display(ocid)})")
            add_fact("procurement_title", title, "record.tender.title")
            break

    lines.extend(["", "## 1. Financial position", "",
                  "Current values count resolved obligations. Observed totals sum the known values "
                  "in selected financial rows, including repeated publications.", ""])
    inventory = coverage["observations"]
    for group, singular in (("awards", "award"), ("contracts", "contract")):
        view = inventory[group]
        observed_groups = view["currencies"]
        current = {currency: amount for currency, amount in coverage[f"raw_{singular}_values"].items()
                   if currency != "UNKNOWN"}
        for label, values, path in (
            (f"Current {singular} obligations", current, f"coverage.raw_{singular}_values"),
            (f"Observed {singular} values", {key: val["gross"] for key, val in observed_groups.items()},
             f"coverage.observations.{group}.currencies"),
        ):
            lines.append(f"- {label}: {amounts(values)}")
            add_fact(label, values, path)

        unknown = coverage[f"{group}_with_unknown_value"]
        if unknown:
            lines.append(f"- Current {singular} values unknown: {unknown}. The current figure is a known subtotal.")
            add_fact(f"Current {singular} values unknown", unknown, f"coverage.{group}_with_unknown_value")
        unknown_observations = sum(row["amount"] is None or row["currency"] is None for row in view["occurrences"])
        if unknown_observations:
            lines.append(f"- Observed {singular} rows with an unknown amount or currency: {unknown_observations}.")
            add_fact(f"Observed {singular} rows with unknown values", unknown_observations,
                     f"coverage.observations.{group}.occurrences")

        if view["unidentified_count"]:
            lines.append(f"- {group.capitalize()} lacking an identifier: {view['unidentified_count']}.")
            for currency, values in observed_groups.items():
                lines.append(f"  - {currency} {values['identified']} identified; {currency} {values['unidentified']} unidentified.")
            for row in view["occurrences"]:
                if row["id"] is None:
                    lines.append(f"  - Missing identifier at {row['path']} in evidence {row['evidence']}.")
            lines.append(f"  - Current {singular} obligations exclude these unidentified rows.")

        for conflict in coverage.get("identity_conflicts", {}).get(group, []):
            lines.append(f"- Conflicting {singular} {display(text(conflict['id']))}. Current value unresolved.")
            for candidate in conflict["candidates"]:
                amount = candidate.get("amount")
                currency = candidate.get("currency")
                value = f"{currency} {amount}" if amount is not None and currency else "Unknown value"
                lines.append(f"  - {value} at {candidate['path']} in evidence {candidate['evidence']}.")
            add_fact(f"Conflicting {singular}", conflict, f"coverage.identity_conflicts.{group}")

    lines.extend(["", "## 2. Assessment", ""])
    for label, key, detail in (
        ("Award–contract link", "link_status", "link_desc"),
        ("Financial Trace", "trace_status", "trace_desc"),
    ):
        lines.append(f"- {label}: {linkage[key].replace('_', ' ')} — {linkage[detail]}")
        add_fact(label, linkage[key], key)
    if linkage["cross_release_status"] != "NOT_APPLICABLE":
        lines.append(f"- Cross-release linkage: {linkage['cross_release_status']} — {linkage['cross_release_desc']}.")
        add_fact("Cross-release linkage", linkage["cross_release_status"], "cross_release_status")
    for comparison in coverage["currency_comparisons"]:
        if comparison["status"] == "DIFFERENT_CURRENCY":
            lines.append(f"- Currency Consistency: **MISMATCH**. The award uses {comparison['award_currency']} "
                         f"and the contract uses {comparison['contract_currency']}. Financial equivalence is unconfirmed.")
    award_currencies = set(inventory["awards"]["currencies"])
    contract_currencies = set(inventory["contracts"]["currencies"])
    if (award_currencies and contract_currencies and award_currencies != contract_currencies
            and not any(c["status"] == "DIFFERENT_CURRENCY" for c in coverage["currency_comparisons"])):
        lines.append("- Currency Consistency: **MISMATCH** in reported currency sets. Equivalence is unconfirmed.")
    lines.append("- The financial trace describes the selected award-to-contract evidence. "
                 "Authorization, payment and delivery require separate supporting evidence.")

    lines.extend(["", "## 3. Selected evidence", ""])
    for obs in observations:
        ref = obs["reference"]
        record = obs["record"]
        identifier = text(ref["identifier"])
        listed_id = display(identifier) if literal_source_text else f"**{identifier}**"
        published = display(ref['published_at']) if ref['published_at'] else 'unknown'
        captured = display(ref['captured_at']) if ref['captured_at'] else 'unknown'
        lines.append(f"- Release {listed_id} from {display(text(ref['source']))}. "
                     f"Published {published}, captured {captured}. "
                     f"Retained SHA-256: {ref['retained_sha256']}.")
        add_fact("retained_release", identifier, "observations[*].reference")
        buyer = record.get("buyer") or {}
        parties = record.get("parties") or []
        names = [text(buyer.get("name"))] if isinstance(buyer, dict) else []
        names.extend(text(party.get("name")) for party in parties if isinstance(party, dict))
        for award in record.get("awards") or []:
            if isinstance(award, dict):
                names.extend(text(supplier.get("name")) for supplier in award.get("suppliers") or []
                             if isinstance(supplier, dict))
        if named := list(dict.fromkeys(name for name in names if name)):
            lines.append(f"  - Parties named by the publisher: {', '.join(map(display, named))}.")
            add_fact("published_parties", named, "observations[*].record")
        tender = record.get("tender") or {}
        if isinstance(tender, dict):
            if method := text(tender.get("procurementMethod")):
                label = "Direct award" if method == "direct" else display(method)
                lines.append(f"  - Published procurement method: {label}.")
                add_fact("procurement_method", method, "observations[*].record.tender.procurementMethod")
            basis = tender.get("legalBasis") or {}
            if isinstance(basis, dict) and text(basis.get("id")):
                basis_label = f"{text(basis.get('scheme'))} {text(basis['id'])}"
                lines.append(f"  - Published legal basis: {display(basis_label)}.")
                add_fact("published_legal_basis", basis["id"], "observations[*].record.tender.legalBasis")

    return "\n".join(lines) + "\n", facts


def _render_legacy_brief(packet: dict, assessment_override: dict | None = None) -> str:
    """Generate the canonical institutional brief from case packet evidence.
    
    This is the single source of truth for the institutional brief.
    The brief is generated deterministically from the case packet evidence.
    It consumes the pre-computed financial_links from the core.
    
    Args:
        packet: The case packet dictionary from case_history()
        
    Returns:
        The canonical brief text in markdown format.
    """
    observations = packet.get('observations', [])
    financial_links = packet.get('financial_links', [])
    
    if not observations:
        return "# Evidence review\n\nNo evidence was available within the selected cutoffs.\n"
    linkage = assessment_override if assessment_override is not None else assess_linkage(packet)
    inventory = linkage['coverage']['observations']
    if any(inventory[k]['unidentified_count'] for k in ('awards', 'contracts')):
        lines = ["# Evidence review — incomplete identification", "",
                 "Some records lack identifiers. Unique obligations cannot be fully determined.",
                 "The following figures count observations, including any repeated publications.", ""]
        for group in ('awards', 'contracts'):
            view = inventory[group]
            lines.append(f"## {group.title()} — {view['unidentified_count']} unidentified")
            for currency, values in view['currencies'].items():
                lines.append(f"- Observed {currency} {values['gross']}, identified {currency} "
                             f"{values['identified']}, unidentified {currency} {values['unidentified']}")
            for row in view['occurrences']:
                if row['id'] is None:
                    lines.append(f"- Missing identifier at {row['path']} in evidence {row['evidence']}")
        return '\n'.join(lines) + '\n'

    # Extract data from all observations
    obs_data = [_extract_observation_data(obs) for obs in observations]
    
    # Get OCID (should be same across all observations)
    ocid = obs_data[0].get('ocid', '') if obs_data else ''
    
    # Collect all data across releases
    all_suppliers = []
    all_awards = []
    all_contracts = []
    all_buyers = []
    all_release_ids = []
    all_published_at = []
    all_captured_at = []
    all_sources = []
    all_tender_titles = []
    all_procurement_methods = []
    all_procurement_method_details = []
    all_legal_basis_ids = []
    all_legal_basis_schemes = []
    all_supplier_countries = []
    
    for od in obs_data:
        if od.get('suppliers'):
            all_suppliers.extend(od['suppliers'])
            for s in od['suppliers']:
                if s.get('country'):
                    all_supplier_countries.append(s['country'])
        if od.get('awards'):
            all_awards.extend(od['awards'])
        if od.get('contracts'):
            all_contracts.extend(od['contracts'])
        if od.get('buyer_name'):
            all_buyers.append({
                'name': od['buyer_name'],
                'id': od['buyer_id'],
                'scheme': od['buyer_scheme'],
                'identifier': od['buyer_identifier']
            })
        all_release_ids.append(od.get('release_id', ''))
        all_published_at.append(od.get('published_at', ''))
        all_captured_at.append(od.get('captured_at', ''))
        all_sources.append(od.get('source', ''))
        if od.get('tender_title'):
            all_tender_titles.append(od['tender_title'])
        if od.get('procurement_method'):
            all_procurement_methods.append(od['procurement_method'])
        if od.get('procurement_method_details'):
            all_procurement_method_details.append(od['procurement_method_details'])
        if od.get('legal_basis_id'):
            all_legal_basis_ids.append(od['legal_basis_id'])
        if od.get('legal_basis_scheme'):
            all_legal_basis_schemes.append(od['legal_basis_scheme'])
    
    # Deduplicate while preserving order
    def dedupe_preserve_order(lst):
        seen = set()
        result = []
        for item in lst:
            # Handle Decimal and other non-JSON-serializable types in dicts
            def make_serializable(obj):
                if isinstance(obj, dict):
                    return {k: make_serializable(v) for k, v in obj.items()}
                elif isinstance(obj, list):
                    return [make_serializable(v) for v in obj]
                elif isinstance(obj, Decimal):
                    return str(obj)
                elif isinstance(obj, (str, int, float, bool)) or obj is None:
                    return obj
                else:
                    return str(obj)
            
            key = item if not isinstance(item, dict) else json.dumps(make_serializable(item), sort_keys=True)
            if key not in seen:
                seen.add(key)
                result.append(item)
        return result
    
    all_suppliers = dedupe_preserve_order(all_suppliers)
    all_awards = dedupe_preserve_order(all_awards)
    all_contracts = dedupe_preserve_order(all_contracts)
    all_buyers = dedupe_preserve_order(all_buyers)
    all_supplier_countries = dedupe_preserve_order(all_supplier_countries)
    
    # Get primary values (first non-empty)
    title = all_tender_titles[0] if all_tender_titles else ''
    buyer = all_buyers[0] if all_buyers else {'name': '', 'id': '', 'scheme': '', 'identifier': ''}
    supplier = all_suppliers[0] if all_suppliers else {'name': '', 'id': '', 'scheme': '', 'identifier': '', 'country': ''}
    procurement_method = all_procurement_methods[0] if all_procurement_methods else ''
    procurement_method_details = all_procurement_method_details[0] if all_procurement_method_details else ''
    legal_basis_id = all_legal_basis_ids[0] if all_legal_basis_ids else ''
    legal_basis_scheme = all_legal_basis_schemes[0] if all_legal_basis_schemes else ''
    source_name = 'Unknown Publisher'
    publisher_domain = ''
    if all_sources:
        source_name, publisher_domain = _detect_source_name(all_sources[0])
    
    # Award info - use shared monetary normalization
    award_amounts_by_currency = {}
    award_ids = []
    for award in all_awards:
        amount = award.get('amount')
        currency = award.get('currency', '')
        aid = award.get('id', '')
        # Include known amounts (including zero)
        if amount is not None:
            key = currency
            if key not in award_amounts_by_currency:
                award_amounts_by_currency[key] = amount
        if aid:
            award_ids.append(aid)
    
    # Contract info
    contract_amounts_by_currency = {}
    contract_ids = []
    contract_award_ids = []
    contract_dates = []
    contract_statuses = []
    for contract in all_contracts:
        amount = contract.get('amount')
        currency = contract.get('currency', '')
        cid = contract.get('id', '')
        aid = contract.get('awardID', '')
        date = contract.get('dateSigned', '')
        status = contract.get('status', '')
        # Include known amounts (including zero)
        if amount is not None:
            key = currency
            if key not in contract_amounts_by_currency:
                contract_amounts_by_currency[key] = amount
        if cid:
            contract_ids.append(cid)
        if aid:
            contract_award_ids.append(aid)
        if date:
            contract_dates.append(date)
        if status:
            contract_statuses.append(status)
    
    # Determine currency mismatch from data using general currency comparison
    award_currencies = list(award_amounts_by_currency.keys())
    contract_currencies = list(contract_amounts_by_currency.keys())
    
    # General currency mismatch detection: different currencies are always a mismatch
    # regardless of numerical amounts. Currency equality is independent of amount equality.
    award_currency_set = set(award_currencies)
    contract_currency_set = set(contract_currencies)
    
    # Check for currency mismatch: any currency in awards not in contracts, or vice versa
    currency_mismatch = award_currency_set != contract_currency_set
    
    # Also check for missing/unknown currencies
    has_unknown_currency = '' in award_currency_set or '' in contract_currency_set
    if has_unknown_currency:
        currency_mismatch = True
    
    # Use core linkage assessment (single source of truth)
    award_ids = list(dict.fromkeys(award_ids))
    link_status = linkage['link_status']
    link_status_display = _link_status_to_display(link_status)
    link_status_expected = _link_status_to_expected(link_status)
    link_desc = linkage['link_desc']
    link_evidence = linkage['link_evidence']
    trace_status = linkage['trace_status']
    trace_status_display = _trace_status_to_display(trace_status)
    trace_status_expected = _trace_status_to_expected(trace_status)
    trace_desc = linkage['trace_desc']
    overall_verdict = linkage['overall_verdict']
    cross_release_status = linkage['cross_release_status']
    cross_release_status_display = _cross_release_status_to_display(cross_release_status)
    cross_release_status_expected = _cross_release_status_to_expected(cross_release_status)
    cross_release_desc = linkage['cross_release_desc']
    
    # Short title extraction
    short_title = title
    if 'procurement of' in title.lower():
        words = title.split()
        stop_words = {'of', 'the', 'and', 'for', 'a', 'an', 'in', 'on', 'to', 'with'}
        for i, word in enumerate(words):
            if word.lower() in ['procurement', 'supply', 'purchase']:
                # Find the next non-stop-word
                j = i + 1
                while j < len(words) and words[j].lower() in stop_words:
                    j += 1
                if j < len(words):
                    short_title = words[j]
                    break
    if not short_title or short_title == title:
        short_title = title
    
    # Build the brief - matching CASE_PACKET.md format exactly
    lines = []
    
    # Header
    lines.append("# Portable Case Packet — Sunlight UK Procurement Integrity Verification")
    lines.append("")
    lines.append(f"**Case ID:** `{ocid}`  ")
    lines.append(f"**Title:** {title}  ")
    lines.append(f"**Generated:** 2026-12-04T00:00:00Z  ")
    lines.append(f"**Schema:** `sunlight.case-history.v1`  ")
    lines.append(f"**Verifier:** `python3 case_history.py case.json` → compare with `case.sha256`")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 1: The Question
    lines.append("## 1. The Question")
    lines.append("")
    lines.append(f"> **Can we establish the award-to-contract chain for this {source_name} process and assess procurement integrity risk?**")
    lines.append("")
    
    # What was authorized
    auth_parts = []
    if procurement_method:
        auth_parts.append(f"{procurement_method.capitalize()} award")
    else:
        auth_parts.append("Award")
    if procurement_method_details:
        auth_parts.append(f"({procurement_method_details})")
    if legal_basis_id:
        auth_parts.append(f"under {legal_basis_id}")
    if legal_basis_scheme:
        auth_parts.append(f"({legal_basis_scheme})")
    if award_amounts_by_currency:
        for curr, amt in award_amounts_by_currency.items():
            auth_parts.append(f"{_format_amount_no_currency(amt)} {curr}")
    lines.append(f"- What was authorized? → {' '.join(auth_parts)}")
    
    # What was awarded
    awarded_parts = []
    if award_ids:
        awarded_parts.append(f"Award ID `{award_ids[0]}`")
    if award_amounts_by_currency:
        for curr, amt in award_amounts_by_currency.items():
            awarded_parts.append(f"{_format_amount_no_currency(amt)} {curr}")
    if supplier.get('name'):
        supplier_name = supplier['name']
        supplier_country = supplier.get('country', '')
        if supplier_country:
            awarded_parts.append(f"to {supplier_name} ({supplier_country})")
        else:
            awarded_parts.append(f"to {supplier_name}")
    lines.append(f"- What was awarded? → {' '.join(awarded_parts)}")
    
    # What changed
    changed_parts = []
    if contract_award_ids:
        if len(set(contract_award_ids)) == 1 and contract_award_ids[0] == (award_ids[0] if award_ids else ''):
            changed_parts.append(f"Contract notice references Award ID `{contract_award_ids[0]}` (same ID)")
        else:
            changed_parts.append(f"Contract notice references Award ID `{contract_award_ids[0]}` (different ID)")
    if contract_amounts_by_currency:
        for curr, amt in contract_amounts_by_currency.items():
            changed_parts.append(f"value in {curr} {_format_amount_no_currency(amt)}")
    lines.append(f"- What changed? → {', '.join(changed_parts)}")
    
    # What was paid
    has_payments = False
    for link in financial_links:
        if link.get('contract', {}).get('implementation', {}).get('transactions'):
            has_payments = True
    if has_payments:
        lines.append("- What was paid? → Payment transactions observed in captured releases")
    else:
        lines.append("- What was paid? → No payment transactions observed in captured releases")
    
    # What was delivered
    if contract_dates:
        lines.append(f"- What was delivered? → Contract period {contract_dates[0]} to TBD, delivery not yet due")
    else:
        lines.append("- What was delivered? → Contract delivery not yet due")
    
    # Who reported
    lines.append(f"- Who reported each fact? → {source_name} (both award and contract notices)")
    
    # What could investigator establish - use authoritative assessment data
    findings = []
    if link_status == 'UNRESOLVED':
        findings.append("No cross-release award-contract link via awardID")
    
    # Use authoritative currency comparisons from assessment layer
    currency_comparisons = linkage.get('coverage', {}).get('currency_comparisons', [])
    for cc in currency_comparisons:
        if cc.get('status') == 'DIFFERENT_CURRENCY':
            award_curr = cc.get('award_currency') or 'unknown'
            contract_curr = cc.get('contract_currency') or 'unknown'
            award_amt = cc.get('award_amount')
            contract_amt = cc.get('contract_amount')
            award_str = f"{award_curr}"
            if award_amt is not None:
                award_str += f" {_format_amount_no_currency(award_amt)}"
            contract_str = f"{contract_curr}"
            if contract_amt is not None:
                contract_str += f" {_format_amount_no_currency(contract_amt)}"
            findings.append(f"currency mismatch ({award_str} vs {contract_str})")
            break  # Only need one mismatch finding
    
    if len(award_ids) > 1:
        findings.append(f"award ID mismatch ({', '.join(award_ids)})")
    elif contract_award_ids and award_ids and contract_award_ids[0] != award_ids[0]:
        findings.append(f"award ID mismatch ({award_ids[0]} vs {contract_award_ids[0]})")
    
    if findings:
        lines.append(f"- What could an investigator establish? → **{'**; **'.join(findings)}**")
    else:
        lines.append("- What could an investigator establish? → Award-to-contract chain appears consistent")
    
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 2: Verified Result
    lines.append("## 2. Verified Result")
    lines.append("")
    lines.append("| Dimension | Finding | Evidence | Confidence |")
    lines.append("|-----------|---------|----------|------------|")
    
    # Award-Contract Link
    lines.append(f"| **Award-Contract Link** | **{link_status_display}** — {link_desc} | {link_evidence} | High |")
    
    # Currency Consistency - use authoritative assessment layer's currency comparisons
    currency_comparisons = linkage.get('coverage', {}).get('currency_comparisons', [])
    
    # Determine overall currency status from comparisons
    has_mismatch = any(cc.get('status') == 'DIFFERENT_CURRENCY' for cc in currency_comparisons)
    has_unknown = any(cc.get('status') == 'UNKNOWN_CURRENCY' for cc in currency_comparisons)
    
    if has_mismatch:
        currency_status = "MISMATCH"
    elif has_unknown:
        currency_status = "UNKNOWN"
    else:
        currency_status = "MATCH"
    
    # Build currency description from comparisons
    if currency_comparisons:
        # Group by currency pair for summary
        currency_pairs = []
        for cc in currency_comparisons:
            award_curr = cc.get('award_currency') or 'unknown'
            contract_curr = cc.get('contract_currency') or 'unknown'
            award_amt = cc.get('award_amount')
            contract_amt = cc.get('contract_amount')
            status = cc.get('status')
            
            award_str = f"{award_curr}"
            if award_amt is not None:
                award_str += f" {_format_amount_no_currency(award_amt)}"
            
            contract_str = f"{contract_curr}"
            if contract_amt is not None:
                contract_str += f" {_format_amount_no_currency(contract_amt)}"
            
            if status == 'DIFFERENT_CURRENCY':
                currency_pairs.append(f"Award in {award_str}, Contract in {contract_str} (mismatch)")
            elif status == 'SAME_CURRENCY':
                currency_pairs.append(f"Award and Contract both in {award_curr}")
            elif status == 'UNKNOWN_CURRENCY':
                currency_pairs.append(f"Currency unknown: {cc.get('reason', 'missing currency data')}")
            else:
                currency_pairs.append(f"Award in {award_str}, Contract in {contract_str}")
        
        currency_desc = "; ".join(currency_pairs)
        currency_evidence = "; ".join([cc.get('evidence', '') for cc in currency_comparisons if cc.get('evidence')])
    else:
        # No validated currency comparisons available - cannot determine consistency
        currency_status = "NOT_COMPARABLE"
        if award_currencies and contract_currencies:
            award_curr_str = ', '.join([f"{curr} {_format_amount_no_currency(award_amounts_by_currency.get(curr, 0))}" for curr in award_currencies])
            contract_curr_str = ', '.join([f"{curr} {_format_amount_no_currency(contract_amounts_by_currency.get(curr, 0))}" for curr in contract_currencies])
            currency_desc = f"Award in {award_curr_str}, Contract in {contract_curr_str} (no validated relationship)"
            currency_evidence = "No validated award-contract relationship for currency comparison"
        elif award_currencies:
            award_curr_str = ', '.join([f"{curr} {_format_amount_no_currency(award_amounts_by_currency.get(curr, 0))}" for curr in award_currencies])
            currency_desc = f"Award in {award_curr_str}"
            currency_evidence = f"No contracts to compare; Release 1 award.value.currency={award_currencies[0] if award_currencies else 'N/A'}"
        else:
            currency_desc = "No award or contract currencies observed"
            currency_evidence = "Insufficient data for currency comparison"
    
    lines.append(f"| **Currency Consistency** | **{currency_status}** — {currency_desc} | {currency_evidence} | High |")
    
    # Procurement Method
    legal_basis_desc = ""
    # Derive justification from legal basis in the data
    # PA23 Sch.5 intellectual property exemption only applies to direct awards
    if procurement_method.lower() == 'direct' and legal_basis_id == '2023/54' and legal_basis_scheme == 'UKPGA':
        legal_basis_desc = "intellectual property exemption (PA23 Sch.5)"
    elif legal_basis_id:
        legal_basis_desc = f"{legal_basis_id} exemption"
    if procurement_method_details:
        proc_desc = f"Single supplier, {legal_basis_desc}"
    else:
        proc_desc = f"Single supplier, {legal_basis_desc}" if legal_basis_desc else "Single supplier"
    lines.append(f"| **Procurement Method** | **{procurement_method.upper()} AWARD** — {proc_desc} | tender.procurementMethod={procurement_method}; rationale={legal_basis_id} | High |")
    
    # Competition
    if procurement_method.lower() == 'direct':
        comp_desc = f"Direct award, no competition expected"
    elif procurement_method.lower() == 'selective':
        comp_desc = f"Selective procedure"
    elif procurement_method.lower() == 'open':
        comp_desc = f"Open procedure"
    else:
        comp_desc = f"No competition expected"
    lines.append(f"| **Competition** | **NOT APPLICABLE** — {comp_desc} | procurementMethod={procurement_method}, 1 tenderer implied | High |")
    
    # Financial Trace
    trace_evidence = f"release_finance: {len(all_release_ids)} releases, {sum(1 for l in financial_links if l.get('status') == 'unresolved')} cross-release links"
    lines.append(f"| **Financial Trace** | **{trace_status_display}** — {trace_desc} | {trace_evidence} | High |")
    
    lines.append("")
    
    lines.append(f"**Overall Structural Verdict:** {overall_verdict}")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 3: Source Trail
    lines.append("## 3. Source Trail")
    lines.append("")
    lines.append("| # | Source | Publisher | Notice Type | Published | Captured | OCID | Release ID | Key Fields |")
    lines.append("|---|--------|-----------|-------------|-----------|----------|------|------------|------------|")
    
    for i, od in enumerate(obs_data, 1):
        # Determine notice type
        tag = od.get('tag', '').lower()
        if 'award' in tag and 'contract' in tag:
            notice_type = 'Award notice'
        elif 'award' in tag:
            notice_type = 'Award notice'
        elif 'contract' in tag:
            notice_type = 'Contract notice'
        else:
            notice_type = tag.capitalize() + ' notice'
        
        # Build key fields - matching CASE_PACKET.md format
        key_fields_parts = []
        if od.get('procurement_method'):
            key_fields_parts.append(f"tender.procurementMethod={od['procurement_method']}")
        if od.get('awards'):
            for award in od['awards']:
                if award.get('id'):
                    key_fields_parts.append(f"award.id={award['id']}")
                if award.get('amount'):
                    key_fields_parts.append(f"award.value={{amount:{award['amount']},currency:{award['currency']}}}")
        if od.get('contracts'):
            for contract in od['contracts']:
                if contract.get('awardID'):
                    key_fields_parts.append(f"contracts[0].awardID={contract['awardID']}")
                if contract.get('amount'):
                    key_fields_parts.append(f"contracts[0].value={{amount:{contract['amount']},currency:{contract['currency']}}}")
        if od.get('suppliers'):
            supplier_names = ', '.join([s['name'] for s in od['suppliers'] if s.get('name')])
            if supplier_names:
                key_fields_parts.append(f"supplier={supplier_names}")
        
        key_fields = ', '.join(key_fields_parts)
        
        lines.append(f"| {i} | {source_name} | `{publisher_domain}` | {notice_type} | {od.get('published_at', '')} | {od.get('captured_at', '')} | `{ocid}` | `{od.get('release_id', '')}` | {key_fields} |")
    
    lines.append("")
    lines.append("**Evidence References:**")
    for i, od in enumerate(obs_data, 1):
        lines.append(f"- Obs {i}: `sunlight.evidence-reference.v1` source={od.get('source', '')} identifier={od.get('release_id', '')} retained_sha256=<computed> published_at={od.get('published_at', '')} captured_at={od.get('captured_at', '')}")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 4: Financial Links
    lines.append("## 4. Financial Links")
    lines.append("")
    lines.append("```")
    
    # Build financial links per release
    for i, od in enumerate(obs_data):
        release_id = od.get('release_id', '')
        published = od.get('published_at', '')
        
        # Check if this is an award notice or contract notice
        tag = od.get('tag', '').lower()
        has_awards = bool(od.get('awards'))
        has_contracts = bool(od.get('contracts'))
        
        if has_awards and not has_contracts:
            # Award notice
            lines.append(f"Release {i+1} (Award Notice): {release_id}")
            for award in od['awards']:
                aid = award.get('id', '')
                amount = award.get('amount', 0)
                currency = award.get('currency', '')
                supplier_names = ', '.join(award.get('suppliers', []) if isinstance(award.get('suppliers'), list) else [])
                
                # Format award ID as OCID + award ID
                full_award_id = f"{ocid}-{aid}" if aid and not aid.startswith('ocds-') else aid
                lines.append(f"  Award: {full_award_id} ({currency} {_format_amount_no_currency(amount)})")
                lines.append("    │")
                lines.append(f"    ├─ Published: {published[:10]} ({source_name})")
                if supplier.get('full_identifier'):
                    lines.append(f"    ├─ Supplier: {supplier.get('name', '')} ({supplier.get('full_identifier', '')})")
                else:
                    lines.append(f"    ├─ Supplier: {supplier.get('name', '')}")
                lines.append("    └─ Status: No linked contract in this release")
                lines.append("")
        
        elif has_contracts:
            # Contract notice
            lines.append(f"Release {i+1} (Contract Notice): {release_id}")
            for award in od.get('awards', []):
                aid = award.get('id', '')
                amount = award.get('amount')
                currency = award.get('currency', '')
                full_award_id = f"{ocid}-{aid}" if aid and not aid.startswith('ocds-') else aid
                if amount is not None and amount > 0:
                    lines.append(f"  Award: {full_award_id} ({currency} {_format_amount_no_currency(amount)})")
                else:
                    lines.append(f"  Award: {full_award_id} (no value in this release)")
                lines.append("    │")
            for contract in od['contracts']:
                cid = contract.get('id', '')
                aid = contract.get('awardID', '')
                amount = contract.get('amount')
                currency = contract.get('currency', '')
                status = contract.get('status', '')
                date_signed = contract.get('dateSigned', '')
                above_threshold = contract.get('aboveThreshold', False)
                
                if amount is not None:
                    lines.append(f"  Contract: {cid} ({currency} {_format_amount_no_currency(amount)})")
                else:
                    lines.append(f"  Contract: {cid} ({currency} no value)")
                lines.append("    │")
                lines.append(f"    ├─ Signed: {date_signed[:10]} ({source_name})")
                lines.append(f"    ├─ Above threshold: {'Yes' if above_threshold else 'No'}")
                lines.append(f"    ├─ Status: {status.capitalize() if status else 'Active'}")
                
                # Check if contract awardID matches an award in the same release
                same_release_match = False
                for award in od.get('awards', []):
                    if award.get('id') == aid:
                        same_release_match = True
                        break
                if same_release_match:
                    lines.append(f"    ├─ AwardID: {aid} ✓ MATCHES award in SAME release")
                else:
                    # Check if it matches award in different release
                    cross_match = aid in [a.get('id') for a in all_awards if a.get('id') != aid]
                    if cross_match:
                        lines.append(f"    ├─ AwardID: {aid} (exists in other release)")
                    else:
                        lines.append(f"    ├─ AwardID: {aid} (no matching award found)")
                
                if currency_mismatch and currency != (award_currencies[0] if award_currencies else ''):
                    mismatch_curr = award_currencies[0] if award_currencies else 'award currency'
                    lines.append(f"    └─ Currency: {currency} (MISMATCH with award in {mismatch_curr})")
                else:
                    lines.append(f"    └─ Currency: {currency}")
                lines.append("")
    
    # Add cross-release link to Financial Links section for parser
    if cross_release_status == 'NOT_APPLICABLE':
        lines.append("Cross-release link: NOT APPLICABLE")
    elif cross_release_status == 'UNRESOLVED':
        lines.append("Cross-release link: UNRESOLVED")
    elif cross_release_status == 'AMBIGUOUS':
        lines.append("Cross-release link: AMBIGUOUS")
    elif cross_release_status == 'RESOLVED':
        lines.append("Cross-release link: RESOLVED")
    else:
        lines.append("Cross-release link: UNKNOWN")
    
    lines.append("```")
    lines.append("")
    
    # Use cross_release_status from linkage assessment for consistency
    cross_release_status = linkage['cross_release_status']
    cross_release_status_display = _cross_release_status_to_display(cross_release_status)
    cross_release_status_expected = _cross_release_status_to_expected(cross_release_status)
    if cross_release_status == 'NOT_APPLICABLE':
        lines.append(f"**Cross-release link: NOT APPLICABLE** — {cross_release_desc}")
    elif cross_release_status == 'UNRESOLVED':
        first_award = award_ids[0] if award_ids else 'N/A'
        second_award = award_ids[1] if len(award_ids) > 1 else (contract_award_ids[0] if contract_award_ids else 'N/A')
        contract_award = contract_award_ids[0] if contract_award_ids else 'N/A'
        lines.append(f"**Cross-release link: NONE** — Award ID `{first_award}` ≠ Award ID `{second_award}`. Contract references award ID `{contract_award}` which only exists in a later release.")
    elif cross_release_status == 'AMBIGUOUS':
        lines.append(f"**Cross-release link: AMBIGUOUS** — {cross_release_desc}")
    elif cross_release_status == 'RESOLVED':
        lines.append(f"**Cross-release link: RESOLVED** — {cross_release_desc}")
    else:
        lines.append(f"**Cross-release link: UNKNOWN** — {cross_release_desc}")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 5: Competing Explanations
    lines.append("## 5. Competing Explanations")
    lines.append("")
    
    if len(award_ids) > 1:
        first_award = award_ids[0]
        second_award = award_ids[1] if len(award_ids) > 1 else (contract_award_ids[0] if contract_award_ids else 'N/A')
        lines.append(f"**Award ID Mismatch ({first_award} vs {second_award}):**")
        lines.append(f"- **Explanation A (Correction):** Release 2 supersedes Release 1; award was re-issued with new ID `{second_award}`. The contract correctly references the current award.")
        lines.append(f"- **Explanation B (Error):** Release 2 incorrectly uses a different award ID. The contract should reference award ID `{first_award}` from Release 1.")
        lines.append("- **Explanation C (Separate Awards):** Two separate awards under same OCID (e.g., different lots). But both releases have single lot.")
        lines.append("")
    
    if currency_mismatch:
        lines.append("**Currency reconciliation**")
        lines.append("- Check the signed contract and any recorded exchange rate. Conversion is unconfirmed.")
        lines.append("- Check whether the publisher entered the currency correctly.")
        supplier_country = supplier.get('country', '')
        if supplier_country:
            lines.append(f"- **Explanation C (Reporting):** Supplier {supplier.get('name', 'unknown')} is {supplier_country}-based; contract may be denominated in {', '.join(contract_currencies)}.")
        else:
            lines.append(f"- **Explanation C (Reporting):** Contract may be denominated in {', '.join(contract_currencies)} for commercial reasons.")
        lines.append("")
    
    lines.append("**Investigator Action:** ")
    if len(award_ids) <= 1:
        lines.append(f"1. Check award references with {buyer.get('name') or 'the buyer'} against the signed contract")
    elif buyer.get('name'):
        lines.append(f"1. Contact {buyer['name']} to clarify award ID change between releases")
    else:
        lines.append("1. Contact buyer to clarify award ID change between releases")
    lines.append(f"2. Verify contract currency with both buyer and supplier ({supplier.get('name', 'supplier')})")
    if len(all_release_ids) > 1:
        lines.append("3. Confirm whether the later release supersedes the earlier release")
    else:
        lines.append("3. Monitor for future contract notices")
    lines.append("4. Monitor for payment transactions in future contract implementation updates")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 6: Remaining Unknowns
    lines.append("## 6. Remaining Unknowns")
    lines.append("")
    lines.append("| Unknown | Impact | How to Resolve |")
    lines.append("|---------|--------|----------------|")
    if len(award_ids) > 1:
        first_award = award_ids[0]
        second_award = award_ids[1] if len(award_ids) > 1 else (contract_award_ids[0] if contract_award_ids else 'N/A')
        lines.append(f"| Why award ID changed from {first_award} to {second_award} | Cross-release link unresolved | Query buyer/publisher for release relationship |")
    if currency_mismatch:
        award_curr = ', '.join(award_currencies)
        contract_curr = ', '.join(contract_currencies)
        lines.append(f"| Contract currency {contract_curr} vs award {award_curr} | Financial reconciliation blocked | Verify with buyer/supplier which is correct |")
    if len(all_release_ids) > 1:
        lines.append("| Whether later release supersedes earlier release | Determines which award is authoritative | Check publication dates and notice types |")
    lines.append("| Payment transactions | Financial trace incomplete | Monitor future implementation.transactions |")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 7: What Would Change the Conclusion
    lines.append("## 7. What Would Change the Conclusion")
    lines.append("")
    lines.append("| New Evidence | Effect |")
    lines.append("|--------------|--------|")
    if len(award_ids) > 1:
        lines.append("| Official confirmation later release supersedes earlier release | Award ID from later release becomes authoritative; link resolved within that release |")
    if currency_mismatch:
        lines.append("| Contract currency corrected to match award currency | Currency mismatch resolved; financial trace consistent |")
    lines.append("| Payment transaction linking to contract | Financial trace extended to payment |")
    if procurement_method.lower() == 'direct':
        lines.append("| Evidence of competitive process | Would reassess procurement method classification |")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 8: Offline Verification
    lines.append("## 8. Offline Verification")
    lines.append("")
    lines.append("```bash")
    lines.append("# 1. Extract bundle")
    lines.append("unzip sunlight-case-replay.zip -d case_packet")
    lines.append("cd case_packet")
    lines.append("")
    lines.append("# 2. Run verifier (no network, no Sunlight installation needed)")
    lines.append("python3 case_history.py case.json")
    lines.append("# Output: <SHA-256 digest>")
    lines.append("")
    lines.append("# 3. Compare with case.sha256")
    lines.append("cat case.sha256")
    lines.append("# Must match exactly")
    lines.append("")
    lines.append("# 4. Tamper detection")
    lines.append("# Edit case.json → change any field → re-run verifier")
    lines.append("# Digest will differ → detects replacement or corruption")
    lines.append("```")
    lines.append("")
    lines.append("**Trusted Digest:** Keep a separate, offline copy of `case.sha256` (e.g., printed, stored in separate system) to detect full-bundle replacement.")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    # Section 9: Professional Brief
    lines.append("## 9. Professional Brief for Procurement Analyst")
    lines.append("")
    lines.append(f"**Subject:** Structural verification of {short_title} ({ocid})")
    lines.append("")
    lines.append("**Executive Summary:**  ")
    
    if link_status == 'FULLY_LINKED' and trace_status == 'INCOMPLETE':
        lines.append(f"{linkage['link_desc']}. {trace_desc}.")
    elif link_status in ('UNRESOLVED', 'AMBIGUOUS', 'PARTIALLY_LINKED') or currency_mismatch:
        lines.append(f"The award-to-contract chain for this {source_name} process **cannot be verified** across the {len(all_release_ids)} published releases. ")
        if len(award_ids) >= 2:
            lines.append(f"The award notice (Release {all_release_ids[0]}) contains Award ID `{award_ids[0]}` valued at {', '.join([f'{curr} {_format_amount_no_currency(award_amounts_by_currency.get(curr, 0))}' for curr in award_currencies])}. ")
            lines.append(f"The contract notice (Release {all_release_ids[1] if len(all_release_ids) > 1 else all_release_ids[0]}) contains a different Award ID `{contract_award_ids[0] if contract_award_ids else award_ids[1] if len(award_ids) > 1 else 'N/A'}` and a contract referencing that ID, valued at {', '.join([f'{curr} {_format_amount_no_currency(contract_amounts_by_currency.get(curr, 0))}' for curr in contract_currencies])}. ")
        elif currency_mismatch:
            lines.append(f"The award notice contains Award ID `{award_ids[0]}` valued at {', '.join([f'{curr} {_format_amount_no_currency(award_amounts_by_currency.get(curr, 0))}' for curr in award_currencies])}. ")
            lines.append(f"The contract notice contains a contract valued at {', '.join([f'{curr} {_format_amount_no_currency(contract_amounts_by_currency.get(curr, 0))}' for curr in contract_currencies])} with different currency. ")
        # Check if numeric values are the same
        same_numeric = False
        if len(award_currencies) == 1 and len(contract_currencies) == 1:
            award_amt = award_amounts_by_currency.get(award_currencies[0], 0)
            contract_amt = contract_amounts_by_currency.get(contract_currencies[0], 0)
            if award_amt == contract_amt:
                same_numeric = True
        if same_numeric:
            lines.append("The numeric values match but currencies differ, and the award IDs don't match across releases.")
        else:
            lines.append("The numeric values differ and currencies differ, and the award IDs don't match across releases.")
    elif link_status in ('NO_CONTRACT_OBSERVED', 'NOT_APPLICABLE'):
        lines.append(f"The award-to-contract chain for this {source_name} process **cannot be verified** — no contract observed in captured releases. ")
        lines.append(f"The award notice (Release {all_release_ids[0]}) contains Award ID `{award_ids[0]}` valued at {', '.join([f'{curr} {_format_amount_no_currency(award_amounts_by_currency.get(curr, 0))}' for curr in award_currencies])}. ")
        lines.append("No contract notice was captured for this procurement.")
    else:
        lines.append(f"The award-to-contract chain for this {source_name} process **can be verified** across the {len(all_release_ids)} published releases. ")
        lines.append(f"The award notice (Release {all_release_ids[0]}) contains Award ID `{award_ids[0]}` valued at {', '.join([f'{curr} {_format_amount_no_currency(award_amounts_by_currency.get(curr, 0))}' for curr in award_currencies])}. ")
        if contract_amounts_by_currency:
            lines.append(f"The contract notice (Release {all_release_ids[1] if len(all_release_ids) > 1 else all_release_ids[0]}) contains a contract referencing that ID, valued at {', '.join([f'{curr} {_format_amount_no_currency(contract_amounts_by_currency.get(curr, 0))}' for curr in contract_currencies])}. ")
        lines.append("The values and IDs are consistent.")
    lines.append("")
    
    lines.append("**Risk Indicators (not allegations):")
    if link_status in ('UNRESOLVED', 'AMBIGUOUS', 'PARTIALLY_LINKED'):
        first_award = award_ids[0] if award_ids else 'N/A'
        second_award = award_ids[1] if len(award_ids) > 1 else (contract_award_ids[0] if contract_award_ids else 'N/A')
        lines.append(f"- ⚠️ **Cross-release link {link_status}:** Award ID `{first_award}` ≠ Award ID `{second_award}` — no verifiable chain")
    for pair in currency_comparisons:
        if pair['status'] == 'DIFFERENT_CURRENCY':
            lines.append(f"- **Currency MISMATCH** — Award {pair['award_currency']} "
                         f"{pair['award_amount'] or 'unknown'} vs contract {pair['contract_currency']} "
                         f"{pair['contract_amount'] or 'unknown'}. Financial equivalence is unconfirmed.")
    if procurement_method.lower() == 'direct' and legal_basis_id:
        # Use legal basis from data
        lines.append(f"- ✅ **Direct award properly justified:** {legal_basis_id} exemption documented")
    if supplier.get('country') and buyer.get('name'):
        # Check if supplier country differs from buyer country (use actual country codes from data)
        buyer_country = buyer.get('country', 'GB')  # Default to GB if not specified
        supplier_country = supplier.get('country', '')
        if supplier_country and supplier_country != buyer_country:
            lines.append(f"- ⚠️ **Foreign supplier:** {supplier['name']} ({supplier_country}) — jurisdiction mismatch indicator")
    lines.append("")
    
    lines.append("**Recommended Actions:**")
    if len(award_ids) <= 1:
        lines.append(f"1. Check award references with {buyer.get('name') or 'the buyer'} against the signed contract")
    elif buyer.get('name'):
        lines.append(f"1. Contact {buyer['name']} to clarify award ID change between releases")
    else:
        lines.append("1. Contact buyer to clarify award ID change between releases")
    lines.append(f"2. Verify contract currency with both buyer and supplier ({supplier.get('name', 'supplier')})")
    if len(all_release_ids) > 1:
        lines.append("3. Confirm whether the later release supersedes the earlier release")
    else:
        lines.append("3. Monitor for future contract notices")
    lines.append("4. Monitor for payment transactions in future contract implementation updates")
    lines.append("")
    lines.append("**Evidence Preservation:** This case packet is offline-replayable. The SHA-256 digest in `case.sha256` binds the evidence, rules, and conclusion. Any tampering with `case.json` will be detected on verification.")
    lines.append("")
    lines.append("---")
    lines.append("")
    
    lines.append("*This packet is a structural risk indicator, not an allegation of wrongdoing. Human investigation required for any flagged items.*")
    
    return '\n'.join(lines)

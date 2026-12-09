"""Shared monetary normalization and currency comparison utilities.

This module provides the single authoritative implementation for monetary
normalization and currency comparison used by all financial analysis
and rendering paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, getcontext
from typing import Any, Optional, Literal

# Set high precision for exact decimal arithmetic
getcontext().prec = 50


class MonetaryStatus:
    """Explicit states for monetary value interpretation."""
    KNOWN_POSITIVE = "KNOWN_POSITIVE"      # Known positive amount with valid currency
    KNOWN_ZERO = "KNOWN_ZERO"              # Explicit zero amount with valid currency
    NEGATIVE = "NEGATIVE"                  # Negative amount (financial adjustment)
    MISSING_AMOUNT = "MISSING_AMOUNT"      # Amount field missing or null
    MISSING_CURRENCY = "MISSING_CURRENCY"  # Currency field missing or null
    MALFORMED_AMOUNT = "MALFORMED_AMOUNT"  # Amount cannot be parsed as Decimal
    NON_FINITE = "NON_FINITE"              # NaN, Infinity, -Infinity
    INVALID_CURRENCY = "INVALID_CURRENCY"  # Currency code invalid/unsupported
    UNKNOWN = "UNKNOWN"                    # Other unsupported monetary interpretation


class RoundedJSONNumber(float):
    """A JSON number whose decimal value would change through float retention."""


def checked_json_number(token):
    number = float(token)
    if Decimal(str(number)) != Decimal(token):
        return RoundedJSONNumber(number)
    return number


@dataclass(frozen=True)
class NormalizedMonetary:
    """Result of monetary normalization with explicit status."""
    amount: Optional[Decimal]
    currency: Optional[str]
    status: str  # One of MonetaryStatus values
    original_amount: Any
    original_currency: Any
    
    def is_known_positive(self) -> bool:
        return self.status == MonetaryStatus.KNOWN_POSITIVE
    
    def is_known_zero(self) -> bool:
        return self.status == MonetaryStatus.KNOWN_ZERO
    
    def is_negative(self) -> bool:
        return self.status == MonetaryStatus.NEGATIVE
    
    def has_known_amount(self) -> bool:
        return self.amount is not None
    
    def has_known_currency(self) -> bool:
        return self.currency is not None and self.currency != ''


@dataclass(frozen=True)
class CurrencyComparison:
    """Result of currency comparison between award and contract."""
    award_currency: Optional[str]
    contract_currency: Optional[str]
    status: Literal["SAME_CURRENCY", "DIFFERENT_CURRENCY", "UNKNOWN_CURRENCY", "NOT_COMPARABLE", "AMBIGUOUS_RELATIONSHIP"]
    award_amount: Optional[Decimal]
    contract_amount: Optional[Decimal]
    evidence: str
    reason: Optional[str] = None
    
    def is_comparable(self) -> bool:
        return self.status in ("SAME_CURRENCY", "DIFFERENT_CURRENCY")
    
    def is_mismatch(self) -> bool:
        return self.status == "DIFFERENT_CURRENCY"


def normalize_monetary(amount_obj: Any) -> NormalizedMonetary:
    """Normalize a monetary amount object to Decimal with explicit status.
    
    Args:
        amount_obj: Dictionary with 'amount' and 'currency' keys, or None
        
    Returns:
        NormalizedMonetary with explicit status and validated values
    """
    if amount_obj is None:
        return NormalizedMonetary(
            amount=None,
            currency=None,
            status=MonetaryStatus.MISSING_AMOUNT,
            original_amount=None,
            original_currency=None
        )
    
    if not isinstance(amount_obj, dict):
        return NormalizedMonetary(
            amount=None,
            currency=None,
            status=MonetaryStatus.MALFORMED_AMOUNT,
            original_amount=amount_obj,
            original_currency=None
        )
    
    original_amount = amount_obj.get('amount')
    original_currency = amount_obj.get('currency')
    
    # Check currency
    currency = original_currency
    if currency is None or currency == '':
        return NormalizedMonetary(
            amount=None,
            currency=None,
            status=MonetaryStatus.MISSING_CURRENCY,
            original_amount=original_amount,
            original_currency=original_currency
        )
    
    # Normalize amount
    if original_amount is None:
        return NormalizedMonetary(
            amount=None,
            currency=currency,
            status=MonetaryStatus.MISSING_AMOUNT,
            original_amount=original_amount,
            original_currency=original_currency
        )
    
    try:
        dec = Decimal(str(original_amount))
        if not dec.is_finite():
            return NormalizedMonetary(
                amount=None,
                currency=currency,
                status=MonetaryStatus.NON_FINITE,
                original_amount=original_amount,
                original_currency=original_currency
            )
        
        if dec == 0:
            return NormalizedMonetary(
                amount=Decimal('0'),
                currency=currency,
                status=MonetaryStatus.KNOWN_ZERO,
                original_amount=original_amount,
                original_currency=original_currency
            )
        
        if dec < 0:
            return NormalizedMonetary(
                amount=dec,
                currency=currency,
                status=MonetaryStatus.NEGATIVE,
                original_amount=original_amount,
                original_currency=original_currency
            )
        
        return NormalizedMonetary(
            amount=dec,
            currency=currency,
            status=MonetaryStatus.KNOWN_POSITIVE,
            original_amount=original_amount,
            original_currency=original_currency
        )
        
    except (ValueError, TypeError, ArithmeticError):
        return NormalizedMonetary(
            amount=None,
            currency=currency,
            status=MonetaryStatus.MALFORMED_AMOUNT,
            original_amount=original_amount,
            original_currency=original_currency
        )


def compare_currencies(
    award_amount_obj: Any,
    contract_amount_obj: Any,
    relationship_status: str = "unknown"
) -> CurrencyComparison:
    """Compare award and contract currencies with explicit status.
    
    This is the single authoritative currency comparison used by all
    financial analysis and rendering paths.
    
    Args:
        award_amount_obj: Award's amount object (dict with amount/currency)
        contract_amount_obj: Contract's amount object (dict with amount/currency)
        relationship_status: Status of the award-contract relationship
        
    Returns:
        CurrencyComparison with explicit status and evidence
    """
    award_norm = normalize_monetary(award_amount_obj)
    contract_norm = normalize_monetary(contract_amount_obj)
    
    award_currency = award_norm.currency
    contract_currency = contract_norm.currency
    award_amount = award_norm.amount
    contract_amount = contract_norm.amount
    
    # Check for invalid/non-finite monetary values first
    if award_norm.status != MonetaryStatus.KNOWN_POSITIVE and award_norm.status != MonetaryStatus.KNOWN_ZERO and award_norm.status != MonetaryStatus.NEGATIVE:
        return CurrencyComparison(
            award_currency=award_currency,
            contract_currency=contract_currency,
            status="UNKNOWN_CURRENCY",
            award_amount=award_amount,
            contract_amount=contract_amount,
            evidence="award monetary value invalid or missing",
            reason=f"Award monetary value is {award_norm.status.lower().replace('_', ' ')}"
        )
    
    if contract_norm.status != MonetaryStatus.KNOWN_POSITIVE and contract_norm.status != MonetaryStatus.KNOWN_ZERO and contract_norm.status != MonetaryStatus.NEGATIVE:
        return CurrencyComparison(
            award_currency=award_currency,
            contract_currency=contract_currency,
            status="UNKNOWN_CURRENCY",
            award_amount=award_amount,
            contract_amount=contract_amount,
            evidence="contract monetary value invalid or missing",
            reason=f"Contract monetary value is {contract_norm.status.lower().replace('_', ' ')}"
        )
    
    # Build evidence string
    evidence_parts = []
    if award_currency:
        evidence_parts.append(f"award:{award_currency}")
    if contract_currency:
        evidence_parts.append(f"contract:{contract_currency}")
    evidence = "; ".join(evidence_parts) if evidence_parts else "no currency data"
    
    # Check for unknown/missing currencies
    if not award_currency and not contract_currency:
        return CurrencyComparison(
            award_currency=award_currency,
            contract_currency=contract_currency,
            status="UNKNOWN_CURRENCY",
            award_amount=award_amount,
            contract_amount=contract_amount,
            evidence=evidence,
            reason="Both award and contract currencies are missing or unknown"
        )
    
    if not award_currency:
        return CurrencyComparison(
            award_currency=award_currency,
            contract_currency=contract_currency,
            status="UNKNOWN_CURRENCY",
            award_amount=award_amount,
            contract_amount=contract_amount,
            evidence=evidence,
            reason=f"Award currency missing; contract currency is {contract_currency}"
        )
    
    if not contract_currency:
        return CurrencyComparison(
            award_currency=award_currency,
            contract_currency=contract_currency,
            status="UNKNOWN_CURRENCY",
            award_amount=award_amount,
            contract_amount=contract_amount,
            evidence=evidence,
            reason=f"Contract currency missing; award currency is {award_currency}"
        )
    
    # Both currencies present - compare them
    if award_currency == contract_currency:
        return CurrencyComparison(
            award_currency=award_currency,
            contract_currency=contract_currency,
            status="SAME_CURRENCY",
            award_amount=award_amount,
            contract_amount=contract_amount,
            evidence=evidence,
            reason=f"Both award and contract use {award_currency}"
        )
    else:
        return CurrencyComparison(
            award_currency=award_currency,
            contract_currency=contract_currency,
            status="DIFFERENT_CURRENCY",
            award_amount=award_amount,
            contract_amount=contract_amount,
            evidence=evidence,
            reason=f"Award uses {award_currency}, contract uses {contract_currency} - different currencies regardless of amounts"
        )


def _format_amount_no_currency(amount: Any) -> str:
    """Format amount for display without currency suffix."""
    try:
        dec = Decimal(str(amount))
        if dec == dec.to_integral_value():
            return f"{dec:,.0f}"
        return f"{dec:,.2f}".rstrip('0').rstrip('.')
    except (ValueError, TypeError, ArithmeticError):
        return str(amount)


def format_monetary(amount: Optional[Decimal], currency: Optional[str]) -> str:
    """Format monetary value for display."""
    if amount is None or currency is None:
        return "unknown"
    try:
        dec = Decimal(str(amount))
        if dec == dec.to_integral_value():
            return f"{currency} {dec:,.0f}"
        return f"{currency} {dec:,.2f}".rstrip('0').rstrip('.')
    except (ValueError, TypeError, ArithmeticError):
        return f"{currency} {amount}"

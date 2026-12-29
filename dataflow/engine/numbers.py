"""Unified bounded decimal parsing shared across profiling, rules, and analysis."""

from decimal import Decimal, InvalidOperation
from typing import Any

DECIMAL_MAX_DIGITS = 38
DECIMAL_MAX_EXP = 308


def parse_bounded_decimal(value: Any) -> Decimal | None:
    """Return a finite bounded ``Decimal`` (<=38 digits, |exp| <= 308), or ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, Decimal):
            result = value
        elif isinstance(value, int):
            result = Decimal(value)
        elif isinstance(value, float):
            result = Decimal(str(value))
        elif isinstance(value, str):
            text = value.strip()
            if not text or "_" in text:
                return None
            result = Decimal(text)
        else:
            return None
        if not result.is_finite():
            return None
        if len(result.as_tuple().digits) > DECIMAL_MAX_DIGITS:
            return None
        if abs(result.adjusted()) > DECIMAL_MAX_EXP:
            return None
        return result
    except (InvalidOperation, ValueError):
        return None

"""Money is stored as integer cents everywhere so totals never drift from float rounding."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


def to_cents(value: str | Decimal) -> int:
    """Parse a dollar amount such as "12.50", "$1,204.00" or Decimal("3.1") into cents."""
    text = str(value).strip().replace("$", "").replace(",", "")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{value!r} is not a dollar amount") from None
    if not amount.is_finite():
        raise ValueError(f"{value!r} is not a dollar amount")
    if amount.as_tuple().exponent < -2:
        raise ValueError(f"{value!r} has more than two decimal places")
    return int(amount * 100)


def fmt(cents: int) -> str:
    """Format cents as dollars: 123456 -> "$1,234.56", -2000 -> "-$20.00"."""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"

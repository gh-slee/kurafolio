"""Split-consistent price jumps between two stored closes.

A ratio within three percent of an integer factor 2 to 10, or its reciprocal,
is treated as a probable split. The instance never applies an adjustment; it
marks the holding unresolved until a newer import carries the new quantity.
"""
from datetime import datetime
from decimal import Decimal, localcontext, ROUND_HALF_EVEN
from zoneinfo import ZoneInfo

from kurafolio.projection.positions import ARITHMETIC

TOLERANCE = Decimal("0.03")
FACTORS = range(2, 11)
_FRACTION_DIGITS = Decimal("0.000000000000000000000001")


def split_factor(previous: Decimal, new: Decimal) -> Decimal | None:
    """Return ``previous / new`` when it is within tolerance of n or 1/n."""
    if not isinstance(previous, Decimal) or not isinstance(new, Decimal):
        raise ValueError("Prices must be Decimal")
    if not previous.is_finite() or not new.is_finite() or previous <= 0 or new <= 0:
        raise ValueError("Prices must be positive and finite")
    with localcontext(ARITHMETIC):
        factor = previous / new
        for n in FACTORS:
            whole = Decimal(n)
            if abs(factor / whole - 1) <= TOLERANCE:
                return factor
            if abs((Decimal(1) / factor) / whole - 1) <= TOLERANCE:
                return factor
        return None


def factor_token(factor: Decimal) -> str:
    """Render a split factor as a plain decimal token with at most 24 fractional digits."""
    if not factor.is_finite() or factor <= 0:
        raise ValueError("Factor must be positive and finite")
    with localcontext(ARITHMETIC):
        quantized = factor.quantize(_FRACTION_DIGITS, rounding=ROUND_HALF_EVEN)
        return format(quantized.normalize(), 'f')


def newest_jump_start(rows) -> datetime | None:
    """Return the first detection time of the newest split jump for one listing."""
    ordered = sorted(rows, key=lambda row: (row[1], row[0]))
    if not ordered:
        return None
    start = ordered[0][1]
    for before_as_of, after_as_of in ordered[1:]:
        if before_as_of >= start:
            start = after_as_of
    return start


def previous_close(rows, new_as_of: datetime, zone) -> tuple[Decimal, datetime] | None:
    """Return the newest stored quote from an earlier local trading date."""
    if not isinstance(new_as_of, datetime) or new_as_of.tzinfo is None:
        raise ValueError("Quote time must be timezone-aware")
    tz = ZoneInfo(zone) if isinstance(zone, str) else (zone or ZoneInfo("UTC"))
    new_day = new_as_of.astimezone(tz).date()
    best = None
    for row in rows:
        as_of = row.as_of
        if as_of.tzinfo is None:
            continue
        if as_of.astimezone(tz).date() < new_day:
            if best is None or as_of > best.as_of:
                best = row
    if best is None:
        return None
    return best.price, best.as_of

"""One directed FX conversion path per currency pair.

Each leg is ``(fx_source, base, quote, operation)`` where the stored rate is
``quote`` units per ``base`` unit and the operation is ``"multiply"`` or an
exact ``"divide"`` under the caller's Decimal arithmetic context.
"""
from .currencies import DISPLAY_CURRENCIES

DISPLAY_SET = frozenset(DISPLAY_CURRENCIES)
_BOC_CODES = tuple(code for code in DISPLAY_CURRENCIES if code != "CAD")
_ECB_CODES = tuple(code for code in DISPLAY_CURRENCIES if code not in ("CAD", "EUR", "TWD"))


def _ecb_to_usd(source):
    if source == "USD":
        return ()
    if source == "EUR":
        return (("ecb", "EUR", "USD", "multiply"),)
    return (("ecb", "EUR", source, "divide"), ("ecb", "EUR", "USD", "multiply"))


def _usd_to_ecb(target):
    if target == "USD":
        return ()
    if target == "EUR":
        return (("ecb", "EUR", "USD", "divide"),)
    return (("ecb", "EUR", "USD", "divide"), ("ecb", "EUR", target, "multiply"))


def _ecb_path(source, target):
    if source == target:
        return ()
    if source == "EUR":
        return (("ecb", "EUR", target, "multiply"),)
    if target == "EUR":
        return (("ecb", "EUR", source, "divide"),)
    return (("ecb", "EUR", source, "divide"), ("ecb", "EUR", target, "multiply"))


def path(source: str, target: str):
    """Return the ordered legs from ``source`` to ``target``, or None if unlisted."""
    if not isinstance(source, str) or not isinstance(target, str):
        return None
    if source not in DISPLAY_SET or target not in DISPLAY_SET:
        return None
    if source == target:
        return ()
    if target == "CAD":
        return (("boc", source, "CAD", "multiply"),)
    if source == "CAD":
        return (("boc", target, "CAD", "divide"),)
    if source == "USD" and target == "TWD":
        return (("cbc", "USD", "TWD", "multiply"),)
    if source == "TWD" and target == "USD":
        return (("cbc", "USD", "TWD", "divide"),)
    if target == "TWD":
        return (*_ecb_to_usd(source), ("cbc", "USD", "TWD", "multiply"))
    if source == "TWD":
        return (("cbc", "USD", "TWD", "divide"), *_usd_to_ecb(target))
    return _ecb_path(source, target)


def quotes_for(target: str):
    """Return every ``(fx_source, base, quote)`` a listed-to-target conversion can use."""
    if target not in DISPLAY_SET:
        return ()
    keys = set()
    for source in DISPLAY_CURRENCIES:
        legs = path(source, target)
        if legs:
            keys.update((fx_source, base, quote) for fx_source, base, quote, _ in legs)
    return tuple(sorted(keys))

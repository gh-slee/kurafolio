"""Shared stored-plus-live FX resolution for analysis and the currencies route."""
from dataclasses import dataclass

from kurafolio.projection.references import usable_rates


@dataclass(frozen=True, slots=True)
class ResolvedRates:
    rates: tuple
    by_key: dict
    outcomes: dict
    attempted: frozenset


def resolve_rates(references, snapshot, stored_fx, required, day, now) -> ResolvedRates:
    available = {}
    if stored_fx is not None:
        for rate in usable_rates(stored_fx.rates, day):
            available[(rate.source, rate.base, rate.quote)] = rate
    for rate in usable_rates(snapshot.fx, day):
        available.setdefault((rate.source, rate.base, rate.quote), rate)
    required = sorted(set(required))
    missing = [key for key in required if key not in available]
    needed_sources = sorted({key[0] for key in missing})
    attempted = frozenset(needed_sources)
    outcomes = {}
    if needed_sources and hasattr(references, "rates_with_outcomes"):
        try:
            fetched, outcomes = references.rates_with_outcomes(needed_sources, now)
            outcomes = dict(outcomes or {})
        except Exception:
            fetched, outcomes = (), {}
    elif needed_sources and hasattr(references, "rates"):
        try:
            fetched = references.rates(needed_sources, now)
        except Exception:
            fetched = ()
    else:
        fetched = ()
    if needed_sources:
        fetched_map = {(rate.source, rate.base, rate.quote): rate
                       for rate in usable_rates(fetched or (), day)}
        for key in missing:
            if key in fetched_map:
                available[key] = fetched_map[key]
    rates = tuple(available[key] for key in sorted(available))
    return ResolvedRates(rates, available, outcomes, attempted)

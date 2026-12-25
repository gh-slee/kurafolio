"""Derive the market listings a user's accepted state needs.

The calculator and the refresh process derive the same set so the schedule
fetches exactly the listings the pages value. ``observed_before`` decides
whether a holding's source time predates a detected split.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from kurafolio.market.contract import Listing


@dataclass(frozen=True, slots=True)
class HeldListings:
    securities: frozenset[Listing]
    unlisted: tuple[tuple[str | None, str | None], ...]
    btc: bool


def _btc_instrument(instrument):
    from .positions import btc_equivalent
    return instrument.kind == 'CRYPTO' and btc_equivalent(instrument)


def held_listings(state) -> HeldListings:
    """Return the listings held by the accepted state, using the calculator's filters."""
    from .positions import counted_activities

    securities = set()
    unlisted = set()
    btc = False
    instruments = {}
    for head in state.holdings:
        if head.account.role == 'funding':
            continue
        for fact in head.positions:
            instruments[fact.instrument.id] = fact.instrument
            if fact.instrument.kind == 'CRYPTO' and fact.account.role == 'crypto':
                continue
            if fact.unsupported_reasons:
                continue
            if fact.instrument.kind == 'SECURITY':
                mic, ticker = fact.instrument.mic, fact.instrument.ticker
                if (isinstance(mic, str) and mic.isascii()
                        and isinstance(ticker, str) and ticker.isascii()):
                    try:
                        securities.add(Listing.of(mic, ticker))
                    except ValueError:
                        unlisted.add((mic, ticker))
                else:
                    unlisted.add((mic, ticker))
            elif _btc_instrument(fact.instrument):
                btc = True
    for activity in state.activities:
        for leg in activity.legs:
            instruments[leg.instrument.id] = leg.instrument
    if not btc:
        for item in counted_activities(state):
            instrument = instruments.get(item.instrument_id)
            if instrument is not None and _btc_instrument(instrument):
                btc = True
                break
    return HeldListings(frozenset(securities),
                        tuple(sorted(unlisted, key=lambda item: (item[0] or '', item[1] or ''))),
                        btc)


def observed_before(time: dict, instant: datetime) -> bool:
    """Whether a source time token is before ``instant`` (UTC).

    A ``date_only`` token counts as after only when its calendar date is after
    the instant's UTC date; malformed or legacy tokens are conservatively before.
    """
    if not isinstance(time, dict):
        return True
    tag, token = time.get('tag'), time.get('token')
    if not isinstance(token, str):
        return True
    utc = instant.replace(tzinfo=timezone.utc) if instant.tzinfo is None else instant.astimezone(timezone.utc)
    if tag == 'instant':
        try:
            parsed = datetime.fromisoformat(token)
        except ValueError:
            return True
        if parsed.tzinfo is None:
            return True
        return parsed < utc
    if tag == 'date_only':
        try:
            day = date.fromisoformat(token)
        except ValueError:
            return True
        return day <= utc.date()
    return True

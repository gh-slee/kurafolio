"""Exchange trading sessions and when a listing is due for a quote check."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

# MIC -> (time zone, open, close). Holidays are not modelled: a holiday fetch
# returns the provider's last close, which changes nothing.
SESSIONS = {
    "XTSE": ("America/Toronto", time(9, 30), time(16, 0)),
    "XTSX": ("America/Toronto", time(9, 30), time(16, 0)),
    "XNYS": ("America/New_York", time(9, 30), time(16, 0)),
    "XNAS": ("America/New_York", time(9, 30), time(16, 0)),
    "ARCX": ("America/New_York", time(9, 30), time(16, 0)),
    "BATS": ("America/New_York", time(9, 30), time(16, 0)),
    "XASE": ("America/New_York", time(9, 30), time(16, 0)),
}


def exchange_zone(mic):
    """Return the exchange time zone for a known MIC, or None."""
    entry = SESSIONS.get(mic)
    return ZoneInfo(entry[0]) if entry is not None else None


def _last_close(local_now, zone, close):
    day = local_now.date()
    for offset in range(8):
        candidate = day - timedelta(days=offset)
        if candidate.weekday() >= 5:
            continue
        when = datetime.combine(candidate, close, tzinfo=zone)
        if when <= local_now:
            return when
    return None


def due(listing, last_checked, now, settings, idle) -> bool:
    """Whether a listing should be fetched at ``now``.

    ``listing`` is a mapping or object with ``kind`` ('security' or 'crypto')
    and ``mic``. ``last_checked`` is the last check time (UTC) or None.
    """
    if last_checked is None:
        return True
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("Clock must be timezone-aware")
    now = now.astimezone(timezone.utc)
    last_checked = last_checked.astimezone(timezone.utc)
    kind = listing.get("kind") if isinstance(listing, dict) else getattr(listing, "kind", None)
    mic = listing.get("mic") if isinstance(listing, dict) else getattr(listing, "mic", None)
    if idle:
        return now >= last_checked + timedelta(seconds=settings.idle_interval_seconds)
    if kind == "crypto":
        return now >= last_checked + timedelta(seconds=settings.btc_interval_seconds)
    entry = SESSIONS.get(mic)
    if entry is None:
        return now >= last_checked + timedelta(seconds=settings.securities_interval_seconds)
    zone = ZoneInfo(entry[0])
    local_now = now.astimezone(zone)
    moment = local_now.time()
    if local_now.weekday() < 5 and entry[1] <= moment < entry[2]:
        return now >= last_checked + timedelta(seconds=settings.securities_interval_seconds)
    close = _last_close(local_now, zone, entry[2])
    if close is None:
        return False
    due_at = close + timedelta(seconds=settings.securities_interval_seconds)
    return now >= due_at and last_checked < due_at

"""Daily FX publication slots and the hourly retry policy."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

SLOTS = {
    "boc": ("America/Toronto", time(17, 0)),
    "ecb": ("Europe/Berlin", time(17, 0)),
    "cbc": ("Asia/Taipei", time(18, 0)),
}
CHECK_SECONDS = 3600
RETRY_HOURS_AFTER_SLOT = 4


def _field(check, name):
    if isinstance(check, dict):
        return check.get(name)
    return getattr(check, name, None)


def _datetime(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("FX check time must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _day(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = date.fromisoformat(value)
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError("FX newest date must be a date")
    return value


def _latest_slot(source, now):
    zone_name, at_time = SLOTS[source]
    zone = ZoneInfo(zone_name)
    local_now = now.astimezone(zone)
    for offset in range(8):
        candidate = local_now.date() - timedelta(days=offset)
        if candidate.weekday() >= 5:
            continue
        local_slot = datetime.combine(candidate, at_time, tzinfo=zone)
        slot = local_slot.astimezone(timezone.utc)
        if slot <= now:
            return slot, candidate
    raise ValueError("No FX slot found")


def fx_due(source, check, newest_date, now) -> bool:
    """Whether ``source`` is due for a check at ``now``."""
    if source not in SLOTS:
        raise ValueError("Unknown FX source")
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("Clock must be timezone-aware")
    now = now.astimezone(timezone.utc)
    if check is None:
        return True
    last_checked = _datetime(_field(check, "last_checked_at"))
    slot, slot_date = _latest_slot(source, now)
    if last_checked < slot:
        return True
    status = _field(check, "status")
    if status == "failed" and _field(check, "reason") != "no_data":
        return now >= last_checked + timedelta(seconds=CHECK_SECONDS)
    if status in ("fresh", "failed"):
        newest = _day(newest_date)
        if newest is not None and newest >= slot_date:
            return False
        deadline = slot + timedelta(hours=RETRY_HOURS_AFTER_SLOT)
        return last_checked + timedelta(seconds=CHECK_SECONDS) <= now <= deadline
    return True

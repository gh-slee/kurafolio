"""Supported values for the per-user preferences contract; the database checks only formats."""
from functools import cache
from importlib import resources

LOCALES = ("en-CA", "zh-TW", "zh-CN")
DEFAULTS = {"locale": "en-CA", "time_zone": "UTC", "reporting_currency": "CAD"}


@cache
def time_zones():
    """The IANA names pinned with the tzdata package, minus the test zone ``Factory``.

    Backward links such as ``US/Eastern`` stay valid. ``zoneinfo.available_timezones()`` also
    merges host files and ``ZoneInfo`` can match another letter case, so neither is a stable list.
    """
    text = resources.files("tzdata").joinpath("zones").read_text(encoding="utf-8")
    return frozenset(name for name in text.splitlines() if name and name != "Factory")


def zone(value):
    if type(value) is not str or value not in time_zones():
        raise ValueError("Unsupported time zone")
    return value

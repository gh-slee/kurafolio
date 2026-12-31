"""Operator settings for the scheduled and on-demand market refresh process.

The defaults approved by the owner on 2026-11-11 are the initial values below:
a five-minute Bitcoin interval, a fifteen-minute securities interval while the
exchange is open, sixty seconds between manual refreshes per instance and one
check a day on an idle instance. A configured interval below the provider's
licensed-delay floor is refused; an omitted default is raised to that floor.
"""
from dataclasses import dataclass
import json
from pathlib import Path

from .contract import DelayClass

MAX_CONFIG_BYTES = 4096
FLOORS = {DelayClass.REAL_TIME: 60, DelayClass.DELAYED: 900, DelayClass.END_OF_DAY: 86400}

_RANGES = {
    "btc_interval_seconds": (60, 86400),
    "securities_interval_seconds": (None, 86400),
    "manual_min_seconds": (30, 3600),
    "idle_after_seconds": (3600, 604800),
    "idle_interval_seconds": (3600, 604800),
    "max_listings": (1, 5000),
    "lease_seconds": (30, 300),
    "poll_seconds": (1, 30),
}


@dataclass(frozen=True, slots=True)
class RefreshSettings:
    btc: bool = True
    fx: bool = True
    btc_interval_seconds: int = 300
    securities_interval_seconds: int = 900
    manual_min_seconds: int = 60
    idle_after_seconds: int = 86400
    idle_interval_seconds: int = 86400
    max_listings: int = 500
    lease_seconds: int = 60
    poll_seconds: int = 2

    def __post_init__(self):
        if type(self.btc) is not bool:
            raise ValueError("Refresh setting btc must be true or false")
        if type(self.fx) is not bool:
            raise ValueError("Refresh setting fx must be true or false")
        for name, (low, high) in _RANGES.items():
            value = getattr(self, name)
            if type(value) is not int:
                raise ValueError(f"Refresh setting {name} must be an integer")
            if low is not None and value < low or value > high:
                raise ValueError(f"Refresh setting {name} is out of range")

    @classmethod
    def from_mapping(cls, data, *, delay_class):
        if not isinstance(data, dict) or not set(data) <= set(cls.__dataclass_fields__):
            raise ValueError("Unknown refresh configuration keys")
        if type(delay_class) is str:
            try:
                delay_class = DelayClass(delay_class)
            except ValueError:
                raise ValueError("Unknown delay class") from None
        if delay_class is None:
            delay_class = DelayClass.REAL_TIME
        if not isinstance(delay_class, DelayClass):
            raise ValueError("Unknown delay class")
        floor = FLOORS[delay_class]
        values = dict(data)
        explicit = "securities_interval_seconds" in values
        if not explicit:
            values["securities_interval_seconds"] = max(900, floor)
        elif (type(values["securities_interval_seconds"]) is not int
              or values["securities_interval_seconds"] < floor):
            raise ValueError("securities_interval_seconds is below the provider delay floor")
        return cls(**values)

    @classmethod
    def from_file(cls, path, *, delay_class):
        raw = Path(path).read_bytes()
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError("Refresh configuration file is too large")
        try:
            value = json.loads(raw)
        except ValueError:
            raise ValueError("Refresh configuration is not valid JSON") from None
        return cls.from_mapping(value, delay_class=delay_class)

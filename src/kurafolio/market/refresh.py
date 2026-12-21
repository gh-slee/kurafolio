"""One market refresh round: lease, due listings, fetch, splits and finish."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import logging
import threading
import uuid

from kurafolio.projection.references import btc_quote

from .contract import Listing, QuoteStatus
from .sessions import due, exchange_zone
from .splits import factor_token, previous_close, split_factor
from .store import BTC_KEY, MarketError

LOGGER = logging.getLogger("kurafolio.market")
BTC_TIMEOUT = 4


def _iso(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class RefreshRunner:
    def __init__(self, store, quotes, settings, *, btc_fetch, holder=None, logger=LOGGER):
        self._store = store
        self._quotes = quotes
        self._settings = settings
        self._btc_fetch = btc_fetch
        self._holder = str(holder) if holder is not None else str(uuid.uuid4())
        self._logger = logger
        self._token = None

    def _settings_payload(self):
        return {"manual_min_seconds": self._settings.manual_min_seconds}

    def _provider_name(self):
        provider = getattr(self._quotes, "provider", None)
        return getattr(provider, "name", "none")

    def _failure(self, key, kind, mic, symbol, reason):
        self._logger.warning("market refresh failed provider=%s listing=%s reason=%s",
                             self._provider_name(), key, reason)
        return {"key": key, "kind": kind, "mic": mic, "symbol": symbol,
                "outcome": "failure", "reason": reason}

    def _renew(self):
        try:
            acquired = self._store.acquire(self._holder, self._settings_payload(),
                                           seconds=self._settings.lease_seconds)
        except MarketError:
            return
        if acquired.get("leader") and acquired.get("token") == self._token:
            self._token = acquired["token"]

    def tick(self):
        acquired = self._store.acquire(self._holder, self._settings_payload(),
                                       seconds=self._settings.lease_seconds)
        if not acquired.get("leader"):
            return {"leader": False}
        self._token = acquired["token"]
        try:
            started = self._store.begin(self._holder, self._token)
        except MarketError as error:
            if error.code == "market_round_running":
                return {"leader": True, "round": None, "kind": None}
            if error.code == "market_lease_lost":
                return {"leader": False}
            raise
        round_value = started["round"]
        kind = started["kind"]
        now = _parse(started["now"])
        activity = self._store.last_activity()
        idle = activity is None or now - activity > timedelta(seconds=self._settings.idle_after_seconds)
        needed = sorted(self._store.needed(),
                        key=lambda item: (item["kind"], item.get("mic") or "", item["symbol"]))
        results = []
        targets = []
        for index, item in enumerate(needed):
            item_kind = item["kind"]
            mic = item.get("mic")
            symbol = item["symbol"]
            key = f"{mic}:{symbol}" if item_kind == "security" else f"CRYPTO:{symbol}-USD"
            target = {"key": key, "kind": item_kind, "mic": mic, "symbol": symbol}
            if index >= self._settings.max_listings:
                results.append(self._failure(key, item_kind, mic, symbol, "listing_limit"))
                continue
            if item_kind == "crypto" and not self._settings.btc:
                results.append(self._failure(key, item_kind, mic, symbol, "btc_disabled"))
                continue
            targets.append(target)
        checks = self._store.checks()
        selected = []
        for target in targets:
            if kind == "manual":
                selected.append(target)
                continue
            last_checked = checks.get(target["key"], {}).get("last_checked_at")
            if due(target, last_checked, now, self._settings, idle):
                selected.append(target)

        securities = [target for target in selected if target["kind"] == "security"]
        fresh_security = []
        if securities:
            listings = [Listing(target["mic"], target["symbol"]) for target in securities]
            answers = self._quotes.latest(listings)
            for target in securities:
                listing = Listing(target["mic"], target["symbol"])
                result = answers[listing]
                if result.status == QuoteStatus.FRESH and result.quote is not None:
                    quote = result.quote
                    item = {
                        "key": target["key"], "kind": "security", "mic": target["mic"],
                        "symbol": target["symbol"], "outcome": "quote",
                        "price": format(quote.price, "f"), "currency": quote.currency,
                        "as_of": _iso(quote.as_of), "fetched_at": _iso(quote.fetched_at),
                        "source": quote.source, "delay_class": quote.delay_class.value,
                        "evidence_sha256": quote.evidence_sha256,
                    }
                    results.append(item)
                    fresh_security.append(item)
                else:
                    reason = result.reason or "provider_error"
                    results.append(self._failure(target["key"], "security", target["mic"],
                                                 target["symbol"], reason))
            self._renew()
        crypto = [target for target in selected if target["kind"] == "crypto"]
        if crypto:
            try:
                quote, raw = btc_quote(self._btc_fetch, now, BTC_TIMEOUT)
                fetched = datetime.now(timezone.utc)
                results.append({
                    "key": BTC_KEY, "kind": "crypto", "mic": None, "symbol": "BTC",
                    "outcome": "quote", "price": format(quote.price, "f"), "currency": "USD",
                    "as_of": _iso(quote.as_of), "fetched_at": _iso(fetched),
                    "source": quote.source, "delay_class": "real_time",
                    "evidence_sha256": hashlib.sha256(raw).hexdigest(),
                })
            except Exception:
                results.append(self._failure(BTC_KEY, "crypto", None, "BTC", "provider_error"))
        if fresh_security:
            recent = self._store.recent_quotes([item["key"] for item in fresh_security])
            for item in fresh_security:
                rows = recent.get(item["key"], ())
                if not rows:
                    continue
                new_as_of = _parse(item["as_of"])
                zone = exchange_zone(item["mic"])
                previous = previous_close(rows, new_as_of, zone)
                if previous is None:
                    continue
                previous_price, previous_as_of = previous
                factor = split_factor(previous_price, Decimal(item["price"]))
                if factor is not None:
                    results.append({"flag": {
                        "key": item["key"], "before_as_of": _iso(previous_as_of),
                        "after_as_of": _iso(new_as_of), "factor": factor_token(factor),
                    }})
        try:
            counts = self._store.finish(self._holder, self._token, round_value, results)
        except MarketError as error:
            if error.code == "market_lease_lost":
                self._logger.warning("market refresh dropped round=%s code=market_lease_lost",
                                     round_value)
                return {"leader": True, "round": round_value, "lease_lost": True}
            raise
        return {"leader": True, "round": round_value, "kind": kind, **counts}

    def run(self, stop):
        try:
            while not stop.is_set():
                try:
                    self.tick()
                except MarketError as error:
                    self._logger.warning("market refresh failed code=%s", error.code)
                stop.wait(self._settings.poll_seconds)
        finally:
            if self._token is not None:
                try:
                    self._store.release(self._holder, self._token)
                except Exception:
                    pass

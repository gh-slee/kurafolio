"""One market refresh round: lease, due listings, fetch, splits and finish."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import logging
import re
import threading
import uuid

from kurafolio.projection.references import btc_quote

from .contract import FxBatch, Listing, NoData, ProviderError, QuoteStatus
from .fx_schedule import fx_due
from .sessions import due, exchange_zone
from .splits import factor_token, previous_close, split_factor
from .store import BTC_KEY, MarketError

LOGGER = logging.getLogger("kurafolio.market")
BTC_TIMEOUT = 4
NEEDED_CACHE_SECONDS = 60
BACKOFF_SECONDS = 60
FX_WRITE_FAILURE_PAUSE = timedelta(hours=1)

_UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
_MIC = re.compile(r"^[A-Z0-9]{4}$")
_SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,23}$")
_CRYPTO_SYMBOL = re.compile(r"^[A-Z0-9]{2,10}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_SOURCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_TOKEN = re.compile(r"^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$")
_TIMESTAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z$")
_EVIDENCE = re.compile(r"^[0-9a-f]{64}$")
_FLAG_KEY = re.compile(r"^[A-Z0-9]{4}:[A-Z0-9][A-Z0-9.-]{0,23}$")
_QUOTE_KEYS = frozenset(("key", "kind", "mic", "symbol", "outcome", "price", "currency",
                         "as_of", "fetched_at", "source", "delay_class", "evidence_sha256"))
_FAILURE_KEYS = frozenset(("key", "kind", "mic", "symbol", "outcome", "reason"))
_FLAG_KEYS = frozenset(("key", "before_as_of", "after_as_of", "factor"))


def _iso(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse(value):
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _valid_timestamp(value):
    if not isinstance(value, str) or _TIMESTAMP.fullmatch(value) is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _valid_positive_token(value):
    if not isinstance(value, str) or _TOKEN.fullmatch(value) is None:
        return False
    try:
        return Decimal(value) > 0
    except InvalidOperation:
        return False


def _valid_listing_fields(item, *, failure=False):
    kind = item.get("kind")
    key = item.get("key")
    if not isinstance(key, str) or not isinstance(kind, str):
        return False
    if kind == "security":
        mic, symbol = item.get("mic"), item.get("symbol")
        return (isinstance(mic, str) and isinstance(symbol, str)
                and _MIC.fullmatch(mic) is not None and _SYMBOL.fullmatch(symbol) is not None
                and key == f"{mic}:{symbol}")
    if kind == "crypto":
        symbol = item.get("symbol")
        if item.get("mic") is not None or not isinstance(symbol, str) or _CRYPTO_SYMBOL.fullmatch(symbol) is None:
            return False
        suffix = "USD" if failure else item.get("currency")
        return isinstance(suffix, str) and key == f"CRYPTO:{symbol}-{suffix}"
    return False


def _valid_quote(item):
    if not isinstance(item, dict) or set(item) != _QUOTE_KEYS:
        return False
    if item.get("outcome") != "quote" or not _valid_listing_fields(item):
        return False
    currency = item.get("currency")
    source = item.get("source")
    evidence = item.get("evidence_sha256")
    if not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None:
        return False
    if not isinstance(source, str) or _SOURCE.fullmatch(source) is None:
        return False
    if item.get("delay_class") not in ("real_time", "delayed", "end_of_day"):
        return False
    if evidence is not None and (not isinstance(evidence, str) or _EVIDENCE.fullmatch(evidence) is None):
        return False
    if not _valid_positive_token(item.get("price")):
        return False
    as_of = _valid_timestamp(item.get("as_of"))
    fetched_at = _valid_timestamp(item.get("fetched_at"))
    if as_of is None or fetched_at is None:
        return False
    return as_of <= fetched_at + timedelta(minutes=2)


def _valid_failure(item):
    if not isinstance(item, dict) or set(item) != _FAILURE_KEYS:
        return False
    if item.get("outcome") != "failure" or not _valid_listing_fields(item, failure=True):
        return False
    reason = item.get("reason")
    return isinstance(reason, str) and _CODE.fullmatch(reason) is not None


def _valid_flag(item):
    if not isinstance(item, dict) or set(item) != {"flag"}:
        return False
    flag = item.get("flag")
    if not isinstance(flag, dict) or set(flag) != _FLAG_KEYS:
        return False
    key = flag.get("key")
    if not isinstance(key, str) or _FLAG_KEY.fullmatch(key) is None:
        return False
    if not _valid_positive_token(flag.get("factor")):
        return False
    before = _valid_timestamp(flag.get("before_as_of"))
    after = _valid_timestamp(flag.get("after_as_of"))
    return before is not None and after is not None and before < after


class RefreshRunner:
    """Coordinate one lease-holding refresh process.

    A runner is single-threaded per holder; two runners always use different
    holders. The lease token and the database round state fence stale leaders.
    """

    def __init__(self, store, quotes, settings, *, btc_fetch, fx_sources=None, holder=None,
                 request_budget=None, logger=LOGGER):
        self._store = store
        self._quotes = quotes
        self._settings = settings
        self._btc_fetch = btc_fetch
        self._fx_sources = {source.name: source for source in (fx_sources or ())}
        self._holder = str(holder) if holder is not None else str(uuid.uuid4())
        self._logger = logger
        self._token = None
        if request_budget is None:
            request_budget = getattr(getattr(quotes, "limiter", None), "max_requests", 30)
        if type(request_budget) is not int or request_budget < 1:
            raise ValueError("request_budget must be a positive integer")
        self._request_budget = request_budget
        self._needed = None
        self._activity = None
        self._needed_at = None
        self._checks = None
        self._backoff_until = None
        self._abandoned_round = None
        self._fx_paused_until = {}

    def _settings_payload(self):
        return {"manual_min_seconds": self._settings.manual_min_seconds,
                "btc_interval_seconds": self._settings.btc_interval_seconds}

    def _provider_name(self):
        provider = getattr(self._quotes, "provider", None)
        return getattr(provider, "name", "none")

    def _clear_caches(self, *, checks_only=False):
        if checks_only:
            self._checks = None
            return
        self._needed = None
        self._activity = None
        self._needed_at = None
        self._checks = None

    def _load_needed(self, now, *, manual):
        fresh = (self._needed is not None and self._needed_at is not None
                 and timedelta(0) <= now - self._needed_at
                 < timedelta(seconds=NEEDED_CACHE_SECONDS))
        if manual or not fresh:
            self._activity = self._store.last_activity()
            self._needed = sorted(self._store.needed(),
                                  key=lambda item: (item["kind"], item.get("mic") or "", item["symbol"]))
            self._needed_at = now
        return self._needed, self._activity

    def _load_checks(self):
        if self._checks is None:
            self._checks = self._store.checks()
        return self._checks

    def _failure(self, key, kind, mic, symbol, reason):
        if not isinstance(reason, str) or _CODE.fullmatch(reason) is None:
            reason = "unexpected_shape"
        self._logger.warning("market refresh failed provider=%s listing=%s reason=%s",
                             self._provider_name(), key, reason)
        return {"key": key, "kind": kind, "mic": mic, "symbol": symbol,
                "outcome": "failure", "reason": reason}

    def _renew(self):
        try:
            acquired = self._store.acquire(self._holder, self._settings_payload(),
                                           seconds=self._settings.lease_seconds)
        except Exception:
            return False
        return bool(acquired.get("leader") and acquired.get("token") == self._token)

    def _lease_lost(self, round_value):
        self._logger.warning("market refresh dropped round=%s code=market_lease_lost",
                             round_value)
        self._abandoned_round = round_value
        self._clear_caches()
        return {"leader": True, "round": round_value, "lease_lost": True}

    def _oldest_key(self, checks, target):
        last = checks.get(target["key"], {}).get("last_checked_at")
        when = datetime.min.replace(tzinfo=timezone.utc) if last is None else _parse(last)
        return (last is not None, when, target["key"])

    def _select_targets(self, needed, checks, kind, now, idle, results):
        targets = []
        for index, item in enumerate(needed):
            item_kind = item["kind"]
            mic = item.get("mic")
            symbol = item["symbol"]
            key = f"{mic}:{symbol}" if item_kind == "security" else f"CRYPTO:{symbol}-USD"
            target = {"key": key, "kind": item_kind, "mic": mic, "symbol": symbol}
            if index >= self._settings.max_listings:
                failure = self._failure(key, item_kind, mic, symbol, "listing_limit")
                results.append(failure if _valid_failure(failure)
                               else self._failure(key, item_kind, mic, symbol, "unexpected_shape"))
                continue
            if item_kind == "crypto" and not self._settings.btc:
                failure = self._failure(key, item_kind, mic, symbol, "btc_disabled")
                results.append(failure if _valid_failure(failure)
                               else self._failure(key, item_kind, mic, symbol, "unexpected_shape"))
                continue
            if kind == "manual":
                targets.append(target)
                continue
            last_checked = checks.get(key, {}).get("last_checked_at")
            if due(target, last_checked, now, self._settings, idle):
                targets.append(target)
        return targets

    def _refresh_fx(self, now):
        if not self._settings.fx or not self._fx_sources:
            return True
        if not hasattr(self._store, "fx_checks") or not hasattr(self._store, "fx_newest_dates"):
            return True
        try:
            checks = self._store.fx_checks()
            newest = self._store.fx_newest_dates()
        except Exception:
            self._logger.warning("market fx refresh failed code=operation_failed")
            return True
        order = tuple(name for name in ("boc", "ecb", "cbc") if name in self._fx_sources)
        order += tuple(sorted(name for name in self._fx_sources if name not in order))
        day = now.astimezone(timezone.utc).date()
        for source_name in order:
            paused_until = self._fx_paused_until.get(source_name)
            if paused_until is not None:
                if now < paused_until:
                    continue
                self._fx_paused_until.pop(source_name, None)
            check = checks.get(source_name)
            if not fx_due(source_name, check, newest.get(source_name), now):
                continue
            item = None
            try:
                result = self._fx_sources[source_name].fetch(day)
                if isinstance(result, FxBatch):
                    item = {
                        "source": source_name, "status": "fresh",
                        "source_url": result.source_url,
                        "fetched_at": _iso(result.fetched_at),
                        "evidence_sha256": result.evidence_sha256,
                        "rates": [{
                            "base": rate.base, "quote": rate.quote,
                            "rate": format(rate.rate, "f"),
                            "effective_date": rate.effective_date.isoformat(),
                        } for rate in result.rates],
                    }
                elif isinstance(result, NoData):
                    item = {"source": source_name, "status": "failed", "reason": result.reason}
                    self._logger.warning("market fx refresh failed source=%s code=%s",
                                         source_name, result.reason)
                else:
                    raise ValueError("unexpected FX source result")
            except Exception as error:
                code = error.code if isinstance(error, ProviderError) else "provider_error"
                if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", code):
                    code = "provider_error"
                item = {"source": source_name, "status": "failed", "reason": code}
                self._logger.warning("market fx refresh failed source=%s code=%s", source_name, code)
            stored = False
            try:
                self._store.record_fx(self._holder, self._token, [item])
                stored = True
            except Exception as error:
                code = error.code if isinstance(error, MarketError) else "operation_failed"
                if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", code):
                    code = "operation_failed"
                self._logger.warning("market fx refresh failed source=%s code=%s", source_name, code)
                if code == "market_lease_lost":
                    return False
                try:
                    self._store.record_fx(self._holder, self._token, [
                        {"source": source_name, "status": "failed", "reason": code}])
                    stored = True
                except Exception as retry_error:
                    retry_code = (retry_error.code if isinstance(retry_error, MarketError)
                                  else "operation_failed")
                    if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", retry_code):
                        retry_code = "operation_failed"
                    self._logger.warning("market fx refresh failed source=%s code=%s",
                                         source_name, retry_code)
                    if retry_code == "market_lease_lost":
                        return False
                if not self._renew():
                    self._logger.warning("market fx refresh failed source=%s code=market_lease_lost",
                                         source_name)
                    return False
                if stored:
                    self._fx_paused_until.pop(source_name, None)
                else:
                    self._fx_paused_until[source_name] = now + FX_WRITE_FAILURE_PAUSE
                continue
            if not self._renew():
                self._logger.warning("market fx refresh failed source=%s code=market_lease_lost",
                                     source_name)
                return False
            if stored:
                self._fx_paused_until.pop(source_name, None)
        return True

    def tick(self):
        acquired = self._store.acquire(self._holder, self._settings_payload(),
                                       seconds=self._settings.lease_seconds)
        if not acquired.get("leader"):
            self._clear_caches()
            self._abandoned_round = None
            self._token = None
            return {"leader": False}
        old_token = self._token
        self._token = acquired["token"]
        if old_token is not None and old_token != self._token:
            self._clear_caches()
            self._abandoned_round = None
        now = _parse(acquired["now"])
        if not self._refresh_fx(now):
            self._token = None
            self._clear_caches()
            return {"leader": True, "round": None}
        manual = self._store.manual_pending()
        abandoned_pending = self._abandoned_round is not None
        recovery_only = False
        needed = activity = None
        if not manual:
            needed, activity = self._load_needed(now, manual=False)
            idle = (activity is None
                    or now - activity > timedelta(seconds=self._settings.idle_after_seconds))
            backoff_active = self._backoff_until is not None and now < self._backoff_until
            if not abandoned_pending and backoff_active:
                return {"leader": True, "round": None}
            checks = self._load_checks()
            due_any = False
            for item in needed:
                item_kind = item["kind"]
                mic = item.get("mic")
                symbol = item["symbol"]
                key = f"{mic}:{symbol}" if item_kind == "security" else f"CRYPTO:{symbol}-USD"
                last_checked = checks.get(key, {}).get("last_checked_at")
                target = {"key": key, "kind": item_kind, "mic": mic, "symbol": symbol}
                if due(target, last_checked, now, self._settings, idle):
                    due_any = True
                    break
            if not abandoned_pending and not due_any:
                return {"leader": True, "round": None}
            recovery_only = abandoned_pending and (backoff_active or not due_any)
        try:
            started = self._store.begin(self._holder, self._token)
        except MarketError as error:
            if error.code == "market_round_running":
                return {"leader": True, "round": None, "kind": None}
            if error.code == "market_lease_lost":
                self._clear_caches()
                self._abandoned_round = None
                self._token = None
                return {"leader": False}
            raise
        self._abandoned_round = None
        round_value = None
        try:
            round_value = started["round"]
            kind = started["kind"]
            started_now = _parse(started["now"])
            if kind == "manual":
                recovery_only = False
                needed, activity = self._load_needed(started_now, manual=True)
            elif needed is None:
                needed, activity = self._load_needed(started_now, manual=False)
            if recovery_only:
                try:
                    counts = self._store.finish(self._holder, self._token, round_value, [])
                except MarketError as error:
                    if error.code == "market_lease_lost":
                        return self._lease_lost(round_value)
                    raise
                self._clear_caches(checks_only=True)
                self._abandoned_round = None
                return {"leader": True, "round": round_value, "kind": kind, **counts}
            idle = (activity is None
                    or started_now - activity > timedelta(seconds=self._settings.idle_after_seconds))
            results = []
            checks = self._load_checks()
            targets = self._select_targets(needed, checks, kind, started_now, idle, results)
            securities = [target for target in targets if target["kind"] == "security"]
            securities.sort(key=lambda target: self._oldest_key(checks, target))
            provider = getattr(self._quotes, "provider", None)
            skipped_for_budget = False
            if provider is None:
                capped = securities
                batches = [capped] if capped else []
            else:
                batch_size = max(1, int(provider.max_batch_size))
                cap = self._request_budget * batch_size
                skipped_for_budget = len(securities) > cap
                capped = securities[:cap]
                batches = [capped[offset:offset + batch_size]
                           for offset in range(0, len(capped), batch_size)]
            fresh_security = []
            saw_rate_limited = False
            for batch in batches:
                if not batch:
                    continue
                listings = [Listing(target["mic"], target["symbol"]) for target in batch]
                answers = self._quotes.latest(listings)
                for target in batch:
                    listing = Listing(target["mic"], target["symbol"])
                    result = answers[listing]
                    if result.reason == "rate_limited":
                        saw_rate_limited = True
                        continue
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
                        if _valid_quote(item):
                            results.append(item)
                            fresh_security.append(item)
                        else:
                            results.append(self._failure(target["key"], "security", target["mic"],
                                                         target["symbol"], "unexpected_shape"))
                    else:
                        reason = result.reason or "provider_error"
                        failure = self._failure(target["key"], "security", target["mic"],
                                                target["symbol"], reason)
                        results.append(failure)
                if not self._renew():
                    return self._lease_lost(round_value)
            crypto = [target for target in targets if target["kind"] == "crypto"]
            if crypto:
                try:
                    quote, raw = btc_quote(self._btc_fetch, started_now, BTC_TIMEOUT)
                    fetched = datetime.now(timezone.utc)
                    item = {
                        "key": BTC_KEY, "kind": "crypto", "mic": None, "symbol": "BTC",
                        "outcome": "quote", "price": format(quote.price, "f"), "currency": "USD",
                        "as_of": _iso(quote.as_of), "fetched_at": _iso(fetched),
                        "source": quote.source, "delay_class": "real_time",
                        "evidence_sha256": hashlib.sha256(raw).hexdigest(),
                    }
                    if _valid_quote(item):
                        results.append(item)
                    else:
                        results.append(self._failure(BTC_KEY, "crypto", None, "BTC",
                                                     "unexpected_shape"))
                except Exception:
                    results.append(self._failure(BTC_KEY, "crypto", None, "BTC", "provider_error"))
                if not self._renew():
                    return self._lease_lost(round_value)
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
                        flag = {"flag": {
                            "key": item["key"], "before_as_of": _iso(previous_as_of),
                            "after_as_of": _iso(new_as_of), "factor": factor_token(factor),
                        }}
                        if _valid_flag(flag):
                            results.append(flag)
            if kind == "scheduled" and (skipped_for_budget or saw_rate_limited):
                self._backoff_until = now + timedelta(seconds=BACKOFF_SECONDS)
            try:
                counts = self._store.finish(self._holder, self._token, round_value, results)
            except MarketError as error:
                if error.code == "market_lease_lost":
                    return self._lease_lost(round_value)
                raise
            self._clear_caches(checks_only=True)
            self._abandoned_round = None
            return {"leader": True, "round": round_value, "kind": kind, **counts}
        except Exception as error:
            if round_value is not None:
                self._abandoned_round = round_value
            code = error.code if isinstance(error, MarketError) else "operation_failed"
            self._logger.warning("market refresh abandoned round=%s code=%s", round_value, code)
            raise

    def run(self, stop):
        try:
            while not stop.is_set():
                try:
                    self.tick()
                except Exception as error:
                    code = error.code if isinstance(error, MarketError) else "operation_failed"
                    self._logger.warning("market refresh failed code=%s", code)
                    self._clear_caches()
                stop.wait(self._settings.poll_seconds)
        finally:
            if self._token is not None:
                try:
                    self._store.release(self._holder, self._token)
                except Exception:
                    pass

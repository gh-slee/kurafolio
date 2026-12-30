"""Read public valuation references without accessing portfolio data or files."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
from threading import Event, Lock
from typing import Protocol
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from kurafolio import prices
from kurafolio.market.contract import FxBatch, FxRate, NoData
from kurafolio.market.fx_paths import path, quotes_for
from kurafolio.market.fx_sources import MAX_RESPONSE_BYTES, default_fx_sources

from .model import CryptoQuote, FxTable, ValuationInputs


BTC_URL = 'https://api.exchange.coinbase.com/products/BTC-USD/candles'


def usable_rates(rates, day: date):
    """Return the newest usable rate per source and pair for ``day``."""
    chosen = {}
    for rate in rates:
        if not isinstance(rate, FxRate):
            continue
        age = (day - rate.effective_date).days
        if age < 0 or age > 10:
            continue
        key = (rate.source, rate.base, rate.quote)
        previous = chosen.get(key)
        if previous is None or rate.effective_date > previous.effective_date:
            chosen[key] = rate
    return tuple(chosen[key] for key in sorted(chosen))


def _utc_day(value: datetime) -> date:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError('Valuation time must be timezone-aware')
    return value.astimezone(timezone.utc).date()


@dataclass(frozen=True, slots=True)
class ReferenceSnapshot:
    valuation_time: datetime
    btc: CryptoQuote | None
    fx: tuple[FxRate, ...] = ()

    def inputs(self, currency: str) -> ValuationInputs:
        day = _utc_day(self.valuation_time)
        usable = usable_rates(self.fx, day)
        allowed = set(quotes_for(currency))
        selected = tuple(rate for rate in usable
                         if (rate.source, rate.base, rate.quote) in allowed)
        table = FxTable(selected) if selected else None
        native = FxTable(usable) if usable else None
        return ValuationInputs(self.valuation_time, (currency,), table, {},
                               {'BTC': self.btc} if self.btc is not None else {},
                               native_fx=native)


class References(Protocol):
    def snapshot(self) -> ReferenceSnapshot: ...

    def rates(self, sources, now: datetime): ...


class FixedReferences:
    def __init__(self, snapshot: ReferenceSnapshot):
        self._snapshot = snapshot

    def snapshot(self) -> ReferenceSnapshot:
        return self._snapshot

    def rates(self, sources, now: datetime):
        names = (sources,) if isinstance(sources, str) else tuple(dict.fromkeys(sources))
        wanted = set(names)
        return tuple(sorted((rate for rate in self._snapshot.fx if rate.source in wanted),
                            key=lambda rate: (rate.source, rate.base, rate.quote,
                                              rate.effective_date)))


def utc_now():
    return datetime.now(timezone.utc)


class _SnapshotCache:
    def __init__(self, clock, snapshot_seconds):
        self._clock = clock
        self._snapshot_window = timedelta(seconds=snapshot_seconds)
        self._snapshot = None
        self._lock = Lock()

    def snapshot(self) -> ReferenceSnapshot:
        now = self._clock().astimezone(timezone.utc).replace(microsecond=0)
        previous = self._snapshot
        if previous is not None and now < previous.valuation_time + self._snapshot_window:
            return previous
        if not self._lock.acquire(blocking=previous is None):
            return previous
        try:
            current = self._snapshot
            if current is None or now >= current.valuation_time + self._snapshot_window:
                current = self._refresh(now)
                self._snapshot = current
            return current
        finally:
            self._lock.release()


class NoReferences(_SnapshotCache):
    def __init__(self, *, clock=utc_now, snapshot_seconds=60):
        super().__init__(clock, snapshot_seconds)

    def _refresh(self, time):
        return ReferenceSnapshot(time, None, ())

    def rates(self, sources, now: datetime):
        return ()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Accept only HTTP 200 from the requested reference URL.
        return None


def _download(url, timeout):
    request = Request(url, headers={'User-Agent': 'Kurafolio/1.0'})
    opener = build_opener(HTTPSHandler(context=prices.tls_context()), _NoRedirect())
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise OSError('Reference request failed')
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise OSError('Reference response too large')
        return raw


def btc_quote(fetch, now: datetime, timeout: float) -> tuple[CryptoQuote, bytes]:
    """Fetch the latest one-minute BTC/USD candle and return it with the response bytes."""
    query = urlencode({'granularity': 60, 'start': (now - timedelta(minutes=10)).isoformat(),
                       'end': now.isoformat()})
    raw = fetch(f'{BTC_URL}?{query}', timeout)
    raw_bytes = raw.encode('utf-8') if isinstance(raw, str) else bytes(raw)
    rows = json.loads(raw, parse_float=Decimal)
    candle = prices.select_candle(rows, now.isoformat())
    quote = CryptoQuote('BTC', Decimal(candle['close']), 'USD',
                        datetime.fromisoformat(candle['candle_end']), 'Coinbase Exchange')
    return quote, raw_bytes


class LiveReferences(_SnapshotCache):
    def __init__(self, *, fetch=None, clock=utc_now, snapshot_seconds=60,
                 fx_seconds=3600, retry_seconds=60, timeout=4, fx_sources=None):
        super().__init__(clock, snapshot_seconds)
        self._fetch = fetch if fetch is not None else _download
        self._fx_window = timedelta(seconds=fx_seconds)
        self._retry_window = timedelta(seconds=retry_seconds)
        self._timeout = timeout
        self._sources = {}
        self._clock = clock
        if fx_sources is None:
            fx_sources = default_fx_sources(fetch=fetch, clock=clock)
        self._fx_sources = {source.name: source for source in fx_sources}
        self._fx_cache = {}
        self._fx_pending = {}
        self._fx_lock = Lock()

    def _reference(self, key, provider, now, window):
        cached = self._sources.get(key)
        if cached is not None and now < cached[1]:
            return cached[0]
        try:
            result = provider(now)
        except Exception:
            # A provider failure leaves only its own reference unavailable.
            result = None
        self._sources[key] = (result, now + (window if result is not None else self._retry_window))
        return result

    def _refresh(self, now):
        btc = self._reference('BTC', self._btc, now, timedelta(0))
        return ReferenceSnapshot(now, btc, ())

    def _btc(self, now):
        return btc_quote(self._fetch, now, self._timeout)[0]

    def rates(self, sources, now: datetime):
        names = (sources,) if isinstance(sources, str) else tuple(dict.fromkeys(sources))
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ValueError('FX clock must be timezone-aware')
        day = now.astimezone(timezone.utc).date()
        attempted_at = self._clock().astimezone(timezone.utc)
        result = []
        for name in names:
            adapter = self._fx_sources.get(name)
            if adapter is None:
                continue
            while True:
                with self._fx_lock:
                    cached = self._fx_cache.get(name)
                    if cached is not None and attempted_at < cached[0]:
                        outcome, rates = cached[1], cached[2]
                        owner = False
                        pending = None
                        break
                    pending = self._fx_pending.get(name)
                    if pending is None:
                        pending = Event()
                        self._fx_pending[name] = pending
                        owner = True
                        break
                pending.wait()
            if owner:
                try:
                    try:
                        answer = adapter.fetch(day)
                        if isinstance(answer, FxBatch):
                            outcome, rates = 'ok', answer.rates
                        elif isinstance(answer, NoData):
                            outcome, rates = 'no_data', ()
                        else:
                            outcome, rates = 'failed', ()
                    except Exception:
                        outcome, rates = 'failed', ()
                    expiry = attempted_at + (self._fx_window if outcome in ('ok', 'no_data')
                                             else self._retry_window)
                    with self._fx_lock:
                        self._fx_cache[name] = (expiry, outcome, rates)
                finally:
                    with self._fx_lock:
                        self._fx_pending.pop(name, None)
                        pending.set()
            if outcome in ('ok', 'no_data'):
                result.extend(rates)
        return tuple(result)

    def rate_outcomes(self, sources):
        names = (sources,) if isinstance(sources, str) else tuple(dict.fromkeys(sources))
        with self._fx_lock:
            return {name: self._fx_cache[name][1] for name in names
                    if name in self._fx_cache}

"""Official daily FX source adapters behind the MKT-009A contract shape.

Every adapter receives the fetch function and clock for tests, caps the
response, hashes the raw bytes and never sends user, portfolio or contact data.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

from .contract import FxBatch, FxRate, NoData, ProviderError
from .currencies import DISPLAY_CURRENCIES

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
TIMEOUT_SECONDS = 4
CLIENT_NAME = "Kurafolio/0.1"
WINDOW_DAYS = 10

BOC_URL = "https://www.bankofcanada.ca/valet/observations/group/FX_RATES_DAILY/json"
FRANKFURTER_URL = "https://api.frankfurter.dev/v2/rates"
CBC_URL = "https://www.cbc.gov.tw/tw/mp-1.html"

BOC_CODES = tuple(code for code in DISPLAY_CURRENCIES if code != "CAD")
ECB_CODES = tuple(code for code in DISPLAY_CURRENCIES if code not in ("CAD", "EUR", "TWD"))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download_fx(url, timeout=TIMEOUT_SECONDS):
    """Fetch one public source with TLS verification, no redirect and a byte cap."""
    from kurafolio import prices

    request = Request(url, headers={"User-Agent": CLIENT_NAME})
    opener = build_opener(HTTPSHandler(context=prices.tls_context()), _NoRedirect())
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise OSError("FX source request failed")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError("response_too_large")
        return raw


def _utc_now():
    return datetime.now(timezone.utc)


class _Adapter:
    name = ""

    def __init__(self, *, fetch=None, clock=None, timeout=TIMEOUT_SECONDS):
        if type(self).name not in ("boc", "ecb", "cbc"):
            raise ValueError("FX source name is fixed")
        self._fetch = download_fx if fetch is None else fetch
        self._clock = _utc_now if clock is None else clock
        if not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("FX timeout must be positive")
        self._timeout = timeout

    def _raw(self, url):
        try:
            value = self._fetch(url, self._timeout)
        except ProviderError:
            raise
        except Exception:
            raise ProviderError("provider_error") from None
        if isinstance(value, str):
            raw = value.encode("utf-8")
        elif isinstance(value, (bytes, bytearray)):
            raw = bytes(value)
        else:
            raise ProviderError("unexpected_shape")
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError("response_too_large")
        return raw

    def _batch(self, raw, rates, url):
        fetched_at = self._clock()
        if not isinstance(fetched_at, datetime):
            raise ProviderError("unexpected_shape")
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if not rates:
            return NoData("no_data")
        ordered = tuple(sorted(rates, key=lambda rate: (rate.base, rate.quote, rate.effective_date)))
        return FxBatch(self.name, ordered, url, fetched_at,
                       hashlib.sha256(raw).hexdigest())

    def _bounds(self, day):
        if not isinstance(day, date) or isinstance(day, datetime):
            raise ValueError("FX day must be a date")
        return day - timedelta(days=WINDOW_DAYS), day

    @staticmethod
    def _positive(value):
        if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
            raise ProviderError("unexpected_shape")
        try:
            rate = Decimal(str(value))
        except (InvalidOperation, ValueError):
            raise ProviderError("unexpected_shape") from None
        if not rate.is_finite() or rate <= 0:
            raise ProviderError("unexpected_shape")
        return rate

    @staticmethod
    def _add(rows, base, quote, effective_date, rate):
        key = (base, quote, effective_date)
        if key in rows and rows[key] != rate:
            raise ProviderError("unexpected_shape")
        rows[key] = rate


class BankOfCanadaFx(_Adapter):
    name = "boc"

    def fetch(self, day):
        start, end = self._bounds(day)
        url = f"{BOC_URL}?start_date={start.isoformat()}&end_date={end.isoformat()}"
        raw = self._raw(url)
        try:
            payload = json.loads(raw, parse_float=Decimal)
        except (ValueError, TypeError, UnicodeDecodeError):
            raise ProviderError("unexpected_shape") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("observations"), list):
            raise ProviderError("unexpected_shape")
        rows = {}
        for observation in payload["observations"]:
            if not isinstance(observation, dict):
                raise ProviderError("unexpected_shape")
            day_text = observation.get("d")
            if not isinstance(day_text, str):
                raise ProviderError("unexpected_shape")
            try:
                observed_day = date.fromisoformat(day_text)
            except ValueError:
                raise ProviderError("unexpected_shape") from None
            if observed_day > end:
                continue
            if observed_day < start:
                continue
            for code in BOC_CODES:
                key = f"FX{code}CAD"
                if key not in observation:
                    continue
                entry = observation[key]
                if not isinstance(entry, dict) or "v" not in entry:
                    raise ProviderError("unexpected_shape")
                rate = self._positive(entry["v"])
                self._add(rows, code, "CAD", observed_day, rate)
        rates = [FxRate(base, quote, rate, effective, self.name)
                 for (base, quote, effective), rate in rows.items()]
        return self._batch(raw, rates, url)


class EcbFx(_Adapter):
    name = "ecb"

    def fetch(self, day):
        start, end = self._bounds(day)
        quotes = ",".join(ECB_CODES)
        url = (f"{FRANKFURTER_URL}?base=EUR&quotes={quotes}&providers=ECB"
               f"&from={start.isoformat()}&to={end.isoformat()}")
        raw = self._raw(url)
        try:
            payload = json.loads(raw, parse_float=Decimal)
        except (ValueError, TypeError, UnicodeDecodeError):
            raise ProviderError("unexpected_shape") from None
        if not isinstance(payload, list):
            raise ProviderError("unexpected_shape")
        rows = {}
        for item in payload:
            if (not isinstance(item, dict)
                    or set(item) != {"date", "base", "quote", "rate"}):
                raise ProviderError("unexpected_shape")
            if item.get("base") != "EUR" or item.get("quote") not in ECB_CODES:
                raise ProviderError("unexpected_shape")
            if not isinstance(item.get("date"), str):
                raise ProviderError("unexpected_shape")
            try:
                observed_day = date.fromisoformat(item["date"])
            except ValueError:
                raise ProviderError("unexpected_shape") from None
            if observed_day > end:
                continue
            if observed_day < start:
                continue
            rate = self._positive(item.get("rate"))
            self._add(rows, "EUR", item["quote"], observed_day, rate)
        rates = [FxRate(base, quote, rate, effective, self.name)
                 for (base, quote, effective), rate in rows.items()]
        return self._batch(raw, rates, url)


class CbcFx(_Adapter):
    name = "cbc"

    def fetch(self, day):
        start, end = self._bounds(day)
        raw = self._raw(CBC_URL)
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ProviderError("unexpected_shape") from None
        from kurafolio import fx as legacy_fx

        try:
            parsed = legacy_fx.parse_cbc_html(text)
        except (ValueError, InvalidOperation):
            raise ProviderError("unexpected_shape") from None
        rows = {}
        for observed_day, value in parsed:
            if observed_day > end:
                continue
            if observed_day < start:
                continue
            if type(value) is not str and type(value) is not int and type(value) is not Decimal:
                raise ProviderError("unexpected_shape")
            rate = self._positive(value)
            self._add(rows, "USD", "TWD", observed_day, rate)
        rates = [FxRate("USD", "TWD", rate, effective, self.name)
                 for (_base, _quote, effective), rate in rows.items()]
        return self._batch(raw, rates, CBC_URL)


def default_fx_sources(*, fetch=None, clock=None):
    """Return the three built-in source adapters in a stable order."""
    return (
        BankOfCanadaFx(fetch=fetch, clock=clock),
        EcbFx(fetch=fetch, clock=clock),
        CbcFx(fetch=fetch, clock=clock),
    )

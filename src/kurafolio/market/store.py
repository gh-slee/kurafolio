"""PostgreSQL market store: privileged writer functions and public readers."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json

from .contract import DelayClass, FxRate, Listing, Quote
from .splits import newest_jump_start
from kurafolio.projection.held import HeldListings, observed_before
from kurafolio.projection.model import CryptoQuote

BTC_KEY = "CRYPTO:BTC-USD"


class MarketError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _parse_ts(value):
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _check(value):
    if isinstance(value, dict) and value.get("ok") is False:
        raise MarketError(value.get("code", "operation_failed"))
    return value


def _statement(sql):
    from sqlalchemy import text
    return text(sql)


def _expanding(sql, name):
    from sqlalchemy import bindparam, text
    return text(sql).bindparams(bindparam(name, expanding=True))


def _rows(connection, sql, params):
    return connection.execute(_statement(sql), params).mappings().all()


class MarketStore:
    """Calls the operator-owned market functions as the market login role.

    Each method is one short transaction. No HTTP request runs inside one.
    """

    def __init__(self, engine, *, lease_seconds=60):
        self.engine = engine
        self.lease_seconds = lease_seconds

    @classmethod
    def from_config(cls, config, *, lease_seconds=60):
        from sqlalchemy import create_engine
        from psycopg.conninfo import conninfo_to_dict

        options = conninfo_to_dict(config.conninfo)
        options.update(connect_timeout=5,
                       options="-c statement_timeout=5000 -c lock_timeout=2000 -c idle_in_transaction_session_timeout=5000")
        engine = create_engine("postgresql+psycopg://", connect_args=options,
                               pool_size=config.pool_size, max_overflow=0, pool_timeout=5,
                               pool_pre_ping=True, hide_parameters=True, echo=False)
        return cls(engine, lease_seconds=lease_seconds)

    def close(self):
        self.engine.dispose()

    def acquire(self, holder, settings, *, seconds=None):
        duration = self.lease_seconds if seconds is None else seconds
        with self.engine.begin() as conn:
            value = conn.execute(_statement(
                "SELECT wl_market.acquire_lease_v1(CAST(:holder AS uuid), :seconds, CAST(:settings AS jsonb))"),
                {"holder": str(holder), "seconds": int(duration),
                 "settings": json.dumps(settings, sort_keys=True, separators=(",", ":"))}).scalar_one()
        value = _check(value)
        if value.get("leader") and isinstance(value.get("now"), str):
            value = {**value, "now": _parse_ts(value["now"])}
        return value

    def release(self, holder, token):
        with self.engine.begin() as conn:
            value = conn.execute(_statement(
                "SELECT wl_market.release_lease_v1(CAST(:holder AS uuid), CAST(:token AS bigint))"),
                {"holder": str(holder), "token": int(token)}).scalar_one()
        return _check(value)

    def begin(self, holder, token):
        with self.engine.begin() as conn:
            value = conn.execute(_statement(
                "SELECT wl_market.begin_round_v1(CAST(:holder AS uuid), CAST(:token AS bigint))"),
                {"holder": str(holder), "token": int(token)}).scalar_one()
        value = _check(value)
        if isinstance(value.get("now"), str):
            value = {**value, "now": _parse_ts(value["now"])}
        return value

    def finish(self, holder, token, round_value, results):
        with self.engine.begin() as conn:
            value = conn.execute(_statement(
                "SELECT wl_market.finish_round_v1(CAST(:holder AS uuid), CAST(:token AS bigint),"
                " CAST(:round AS bigint), CAST(:results AS jsonb))"),
                {"holder": str(holder), "token": int(token), "round": int(round_value),
                 "results": json.dumps(results, separators=(",", ":"))}).scalar_one()
        return _check(value)

    def manual_pending(self):
        with self.engine.begin() as conn:
            return bool(conn.execute(_statement(
                "SELECT manual_round IS NOT NULL FROM wl_market.runner WHERE id=1")).scalar_one())

    def needed(self):
        with self.engine.begin() as conn:
            conn.execute(_statement("SET LOCAL statement_timeout = '30s'"))
            value = conn.execute(_statement("SELECT wl_market.needed_listings_v1()")).scalar_one()
        value = _check(value)
        if not isinstance(value, list) or any(
                not isinstance(item, dict) or set(item) != {"kind", "mic", "symbol"} for item in value):
            raise MarketError("invalid_results")
        return value

    def last_activity(self):
        from sqlalchemy.exc import SQLAlchemyError
        try:
            with self.engine.begin() as conn:
                return conn.execute(_statement("SELECT wl_market.last_activity_v1()")).scalar_one()
        except SQLAlchemyError as error:
            if "restore_required" in str(error):
                raise MarketError("restore_required") from None
            raise MarketError("schema_unsupported") from None

    def checks(self):
        with self.engine.begin() as conn:
            rows = _rows(conn,
                "SELECT listing_key, kind, mic, symbol, status, reason, last_checked_at, stale_since, round"
                " FROM wl_market.checks ORDER BY listing_key", {})
        return {row["listing_key"]: dict(row) for row in rows}

    def record_fx(self, holder, token, results):
        with self.engine.begin() as conn:
            value = conn.execute(_statement(
                "SELECT wl_market.record_fx_v1(CAST(:holder AS uuid), CAST(:token AS bigint),"
                " CAST(:results AS jsonb))"),
                {"holder": str(holder), "token": int(token),
                 "results": json.dumps(results, sort_keys=True, separators=(",", ":"))}).scalar_one()
        return _check(value)

    def fx_checks(self):
        with self.engine.begin() as conn:
            rows = _rows(conn,
                "SELECT source, status, reason, last_checked_at, last_success_at"
                " FROM wl_market.fx_checks ORDER BY source", {})
        return {row["source"]: dict(row) for row in rows}

    def fx_newest_dates(self):
        with self.engine.begin() as conn:
            rows = _rows(conn,
                "SELECT source, pg_catalog.max(effective_date) AS newest_date"
                " FROM wl_market.fx_rates GROUP BY source ORDER BY source", {})
        return {row["source"]: row["newest_date"] for row in rows}

    def recent_quotes(self, keys):
        keys = sorted(set(keys))
        if not keys:
            return {}
        statement = _expanding(
            "SELECT q.listing_key, q.kind, q.mic, q.symbol, q.price_token, q.currency, q.as_of,"
            " q.fetched_at, q.source, q.delay_class, q.evidence_sha256 FROM wl_market.quotes q"
            " WHERE q.listing_key IN :keys AND q.as_of >= ("
            "   SELECT pg_catalog.max(m.as_of) - interval '10 days' FROM wl_market.quotes m"
            "   WHERE m.listing_key = q.listing_key)"
            " ORDER BY q.listing_key, q.as_of", "keys")
        with self.engine.begin() as conn:
            rows = conn.execute(statement, {"keys": keys}).mappings().all()
        result = {}
        for row in rows:
            if row["kind"] != "security" or row["mic"] is None:
                continue
            listing = Listing(row["mic"], row["symbol"])
            quote = Quote(listing, Decimal(row["price_token"]), row["currency"], row["as_of"],
                          row["source"], DelayClass(row["delay_class"]), row["fetched_at"],
                          row["evidence_sha256"])
            result.setdefault(row["listing_key"], []).append(quote)
        return result


@dataclass(frozen=True, slots=True)
class StoredPrices:
    securities: object
    btc: CryptoQuote | None
    splits: object
    btc_current: bool = False


@dataclass(frozen=True, slots=True)
class StoredFx:
    rates: tuple[FxRate, ...]
    checks: dict


class MarketReader:
    """Reads public market rows through the runtime role."""

    def _quote_rows(self, connection, keys):
        if not keys:
            return []
        statement = _expanding(
            "SELECT DISTINCT ON (listing_key) listing_key, kind, mic, symbol, price_token, currency,"
            " as_of, fetched_at, source, delay_class, evidence_sha256 FROM wl_market.quotes"
            " WHERE listing_key IN :keys ORDER BY listing_key, as_of DESC", "keys")
        return connection.execute(statement, {"keys": sorted(set(keys))}).mappings().all()

    def _check_rows(self, connection, keys):
        if not keys:
            return {}
        statement = _expanding(
            "SELECT listing_key, kind, mic, symbol, status, reason, last_checked_at, stale_since"
            " FROM wl_market.checks WHERE listing_key IN :keys", "keys")
        rows = connection.execute(statement, {"keys": sorted(set(keys))}).mappings().all()
        return {row["listing_key"]: dict(row) for row in rows}

    def _splits(self, connection, keys):
        if not keys:
            return {}
        statement = _expanding(
            "SELECT listing_key, before_as_of, after_as_of FROM wl_market.split_flags"
            " WHERE listing_key IN :keys", "keys")
        rows = connection.execute(statement, {"keys": sorted(set(keys))}).mappings().all()
        grouped = {}
        for row in rows:
            grouped.setdefault(row["listing_key"], []).append(
                (row["before_as_of"], row["after_as_of"]))
        return {key: newest_jump_start(pairs) for key, pairs in grouped.items()}

    def fx(self, connection, day: date) -> StoredFx:
        if not isinstance(day, date) or isinstance(day, datetime):
            raise ValueError("FX read day must be a date")
        rows = connection.execute(_statement("""
            SELECT DISTINCT ON (source, base, quote)
                   source, base, quote, rate_token, effective_date
            FROM wl_market.fx_rates
            WHERE effective_date BETWEEN :start AND :day
            ORDER BY source, base, quote, effective_date DESC
        """), {"start": day - timedelta(days=10), "day": day}).mappings().all()
        rates = tuple(FxRate(row["base"], row["quote"], Decimal(row["rate_token"]),
                             row["effective_date"], row["source"]) for row in rows)
        checks = {
            row["source"]: dict(row) for row in connection.execute(_statement(
                "SELECT source, status, reason, last_checked_at, last_success_at"
                " FROM wl_market.fx_checks ORDER BY source")).mappings().all()
        }
        return StoredFx(rates, checks)

    def read(self, connection, held: HeldListings) -> StoredPrices:
        keys = [listing.key() for listing in held.securities]
        if held.btc:
            keys.append(BTC_KEY)
        quotes = self._quote_rows(connection, keys)
        securities = {}
        btc = None
        for row in quotes:
            if row["kind"] == "security" and row["mic"] is not None:
                listing = Listing(row["mic"], row["symbol"])
                if listing in held.securities:
                    securities[listing] = Quote(
                        listing, Decimal(row["price_token"]), row["currency"], row["as_of"],
                        row["source"], DelayClass(row["delay_class"]), row["fetched_at"],
                        row["evidence_sha256"])
            elif row["kind"] == "crypto" and row["listing_key"] == BTC_KEY and held.btc:
                btc = CryptoQuote(row["symbol"], Decimal(row["price_token"]), row["currency"],
                                  row["as_of"], row["source"])
        split_rows = self._splits(connection, [listing.key() for listing in held.securities])
        splits = {listing: split_rows[listing.key()] for listing in held.securities
                  if listing.key() in split_rows}
        runner = connection.execute(_statement(
            "SELECT settings, pg_catalog.now() AS now FROM wl_market.runner WHERE id=1"
        )).mappings().one()
        btc_interval = 300
        settings = runner["settings"]
        if isinstance(settings, dict):
            value = settings.get("btc_interval_seconds")
            if type(value) is int and 60 <= value <= 86400:
                btc_interval = value
        btc_current = (btc is not None
                       and runner["now"] - btc.as_of <= timedelta(seconds=2 * btc_interval))
        return StoredPrices(securities=securities, btc=btc, splits=splits, btc_current=btc_current)

    def status(self, connection, held: HeldListings, state) -> dict:
        keys = [listing.key() for listing in held.securities]
        if held.btc:
            keys.append(BTC_KEY)
        quotes = {row["listing_key"]: row for row in self._quote_rows(connection, keys)}
        checks = self._check_rows(connection, keys)
        split_rows = self._splits(connection, [listing.key() for listing in held.securities])
        observed = {}
        for head in state.holdings:
            if head.account.role == "funding":
                continue
            for fact in head.positions:
                if fact.instrument.kind == "CRYPTO" and fact.account.role == "crypto":
                    continue
                if fact.unsupported_reasons or fact.instrument.kind != "SECURITY":
                    continue
                mic, ticker = fact.instrument.mic, fact.instrument.ticker
                if not (isinstance(mic, str) and mic.isascii()
                        and isinstance(ticker, str) and ticker.isascii()):
                    continue
                try:
                    listing = Listing.of(mic, ticker)
                except ValueError:
                    continue
                observed.setdefault(listing.key(), []).append(fact.observed_at)
        listings = []
        for listing in sorted(held.securities):
            key = listing.key()
            listings.append(self._listing(key, "security", listing.mic, listing.symbol,
                                          quotes.get(key), checks.get(key),
                                          split_rows.get(key), observed.get(key, ())))
        if held.btc:
            listings.append(self._listing(BTC_KEY, "crypto", None, "BTC",
                                          quotes.get(BTC_KEY), checks.get(BTC_KEY), None, ()))
        for mic, symbol in held.unlisted:
            listings.append({
                "key": None, "kind": "security", "mic": mic, "symbol": symbol,
                "status": "unavailable", "price": None, "as_of": None, "checked_at": None,
                "reason": "listing_unsupported", "needs_newer_import": False,
            })
        listings.sort(key=lambda item: (item["key"] is None, item["key"] or "",
                                        item["mic"] or "", item["symbol"] or ""))
        runner = connection.execute(_statement(
            "SELECT holder, lease_expires_at, settings, running_round, manual_round, completed_round,"
            " pg_catalog.clock_timestamp() AS now FROM wl_market.runner WHERE id=1"
        )).mappings().one()
        running = runner["running_round"] is not None or runner["manual_round"] is not None
        available = (runner["holder"] is not None and runner["lease_expires_at"] is not None
                     and runner["lease_expires_at"] > runner["now"] and runner["settings"] is not None)
        as_of_values = [row["as_of"] for row in quotes.values()]
        checked_values = [row["last_checked_at"] for row in checks.values()]
        return {
            "as_of": max(as_of_values) if as_of_values else None,
            "last_checked_at": max(checked_values) if checked_values else None,
            "running": running,
            "refresh_available": available,
            "completed_round": int(runner["completed_round"]),
            "listings": listings,
        }

    @staticmethod
    def _listing(key, kind, mic, symbol, quote, check, split_at, observed):
        needs_newer_import = False
        if split_at is not None:
            needs_newer_import = any(observed_before(time, split_at) for time in observed)
        if check is None:
            status, reason = "not_checked", "not_checked"
        elif check["status"] == "fresh":
            status, reason = "fresh", None
        elif check["status"] == "stale":
            status, reason = "stale", check["reason"]
        else:
            status, reason = "unavailable", check["reason"]
        if needs_newer_import and status == "fresh":
            reason = "corporate_action_unresolved"
        price = None if quote is None else {"amount": quote["price_token"], "currency": quote["currency"]}
        return {
            "key": key, "kind": kind, "mic": mic, "symbol": symbol,
            "status": status, "price": price,
            "as_of": None if quote is None else quote["as_of"],
            "checked_at": None if check is None else check["last_checked_at"],
            "reason": reason, "needs_newer_import": needs_newer_import,
        }

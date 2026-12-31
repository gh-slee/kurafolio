# Market data for stocks, ETFs and bonds

This guide is for the operator of a Kurafolio V2 instance. It covers the quote
adapter contract added by MKT-009A and the daily display-currency FX rates added
by MKT-009C: how an instance gets prices and exchange rates for what its users
hold, what happens when a source fails, and how to turn on the optional
unofficial market-data adapter.

Market data is off by default. With the shipped configuration the instance
sends no market-data request, and every quote reports `no_provider`. Pages then
value holdings from the market values inside the imported file.

The scheduled and on-demand refresh process (MKT-009B) is the component that
reads the configuration below. The rest of this guide covers that process, its
stored PostgreSQL prices and FX rates, the market and currency routes and the
toolbar behavior.

## How quotes work

A listing is an exchange plus a symbol, for example `XTSE:VEQT` for VEQT on the
Toronto Stock Exchange or `ARCX:VTI` for VTI on NYSE Arca. The exchange is the
ISO 10383 market identifier (MIC). The Wealthsimple holdings file already
carries it in its `MIC` column. A bare ticker is never enough, because the same
ticker can trade on several exchanges.

Each quote carries:

| Field | Meaning |
|---|---|
| `price` | Exact decimal value, never a floating-point number and never zero |
| `currency` | Three-letter ISO code reported by the source |
| `as_of` | When the source says the price was observed, in UTC |
| `source` | The provider's display name |
| `delay_class` | `real_time`, `delayed` or `end_of_day` |
| `fetched_at` | When this instance received it |
| `evidence_sha256` | Hash of the bounded upstream bytes the price was read from, where the provider records one |

Daily history returns one closing price per trading day with the same currency,
source and delay fields.

Every answer has a status:

| Status | What callers get |
|---|---|
| `fresh` | The latest check succeeded; the quote is current for its delay class |
| `stale` | The latest check failed or returned nothing. The last valid quote is returned with its original `as_of` time and a reason |
| `unavailable` | No valid quote has been seen for this listing. There is no price, only a reason such as `unknown_listing` |
| `no_provider` | Market data is not enabled on this instance |

A failure never turns into a price of zero, and the instance never guesses a
price.

## One request per listing, whatever the number of users

The instance keeps one quote service. It caches each listing's latest check for
the cache window, so when several users hold the same listing, the instance
makes one upstream request for it per window. Concurrent requests wait for the
one already in flight for that listing, while requests for cached listings
answer at once. Requests are grouped into batches as large as the
provider accepts.

A per-instance rate limit caps upstream requests per minute. When the limit is
reached, the listings not yet checked keep their last valid quote marked stale,
or report `unavailable` with reason `rate_limited`. They are retried on the next
request.

## Configuration

The configuration is a small JSON file the operator passes to the market
refresh process. It holds no credentials. Unknown keys are rejected.

```json
{
  "provider": "none",
  "cache_seconds": 60,
  "max_requests_per_minute": 30,
  "accept_unofficial_terms": false
}
```

| Key | Default | Range | Meaning |
|---|---|---|---|
| `provider` | `none` | a registered provider name | `none` sends no request |
| `cache_seconds` | `60` | 0 to 86400 | How long one check answers every user |
| `max_requests_per_minute` | `30` | 1 to 600 | Upstream requests allowed per minute for the whole instance |
| `accept_unofficial_terms` | `false` | `true` or `false` | Must be `true` before an unofficial provider starts |

A provider that needs an API key reads it from its own private file, never from
this file or from the repository. The official keyed provider is chosen in
MKT-009E.

## Scheduled and on-demand refresh (V2)

The refresh process runs as its own service, separate from the API and the import
worker, with its own PostgreSQL login role:

```bash
python -m kurafolio.web_v2 refresh-market \
  --market-file <private market conninfo> \
  --market-config <MarketSettings JSON> \
  [--refresh-config <RefreshSettings JSON>] [--once]
```

`--market-file` uses the same private regular-file rules as `serve`; any set `PG*`
environment variable refuses startup. `--once` runs one round, prints its counts as
JSON and exits 0, or 3 when another process holds the lease. Without `--once` the
process polls until SIGTERM or SIGINT, releases its lease and exits 0.

The refresh process logs in as a fourth login role, the market role. Provision it
like the other application roles (LOGIN, no superuser, no BYPASSRLS, no
CREATEDB/CREATEROLE, no role membership, distinct from the owner and the runtime,
gateway and worker roles). It can read the public `wl_market` tables and call the
refresh functions, and has no access to any other schema. Before `migrate-market`,
take a `0008` `backup-ingestion`. Run `migrate-market` after
`migrate-bounded-validators` with `--market-role`, then take a `0009`
`backup-ingestion` with the same `--market-role`, run `migrate-import-scale`
with the four roles, then `migrate-competing-streams` with the four roles, and
finally `migrate-market-fx` with the four roles. Take a `0011` backup before
`migrate-market-fx`. Later run `restore-ingestion`, `serve` and
`activate-ingestion` with `--market-role`; backups from `0009` through `0012`
require it.

The V2 deployment runs this process automatically as the `refresh-market`
service and provisions its `kf_market` login and private connection file. To
change the two configuration files in that deployment, pass `start
--market-config FILE` and `start --refresh-config FILE`; the script validates
both files with the merged settings code and stores them in the project. See
[the deployment guide](web-v2-deploy.md#market-configuration-and-the-refresh-service).

The configuration file is a small JSON object of at most 4096 bytes. Unknown keys,
wrong types and out-of-range values are refused. The defaults approved by the
owner on 2026-11-11 are the initial values: the Bitcoin interval, the securities
interval while an exchange is open, the minimum time between manual refreshes per
instance and one check a day on an idle instance. MKT-009C adds the daily FX
switch, which is on by default.

| Key | Default | Bounds | Meaning |
|---|---|---|---|
| `fx` | `true` | `true` or `false` | Fetch daily display-currency FX rates when due |
| `btc` | `true` | `true` or `false` | Fetch the Bitcoin price on its interval |
| `btc_interval_seconds` | `300` | 60 to 86400 | Bitcoin interval (owner default: 5 minutes) |
| `securities_interval_seconds` | `900` | provider floor to 86400 | Securities interval while the exchange is open, and the one fetch after the close (owner default: 15 minutes) |
| `manual_min_seconds` | `60` | 30 to 3600 | Minimum time between manual refresh rounds per instance (owner default: 60 seconds) |
| `idle_after_seconds` | `86400` | 3600 to 604800 | No authenticated user signed in for this long means the instance is idle (owner default: 24 hours) |
| `idle_interval_seconds` | `86400` | 3600 to 604800 | Interval for every listing while idle (owner default: once a day) |
| `max_listings` | `500` | 1 to 5000 | Most listings fetched in one round; others record `listing_limit` |
| `lease_seconds` | `60` | 30 to 300 | Runner lease duration; one provider request can take up to 15 seconds |
| `poll_seconds` | `2` | 1 to 30 | Poll interval for the timer loop |

Each provider delay class has a licensed-delay floor for the timer: `real_time`
60 seconds, `delayed` 900 seconds and `end_of_day` 86400 seconds. An explicit
`securities_interval_seconds` below the provider's floor refuses startup; an
omitted default below the floor is raised to it. Manual refresh is limited only
by `manual_min_seconds`. With `provider: none`, securities are never fetched and
their checks record `no_provider`.

Exchange sessions keep the trading hours of the exchanges the built-in sources
produce: `XTSE` and `XTSX` use `America/Toronto`; `XNYS`, `XNAS`, `ARCX`, `BATS`
and `XASE` use `America/New_York`. Each trades Monday to Friday from 09:30 to 16:00
local time. Holidays are not modelled: on a holiday the listing is fetched on the
interval and the provider returns the last close. A known exchange is fetched on
the securities interval while open, and once after the close; an unknown MIC is
fetched on the interval at any time. Idle means no authenticated, unrevoked session
in `wl_identity.sessions` exists or the newest activity is older than
`idle_after_seconds`; every listing is then due once per `idle_interval_seconds`.

A unit of listing identity is the exchange plus symbol (for example `XTSE:VEQT`)
or the crypto pair (`CRYPTO:BTC-USD`). The needed set is derived from what users
currently hold, across all portfolios, through an operator-owned function that
returns only listing identities. One call is linear in accepted plans, holdings
heads, positions and mappings, and runs at most once a minute plus once per
accepted manual round. One upstream request is made per listing per round,
whatever the number of users holding it. A failure or empty answer keeps
the last valid price, marks the check `stale` with a reason and its time, and
never stores zero. Split detection compares each new security quote with the
previous stored close from an earlier local trading date: a price ratio within 3%
of an integer factor 2 to 10, or its reciprocal, is a split flag. Split detection
needs a stored quote from an earlier local trading date; without one, no flag is
recorded and a post-split price can value an old quantity with no gap shown. The
holding is marked `needs_newer_import` and excluded from `complete_total` as
`corporate_action_unresolved` when its source time is before the first quote that
detected the newest jump, until a newer import arrives; the source's price is
never adjusted. A source that gives only a date must be dated after the UTC date
of the first quote that detected the jump; a date-only import from that same day
stays withheld. Every flag row stays as evidence, and a later quote that belongs
to the same jump does not move that instant. If the first post-split quotes fall
outside the 3% tolerance and a later quote is flagged, the jump starts at the
first quote that was flagged, so a correct import made before that quote stays
withheld until a newer import. If no quote on the first post-split trading day is
within tolerance, no flag is recorded, and the old quantity is valued at the new
price with no gap shown. An import made after the first detected jump is taken to
hold post-split quantities. If the broker's file still holds the old quantity
then, the page shows a value that is too low (old quantity times new price) until
a corrected import.

The routes are available only on the `ingestion` profile:

| Route | Result |
|---|---|
| `POST /api/v2/market/refresh` | 202 for `queued` or `joined`, 200 for `recent` or `unavailable`; answers at once with the manual round, its acceptance time and whether a round is running |
| `GET /api/v2/market/status` | For the signed-in user's holdings: newest `as_of`, newest check time, `running`, `refresh_available`, `completed_round` and each listing with its status, last valid price, reason and `needs_newer_import` |
| `GET /api/v2/currencies` | All twelve display currencies in fixed order with localized names, minor-unit digits, availability, latest rate date and an unavailable reason |

A user cannot trigger more than one manual round per `manual_min_seconds`; an
earlier request answers with the last check time. In a `POST /api/v2/market/refresh`
answer, `checked_at` is the time the answering manual round was accepted (for
`recent`, the last manual round), while each listing's check times are in
`/market/status`. Several requests while a round is running join it. Out of scope
for this store: historical prices and the daily curve (MKT-009D), an official
keyed provider (MKT-101) and ETF holdings (ETF-010A).

## Display currencies and daily FX rates

The twelve display currencies are CAD, USD, TWD, EUR, GBP, JPY, AUD, CHF, HKD,
SGD, CNY and KRW. Minor-unit digits are in code: JPY and KRW have none and the
others have two. Daily rates are stored in `wl_market.fx_rates` and keyed by
source, base, quote and effective date. The first stored rate for a date stays.
A failed check updates only `wl_market.fx_checks` and keeps earlier rates.

The built-in sources are the Bank of Canada Valet API for every `<code>/CAD`
pair, the European Central Bank daily reference rates through Frankfurter
version 2 with `providers=ECB` for `EUR/<code>`, and the Central Bank of the
Republic of China (Taiwan) page for `USD/TWD`. Analysis responses and exports
name these providers as `Bank of Canada`, `European Central Bank` and
`Central Bank of the Republic of China (Taiwan)`; the codes `boc`, `ecb` and
`cbc` remain internal in storage, checks, paths and logs. Conversion follows one stated
path per pair: the Bank of Canada rate when a pair includes CAD; the Taiwan
central bank `USD/TWD` rate joined at USD with ECB rates for pairs with TWD and
without CAD; and ECB rates through EUR otherwise. Inverse conversion is exact
division, never a rounded inverse rate. A rate dated after the valuation day or
more than 10 days older is not used. A weekend or holiday uses the latest
earlier published rate and reports that rate's date.

When a source publishes, the refresh process checks it once per day: Bank of
Canada at 17:00 `America/Toronto`, ECB at 17:00 `Europe/Berlin`, and the Taiwan
central bank at 18:00 `Asia/Taipei`. A failed check is retried hourly. A source
that answers with no rows is stored as a failed check with reason `no_data`,
but the schedule treats it as an answered check without the slot's date: it is
retried hourly for up to four hours after the slot, and the currencies route
reports `rate_expired` rather than `provider_error`. The same retry window
applies to a successful check without the new date. When the runner can store
neither a source's result nor its failed check and the lease is still held, it
remembers the source in memory and does not fetch it again for one hour. A
later stored result clears the entry; clearing the other caches does not.
Nothing else is stored, so a restart forgets it. FX also runs on an idle
instance and is never part of a manual
price refresh. Set `"fx": false` in the refresh configuration to stop the daily
fetch. When no stored rate is usable, the analysis and currencies endpoints fetch
the missing source at request time with a four-second timeout and no write to
the store; `--no-reference-fetch` stops both the refresh service and this
request-time fetch. A missing rate leaves only that currency's converted
`complete_total` null with `fx_unavailable`; native amounts and other currencies
stay available.

`GET /api/v2/currencies` lists every approved currency even when its rate is
unavailable, with the reason `provider_error`, `not_checked` or `rate_expired`.

## The optional unofficial adapter

No verified free official source covers Toronto-listed securities yet, so the
first V2 release includes an optional adapter for the unofficial Yahoo Finance
chart endpoint (`query1.finance.yahoo.com/v8/finance/chart/`). The owner
approved it on 2026-11-12 after the spike recorded in
[MKT-009A](../tickets/MKT-009A.md). Its registered name is
`unofficial-yahoo-chart`.

What it does:

- It supports the Toronto Stock Exchange (`XTSE`), the TSX Venture Exchange
  (`XTSX`) and the US exchanges `XNYS`, `XNAS`, `ARCX`, `BATS` and `XASE`. A
  listing on any other exchange is reported `unavailable` with reason
  `unsupported_exchange`, and no request is sent for it.
- It sends one request per listing, because the endpoint's multi-symbol quote
  call needs a browser session. It identifies itself as `Kurafolio/0.1` and
  does not imitate a browser.
- Quotes are reported as `delayed`. In the spike the latest price was one to
  five minutes old, but the endpoint does not state its delay, so it can be
  older.
- Daily history uses the endpoint's closing prices, which include split
  adjustments but not dividend adjustments. Days the endpoint leaves empty are
  skipped, never filled. Today's bar is left out until the exchange's day has
  ended, because during trading the endpoint fills it with the live price.
- Prices are read as exact decimals and rounded to the precision the endpoint
  reports for the listing, which removes floating-point noise in its history.
- Bond coverage was not tested. A bond with no listing on a supported exchange
  stays `unavailable`.

Before you enable it, know its limits:

- The endpoint is not a documented public API. It can change its format, start
  refusing requests or disappear without notice. When that happens, quotes go
  stale and then unavailable; values fall back to the imported market values.
- Its terms of use may not allow your use. Reading them and deciding whether
  your use is allowed is your responsibility as the operator, not the
  project's. Setting `accept_unofficial_terms` to `true` records that you made
  that decision.
- Delay and coverage are whatever the endpoint serves on the day. Every quote
  shows its `as_of` time so users can see how old it is.
- Keep `max_requests_per_minute` low. Sending many requests can get the
  instance's address blocked.

To enable it, set `provider` and `accept_unofficial_terms` and restart the
market refresh process:

```json
{
  "provider": "unofficial-yahoo-chart",
  "accept_unofficial_terms": true,
  "cache_seconds": 300,
  "max_requests_per_minute": 20
}
```

Without `accept_unofficial_terms: true` the service refuses to start.
To disable it, set `provider` back to `none`.

## What leaves the instance

A market-data request contains only the provider's symbol for a listing (for
the unofficial adapter, for example `VEQT.TO`) and a date range. An FX request
contains only the currency codes and a short date range, to
`www.bankofcanada.ca`, `api.frankfurter.dev` or `www.cbc.gov.tw`. No request
contains a user, account, quantity or value. Like any HTTP request, each also
shows the provider the instance's IP address and the client name
`Kurafolio/0.1`. Adapters do not follow redirects, so a request never moves to
another host.

Failures are logged at warning level under the `kurafolio.market` logger with
the provider's registered name, the listing and a short fixed reason code such as
`http_error`, `upstream_rate_limited`, `network_error`, `unexpected_shape`,
`no_data` or `rate_limited`. An FX failure is logged with its fixed source and
reason code and never stops the price round. URLs, API keys, response bodies and
exception messages are never logged.

## Tests

Tests use the deterministic fake provider in `src/kurafolio/market/fake.py`
and recorded synthetic responses for the unofficial adapter. They never call
the network. Every test in the market test modules blocks socket connections
and DNS lookups and records each attempt. A test that tries to connect fails,
even when the code under test catches the error. The guard covers the guarded
modules `test_market_quotes`, `test_market_yahoo`, `test_market_refresh`,
`test_fx_paths` and `test_fx_sources` only, not the whole test suite. The new
PostgreSQL and HTTP contract tests likewise use synthetic rates.

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_market_*.py' -v
```

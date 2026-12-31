# V2 analysis API

The V2 ingestion profile exposes three authenticated, read-only analysis routes.
Each uses the portfolio in the session and requires exactly one query parameter:
`currency=` with any of the twelve display currencies (CAD, USD, TWD, EUR, GBP,
JPY, AUD, CHF, HKD, SGD, CNY or KRW). Any other code is a typed validation
error, never a default currency. The API has no analysis page or daily value
series yet.

| GET route | Rows | Value figure |
| --- | --- | --- |
| `/api/v2/analysis/securities` | Securities, cash and unsupported holdings | Securities only |
| `/api/v2/analysis/crypto` | Crypto | Crypto only |
| `/api/v2/analysis/total` | All classes | All classes |

Each response has `contract_version` 1, a `scope`, a `calculation_id`, a
`fact_generation` pair (`accepted`, `mapping`), a UTC `valuation_time` and a
`report_currency`. The calculation ID identifies one set of accepted facts,
mapping generation, reference inputs and reporting currency. The cache also
includes the user, tenant, portfolio, scope, instance incarnation and restore
epoch. The cache is held in memory and disappears on restart.

The `value`, `cost` and `unrealized_gain` figures provide these fields:

- `status` is `available` when all amounts are known, `partial` when only a
  subtotal is known, or `unavailable` when there is no known amount.
- `known_subtotal` sums known amounts. `complete_total` is null when the
  calculation cannot establish a total. Both are null when there are none.
- `counted_count` counts rows with an amount and `position_count` counts rows
  the figure covers. `reasons` explains missing or incomplete figures.
- The cost and gain figures omit cash, which has no applicable cost or gain.

Amounts are decimal strings. An amount with a currency is an object containing
`amount` and `currency`. The API preserves the calculated precision. The
`lines` array shows each included asset class, its value figure and its
`native_known` subtotals by currency. Native subtotals are never added across
currencies. Unsupported positions have an unavailable value.

Each row lists its asset class, account (ID, label, category and role) and
instrument (ID, kind, currency, ticker, MIC, symbol and network). Current
mappings supply the account label and instrument metadata when available.
The API checks that the instrument's identifying fields match its pinned
versions. Historical facts keep the versions they pinned. The row includes
its quantity, whether it is BTC-equivalent, the native and converted value,
the valuation basis and date, native and converted cost and unrealized
gain, cost status, any CAD book cost,
assumption codes and gap codes. Source dates retain the stored time token.
A security uses the latest stored quote for its listing when one exists, with basis
`quote` and the quote's `as_of` time. When no stored quote exists it falls back to
the imported market value, marked `source_reported` with its import date and the
`source_reported_value` code. When neither exists, the row has no value and the
gap is `value_unavailable`; `complete_total` is null while `known_subtotal` keeps
the known rows. A row has no value and the gap `corporate_action_unresolved` when
the holding's source time is before the detected jump, until a newer import
arrives. The split flag does not adjust the source's price.

`observations` gives each account's source time, coverage status and position
count. `assumptions` lists calculation conventions and `gaps` lists missing
information with account and instrument IDs where applicable.

On the crypto route, `crypto` gives the tracking basis and state, the
BTC-equivalent quantity, counted purchases and sales, exclusions, eligible
activities, a spending figure and a weighted purchase rate. It also gives
`btc_equivalent_purchased_quantity`, the BTC-equivalent quantity of the counted
purchases alone without subtracting sales. It is null when there is no
BTC-equivalent purchase; it is never zero for "no purchases". Each activity
lists its economic group, kind, account, instrument, quantity, cost, source
time and crypto fee flag. The rate uses eligible BTC-equivalent buys with
known costs in a single currency and no duplicate economic group. The rate
stays in that cost currency. With no eligible acquisitions, the quantity and
amounts are null and the figure explains their absence. A sale that cannot
be counted because of its shape appears in `gaps` as
`sale_shape_unsupported`, including when the crypto figure is empty. If
purchases and reported sales leave a known zero, the quantity and converted
value show zero. Broker cash is a separate line on Total.

## References and errors

`references` contains the latest available BTC/USD quote with its date and
source and `fx`, a list of only the rates the response used, each with `base`,
`quote`, published `rate`, `effective_date` and `source`. The rate `source` is
the provider display name `Bank of Canada`, `European Central Bank` or
`Central Bank of the Republic of China (Taiwan)`, not the internal `boc`, `ecb`
or `cbc` code; names are not translated. The old `fx_pivot`
field is removed. Conversion follows one path per pair: Bank of Canada when a
pair includes CAD; the Taiwan central bank USD/TWD rate joined at USD with ECB
rates for pairs with TWD and without CAD; and ECB rates through EUR otherwise.
An inverse pair is exact division, never a rounded inverse rate. A rate dated
after the valuation day or more than ten days older is unusable; a weekend or
holiday uses the newest earlier published rate and reports that rate's date.

A stored daily rate takes precedence over a live one. Only rates missing from
the store are fetched at request time, one call per missing source, and fetched
rates are not written. The required set contains only amounts that `calculate`
or `build_document` converts: held positions and their costs, the costs of
counted purchases in `counted_activities(state)`, the quote currency only when
a held or counted crypto position has a quote, and every value-to-cost leg that
a counted crypto gain needs, whatever the report currency. Excluded activities
need no rate, and the native gain does not depend on the report currency. When
recorded sales exceed purchases, the Bitcoin quote's rate can still be
requested even though no value is converted.
`--no-reference-fetch` stops request-time fetches; stored rates remain usable.
A stored Bitcoin price within twice the runner's `btc_interval_seconds` (ten
minutes when no settings are published) takes precedence; an older stored price
falls back to the request-time Coinbase quote when one is available, and is
otherwise kept with its own `as_of` time. The reference provider uses Coinbase
Exchange, Bank of Canada, Frankfurter with `providers=ECB` and the Taiwan
central bank. It refreshes the shared snapshot after 60 seconds and accepts a
Bitcoin candle up to five minutes old. A successful FX source is cached for one
hour and a failed source for 60 seconds; both windows count from the end of the
attempt, when the clock is read again.

One reader fetches a source and other readers wait for it only until 4 seconds
after that fetch started, measured with a monotonic clock. Sources are read one
after another, so a request waits at most 4 seconds for each source another
reader is fetching, or 12 seconds for all three. A reader that gives up treats
that source as failed for its own request: its rates are missing, analysis
reports `fx_unavailable`, and currencies reports `provider_error`. It does not
write the cache, end the running fetch or start a second fetch. When the fetch
ends, its result is cached as usual and later requests use it. Outcomes belong
to the same call as the rates. Known limitation: a fetching reader itself has no
total time limit. For each FX source, the 4 seconds apply to each socket
operation, so an FX source that sends bytes very slowly can hold one request;
at most three FX requests, one per FX source, can be held this way. The Bitcoin
quote fetch has the same per-operation limit and can hold another request.
Until the first snapshot exists, other requests wait for that first fetch
without a total time limit, as before. These requests are among the eight the
API serves at once.

Missing inputs can produce `quote_unavailable` or `fx_unavailable` without
discarding independently known values or native amounts. A missing rate makes
only that currency's converted `complete_total` null, with `known_subtotal`
kept.

The same stored rates serve `GET /api/v2/currencies`, which lists all twelve
approved currencies with localized names in en-CA, zh-TW and zh-CN, minor-unit
digits, latest rate date and an unavailable reason. The toolbar selector still
offers the original three currencies until ANL-116.

On `serve --schema-profile ingestion`, set `--no-reference-fetch` to stop
reference network requests. There is no separate per-user analysis rate limit.
The shared request concurrency limit, scoped database timeouts and shared
reference cache bound work.

| Status and code | Meaning |
| --- | --- |
| 401 `authentication_required` | The request lacks an authenticated session. |
| 404 `not_found` | This route is unavailable outside the ingestion profile. |
| 422 `invalid_input` | The query is missing a currency or contains an invalid value, repeated key or extra parameter. |
| 503 `instance_not_ready` | Storage or the instance is unavailable for a consistent scoped read. |
| 503 `analysis_unavailable` | The accepted facts or entity metadata fail a consistency check. |
| 500 `internal_error` | The request could not produce a valid analysis response. |

See the [generated OpenAPI contract](../tests/fixtures/web_v2/analysis-openapi.json)
for the full schemas and wire enums.

The ingestion profile also offers on-demand exports from a pinned `calculation_id`
in PDF, Excel, ODS and Markdown. See [web-v2-exports.md](web-v2-exports.md) for the
routes, pinning rule, job limits and format contents.

"""Shared table model for V2 analysis exports.

Every writer reads only this book, so spreadsheet, PDF and Markdown values
cannot drift. Spreadsheet cells keep the exact decimal strings from the API.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from typing import Literal
import unicodedata

from kurafolio.i18n import current_context, tr
from kurafolio.projection.model import ASSUMPTION_CODES, EXCLUDED_CODES, GAP_CODES
from kurafolio.projection.positions import ARITHMETIC

REASON_CODES = GAP_CODES | {
    'sales_counted', 'no_positions', 'no_eligible_acquisitions',
    'value_cost_currency_differs', 'cost_allocation_unresolved',
}


@dataclass(frozen=True, slots=True)
class Sum:
    """Same-sheet SUM over one column."""
    column: int
    first_row: int
    last_row: int


@dataclass(frozen=True, slots=True)
class BookCell:
    kind: Literal['text', 'number']
    value: str
    style: Literal['title', 'note', 'section', 'header', 'text', 'warning', 'money',
                   'quantity', 'btc_quantity', 'rate', 'percent', 'integer', 'subtotal']
    formula: Sum | None = None


@dataclass(frozen=True, slots=True)
class BookTable:
    key: str
    title: str
    headers: tuple[str, ...]
    rows: tuple[tuple[BookCell | None, ...], ...]
    first_row: int


@dataclass(frozen=True, slots=True)
class ChartData:
    key: str
    title: str
    labels: tuple[str, ...]
    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BookSheet:
    key: str
    title: str
    notes: tuple[str, ...]
    tables: tuple[BookTable, ...]

    def cells(self) -> dict[tuple[int, int], BookCell]:
        cells: dict[tuple[int, int], BookCell] = {
            (1, 1): BookCell('text', cell_text(self.title), 'title'),
        }
        for row, note in enumerate(self.notes, 2):
            cells[(row, 1)] = BookCell('text', cell_text(note), 'note')
        for table in self.tables:
            section = table.first_row - 1
            cells[(section, 1)] = BookCell('text', cell_text(table.title), 'section')
            for column, header in enumerate(table.headers, 1):
                cells[(table.first_row, column)] = BookCell('text', cell_text(header), 'header')
            for offset, row in enumerate(table.rows):
                for column, cell in enumerate(row, 1):
                    if cell is not None:
                        cells[(table.first_row + 1 + offset, column)] = cell
        return cells


@dataclass(frozen=True, slots=True)
class Book:
    title: str
    calculation_id: str
    valuation_time: str
    currency: str
    locale: str
    sheets: tuple[BookSheet, ...]
    charts: tuple[ChartData, ...]


def _invalid_xml(char: str) -> bool:
    code = ord(char)
    return (code <= 0x1F and code not in (0x09, 0x0A, 0x0D)
            or code in (0xFFFE, 0xFFFF) or 0xD800 <= code <= 0xDFFF)


def cell_text(value: str) -> str:
    """Replace non-XML characters and neutralize spreadsheet formula prefixes."""
    cleaned = ''.join('\ufffd' if _invalid_xml(char) else char for char in str(value))
    stripped = cleaned.lstrip(' ')
    if stripped and stripped[0] in '=+-@\t\r\n':
        return "'" + cleaned
    return cleaned


def format_valuation_time(value: str) -> str:
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


def _text(value, style='text') -> BookCell:
    return BookCell('text', cell_text(value), style)


def _number(value, style) -> BookCell:
    return BookCell('number', str(value), style)


def _warning() -> BookCell:
    return _text(tr('v2_export.unavailable'), 'warning')


def _not_applicable() -> BookCell:
    return _text(tr('v2_export.not_applicable'))


def _join(values) -> str:
    return '; '.join(value for value in values if value)


def _codes(prefix: str, codes) -> str:
    return _join(tr(f'v2_export.{prefix}.{code}') for code in sorted(codes))


def _amount_or_unknown(amount) -> BookCell:
    if amount is None:
        return _warning()
    return _number(amount, 'money')


def _weight(part, whole) -> BookCell:
    if part is None or whole is None:
        return _warning()
    numerator, denominator = Decimal(part), Decimal(whole)
    if denominator == 0:
        return _warning()
    with localcontext(ARITHMETIC):
        fraction = numerator / denominator
    return _number(format(fraction, 'f'), 'percent')


def _instrument_label(instrument: dict) -> str:
    return instrument.get('ticker') or instrument.get('symbol') or tr('v2_export.unavailable')


def _figure_cells(figure: dict, label_key: str) -> tuple:
    return (
        _text(tr(label_key)),
        _text(tr(f"v2_export.status.{figure['status']}")),
        _number(figure['known_subtotal'], 'money') if figure['known_subtotal'] is not None else _warning(),
        _number(figure['complete_total'], 'money') if figure['complete_total'] is not None else _warning(),
        _number(str(int(figure['counted_count'])), 'integer'),
        _number(str(int(figure['position_count'])), 'integer'),
        _text(_codes('reason', figure['reasons'])),
    )


def _figures_table() -> tuple[tuple[str, ...], list[tuple]]:
    headers = (
        tr('v2_export.column.figure'), tr('v2_export.column.status'),
        tr('v2_export.column.known_subtotal'), tr('v2_export.column.complete_total'),
        tr('v2_export.column.counted'), tr('v2_export.column.positions'),
        tr('v2_export.column.reasons'),
    )
    return headers, []


def _figures_rows(document: dict) -> list[tuple]:
    return [
        _figure_cells(document['value'], 'v2_export.figure.value'),
        _figure_cells(document['cost'], 'v2_export.figure.cost'),
        _figure_cells(document['unrealized_gain'], 'v2_export.figure.unrealized_gain'),
    ]


def _lines_table(total: dict) -> tuple[tuple[str, ...], list[tuple]]:
    headers = (
        tr('v2_export.column.asset_class'), tr('v2_export.column.status'),
        tr('v2_export.column.known_subtotal'), tr('v2_export.column.complete_total'),
        tr('v2_export.column.weight'), tr('v2_export.column.native_known'),
        tr('v2_export.column.reasons'),
    )
    denominator = total['value']['known_subtotal']
    rows = []
    for line in total['lines']:
        value = line['value']
        native = _join(f"{item['currency']} {item['amount']}" for item in line['native_known'])
        rows.append((
            _text(tr(f"v2_export.asset_class.{line['asset_class']}")),
            _text(tr(f"v2_export.status.{value['status']}")),
            _number(value['known_subtotal'], 'money') if value['known_subtotal'] is not None else _warning(),
            _number(value['complete_total'], 'money') if value['complete_total'] is not None else _warning(),
            _weight(value['known_subtotal'], denominator),
            _text(native),
            _text(_codes('reason', value['reasons'])),
        ))
    return headers, rows


def _metadata_table(total: dict) -> tuple[tuple[str, ...], list[tuple]]:
    headers = (tr('v2_export.column.item'), tr('v2_export.column.value'))
    rows = [
        (_text(tr('v2_export.meta.calculation_id')), _text(total['calculation_id'])),
        (_text(tr('v2_export.meta.valuation_time')), _text(format_valuation_time(total['valuation_time']))),
        (_text(tr('v2_export.meta.report_currency')), _text(total['report_currency'])),
        (_text(tr('v2_export.meta.language')), _text(current_context().locale)),
        (_text(tr('v2_export.meta.accepted_generation')),
         _number(str(int(total['fact_generation']['accepted'])), 'integer')),
        (_text(tr('v2_export.meta.mapping_generation')),
         _number(str(int(total['fact_generation']['mapping'])), 'integer')),
        (_text(tr('v2_export.meta.contract_version')),
         _number(str(int(total['contract_version'])), 'integer')),
    ]
    return headers, rows


def _holdings_table(document: dict):
    headers = tuple(tr(f'v2_export.column.{key}') for key in (
        'asset_class', 'account', 'instrument', 'quantity', 'native_value',
        'native_currency', 'report_value', 'native_cost', 'cost_currency',
        'report_cost', 'report_gain', 'weight', 'value_basis', 'value_as_of', 'notes'))
    denominator = document['value']['known_subtotal']

    def build(first_row: int):
        rows: list[tuple] = []
        classes = []
        for line in document['lines']:
            if line['asset_class'] != 'unsupported' and line['asset_class'] not in classes:
                classes.append(line['asset_class'])
        line_values = {line['asset_class']: line['value'] for line in document['lines']}
        grouped = OrderedDict((name, []) for name in classes)
        grouped['unsupported'] = []
        for row in document['rows']:
            grouped.setdefault(row['asset_class'], []).append(row)
        for name in classes:
            class_rows = grouped.get(name, [])
            start_index = len(rows)
            first_class_row = first_row + 1 + start_index
            for row in class_rows:
                value = row['value']
                cost = row['cost']
                not_applicable = row['cost_status'] == 'not_applicable'
                if not_applicable:
                    native_cost = _not_applicable()
                    cost_currency = _not_applicable()
                    report_cost = _not_applicable()
                    report_gain = _not_applicable()
                else:
                    native_cost = _number(cost['amount'], 'money') if cost is not None else _warning()
                    cost_currency = _text(cost['currency']) if cost is not None else _warning()
                    report_cost = (_number(row['cost_converted'], 'money')
                                   if row['cost_converted'] is not None else _warning())
                    report_gain = (_number(row['unrealized_gain_converted'], 'money')
                                   if row['unrealized_gain_converted'] is not None else _warning())
                notes = _join(
                    tr(f'v2_export.assumption.{code}') if code in ASSUMPTION_CODES
                    else tr(f'v2_export.reason.{code}')
                    for code in sorted(set(row['codes']) | set(row['gaps']))
                )
                rows.append((
                    _text(tr(f"v2_export.asset_class.{row['asset_class']}")),
                    _text(row['account']['label']),
                    _text(_instrument_label(row['instrument'])),
                    (_number(row['quantity'], 'btc_quantity' if row['btc_equivalent'] else 'quantity')
                     if row['quantity'] is not None else _warning()),
                    _number(value['amount'], 'money') if value is not None else _warning(),
                    _text(value['currency']) if value is not None else _warning(),
                    (_number(row['value_converted'], 'money')
                     if row['value_converted'] is not None else _warning()),
                    native_cost,
                    cost_currency,
                    report_cost,
                    report_gain,
                    _weight(row['value_converted'], denominator),
                    (_text(tr(f"v2_export.value_basis.{row['value_basis']}"))
                     if row['value_basis'] is not None else _warning()),
                    _text(row['value_as_of']) if row['value_as_of'] is not None else _warning(),
                    _text(notes),
                ))
            last_class_row = first_row + len(rows)
            figure = line_values[name]
            known = figure['known_subtotal']
            if known is not None and class_rows:
                value_cell = BookCell('number', str(known), 'subtotal',
                                      Sum(7, first_class_row, last_class_row))
            else:
                value_cell = _warning()
            subtotal_row = (
                _text(f"{tr('v2_export.known_subtotal')} {tr(f'v2_export.asset_class.{name}')}"),
                None, None, None, None, None, value_cell,
            )
            rows.append(subtotal_row)
        for row in grouped.get('unsupported', []):
            value = row['value']
            cost = row['cost']
            not_applicable = row['cost_status'] == 'not_applicable'
            if not_applicable:
                native_cost = _not_applicable()
                cost_currency = _not_applicable()
                report_cost = _not_applicable()
                report_gain = _not_applicable()
            else:
                native_cost = _number(cost['amount'], 'money') if cost is not None else _warning()
                cost_currency = _text(cost['currency']) if cost is not None else _warning()
                report_cost = (_number(row['cost_converted'], 'money')
                               if row['cost_converted'] is not None else _warning())
                report_gain = (_number(row['unrealized_gain_converted'], 'money')
                               if row['unrealized_gain_converted'] is not None else _warning())
            notes = _join(
                tr(f'v2_export.assumption.{code}') if code in ASSUMPTION_CODES
                else tr(f'v2_export.reason.{code}')
                for code in sorted(set(row['codes']) | set(row['gaps']))
            )
            rows.append((
                _text(tr(f"v2_export.asset_class.{row['asset_class']}")),
                _text(row['account']['label']),
                _text(_instrument_label(row['instrument'])),
                _number(row['quantity'], 'quantity') if row['quantity'] is not None else _warning(),
                _number(value['amount'], 'money') if value is not None else _warning(),
                _text(value['currency']) if value is not None else _warning(),
                _number(row['value_converted'], 'money') if row['value_converted'] is not None else _warning(),
                native_cost,
                cost_currency,
                report_cost,
                report_gain,
                _weight(row['value_converted'], denominator),
                (_text(tr(f"v2_export.value_basis.{row['value_basis']}"))
                 if row['value_basis'] is not None else _warning()),
                _text(row['value_as_of']) if row['value_as_of'] is not None else _warning(),
                _text(notes),
            ))
        return headers, rows

    return build


def _crypto_detail_table(document: dict) -> tuple[tuple[str, ...], list[tuple]]:
    headers = (tr('v2_export.column.field'), tr('v2_export.column.value'))
    detail = document['crypto']
    rate = detail['purchase_rate']
    rate_available = rate['status'] == 'available' and rate['rate'] is not None
    rows = [
        (_text(tr('v2_export.field.state')), _text(tr(f"v2_export.state.{detail['state']}"))),
        (_text(tr('v2_export.field.btc_equivalent_quantity')),
         _number(detail['btc_equivalent_quantity'], 'btc_quantity')
         if detail['btc_equivalent_quantity'] is not None else _warning()),
        (_text(tr('v2_export.field.btc_equivalent_purchased_quantity')),
         _number(detail['btc_equivalent_purchased_quantity'], 'btc_quantity')
         if detail['btc_equivalent_purchased_quantity'] is not None else _warning()),
        (_text(tr('v2_export.field.purchases_counted')),
         _number(str(int(detail['purchases_counted'])), 'integer')),
        (_text(tr('v2_export.field.sales_counted')),
         _text(tr('v2_export.yes') if detail['sales_counted'] else tr('v2_export.no'))),
        (_text(tr('v2_export.field.sales_counted_count')),
         _number(str(int(detail['sales_counted_count'])), 'integer')),
        (_text(tr('v2_export.field.spending')),
         _number(detail['spending']['known_subtotal'], 'money')
         if detail['spending']['known_subtotal'] is not None else _warning()),
        (_text(tr('v2_export.field.purchase_rate')),
         _number(rate['rate']['amount'], 'rate') if rate_available else _warning()),
        (_text(tr('v2_export.field.purchase_rate_currency')),
         _text(rate['rate']['currency']) if rate_available else _warning()),
        (_text(tr('v2_export.field.purchase_rate_reasons')),
         _text(_codes('reason', rate['reasons']))),
    ]
    return headers, rows


def _activities_table(document: dict, account_labels: dict, instrument_labels: dict):
    headers = tuple(tr(f'v2_export.column.{key}') for key in (
        'economic_group', 'kind', 'account', 'instrument', 'quantity', 'cost',
        'cost_currency', 'source_time', 'crypto_fee'))

    def build(first_row: int):
        rows = []
        for activity in document['crypto']['activities']:
            cost = activity['cost']
            account = account_labels.get(activity['account_id'], activity['account_id'])
            instrument = instrument_labels.get(activity['instrument_id'], activity['instrument_id'])
            rows.append((
                _text(activity['economic_group_id']),
                _text(tr(f"v2_export.kind.{activity['kind']}")),
                _text(account),
                _text(instrument),
                _number(activity['quantity'], 'btc_quantity'),
                _number(cost['amount'], 'money') if cost is not None else _warning(),
                _text(cost['currency']) if cost is not None else _warning(),
                _text(activity['occurred_at']),
                _text(tr('v2_export.yes') if activity['has_crypto_fee'] else tr('v2_export.no')),
            ))
        return headers, rows

    return build


def _excluded_table(document: dict) -> tuple[tuple[str, ...], list[tuple]]:
    headers = (tr('v2_export.column.code'), tr('v2_export.column.count'))
    excluded = document['crypto']['excluded']
    rows = [
        (_text(tr(f'v2_export.excluded.{code}')), _number(str(int(excluded.get(code, 0))), 'integer'))
        for code in sorted(EXCLUDED_CODES)
    ]
    return headers, rows


def _chart_tables(total: dict):
    class_rows, class_labels, class_values = [], [], []
    for line in total['lines']:
        known = line['value']['known_subtotal']
        if known is None:
            continue
        label = cell_text(tr(f"v2_export.asset_class.{line['asset_class']}"))
        class_rows.append((_text(label), _number(known, 'money')))
        class_labels.append(label)
        class_values.append(known)
    if not class_rows:
        class_rows.append((_text(tr('v2_export.no_chart_data'), 'warning'), None))

    sums: OrderedDict[str, Decimal | None] = OrderedDict()
    with localcontext(ARITHMETIC):
        for row in total['rows']:
            label = row['account']['label']
            if label not in sums:
                sums[label] = None
            known = row['value_converted']
            if known is not None:
                current = sums[label]
                sums[label] = Decimal(known) if current is None else current + Decimal(known)
    account_rows, account_labels, account_values = [], [], []
    for label, amount in sums.items():
        if amount is None:
            continue
        exact = format(amount, 'f')
        chart_label = cell_text(label)
        account_rows.append((_text(chart_label), _number(exact, 'money')))
        account_labels.append(chart_label)
        account_values.append(exact)
    if not account_rows:
        account_rows.append((_text(tr('v2_export.no_chart_data'), 'warning'), None))

    charts = []
    if class_labels:
        charts.append(ChartData('value_by_class', tr('v2_export.chart.value_by_class'),
                                tuple(class_labels), tuple(class_values)))
    if account_labels:
        charts.append(ChartData('value_by_account', tr('v2_export.chart.value_by_account'),
                                tuple(account_labels), tuple(account_values)))
    return class_rows, account_rows, tuple(charts)


def _references_table(total: dict) -> tuple[tuple[str, ...], list[tuple]]:
    headers = (tr('v2_export.column.reference'), tr('v2_export.column.value'),
               tr('v2_export.column.time'), tr('v2_export.column.source'))
    references = total['references']
    btc = references['btc']
    rows = []
    if btc['status'] == 'available' and btc['price'] is not None:
        rows.append((
            _text('BTC / USD'),
            _number(btc['price']['amount'], 'rate'),
            _text(btc['as_of']) if btc['as_of'] is not None else _warning(),
            _text(btc['source']) if btc['source'] is not None else _warning(),
        ))
    else:
        rows.append((_text('BTC / USD'), _warning(), _warning(), _warning()))
    for rate in references['fx']:
        rows.append((
            _text(f"{rate['currency']} / USD"),
            _number(rate['per_pivot'], 'rate'),
            _text(rate['effective_date']),
            _text(rate['source']),
        ))
    return headers, rows


def _assumptions_table(total: dict) -> tuple[tuple[str, ...], list[tuple]]:
    headers = (tr('v2_export.column.assumption'),)
    rows = [(_text(tr(f'v2_export.assumption.{code}')),)
            for code in sorted(total['assumptions'])]
    return headers, rows


def _gaps_table(total: dict, account_labels: dict, instrument_labels: dict) -> tuple[tuple[str, ...], list[tuple]]:
    headers = (tr('v2_export.column.code'), tr('v2_export.column.account'),
               tr('v2_export.column.instrument'))
    rows = []
    for gap in total['gaps']:
        code = gap['code']
        rows.append((
            _text(tr(f'v2_export.gap.{code}') if code in GAP_CODES else tr(f'v2_export.reason.{code}')),
            (_text(account_labels.get(gap['account_id'], gap['account_id']))
             if gap['account_id'] is not None else _warning()),
            (_text(instrument_labels.get(gap['instrument_id'], gap['instrument_id']))
             if gap['instrument_id'] is not None else _warning()),
        ))
    return headers, rows


def _observations_table(total: dict, account_labels: dict) -> tuple[tuple[str, ...], list[tuple]]:
    headers = (tr('v2_export.column.account'), tr('v2_export.column.source_time'),
               tr('v2_export.column.coverage'), tr('v2_export.column.position_count'))
    rows = []
    for observation in total['observations']:
        account_id = observation['account_id']
        rows.append((
            _text(account_labels.get(account_id, account_id)),
            _text(observation['observed_at']),
            _text(tr(f"v2_export.coverage.{observation['coverage_status']}")),
            _number(str(int(observation['position_count'])), 'integer'),
        ))
    return headers, rows


def _layout_sheet(key: str, notes: tuple[str, ...], specs) -> BookSheet:
    row = len(notes) + 3
    tables = []
    for table_key, builder in specs:
        first_row = row + 1
        headers, rows = builder(first_row)
        tables.append(BookTable(
            table_key, tr(f'v2_export.table.{table_key}'),
            tuple(headers), tuple(rows), first_row,
        ))
        row = first_row + 1 + len(rows) + 1
    return BookSheet(key, tr(f'v2_export.sheet.{key}'), notes, tuple(tables))


def build_book(documents: dict[str, dict]) -> Book:
    """Build the shared table model from the three pinned scope documents."""
    total = documents['total']
    securities = documents['securities']
    crypto = documents['crypto']
    locale = current_context().locale
    account_labels: dict[str, str] = {}
    instrument_labels: dict[str, str] = {}
    for document in (total, securities, crypto):
        for row in document['rows']:
            account_labels.setdefault(row['account']['id'], row['account']['label'])
            instrument_labels.setdefault(row['instrument']['id'], _instrument_label(row['instrument']))

    def simple(builder):
        return lambda _first_row: builder()

    overview = _layout_sheet('overview', (
        tr('v2_export.pinned', calculation_id=total['calculation_id']),
        tr('v2_export.valuation_time', time=format_valuation_time(total['valuation_time'])),
    ), (
        ('metadata', simple(lambda: _metadata_table(total))),
        ('figures', simple(lambda: (_figures_table()[0], _figures_rows(total)))),
        ('lines', simple(lambda: _lines_table(total))),
    ))
    securities_sheet = _layout_sheet('securities', (), (
        ('figures', simple(lambda: (_figures_table()[0], _figures_rows(securities)))),
        ('holdings', _holdings_table(securities)),
    ))
    crypto_sheet = _layout_sheet('crypto', (), (
        ('figures', simple(lambda: (_figures_table()[0], _figures_rows(crypto)))),
        ('crypto_detail', simple(lambda: _crypto_detail_table(crypto))),
        ('holdings', _holdings_table(crypto)),
        ('activities', _activities_table(crypto, account_labels, instrument_labels)),
        ('excluded', simple(lambda: _excluded_table(crypto))),
    ))
    class_rows, account_rows, charts = _chart_tables(total)

    def chart_table(rows, first_key):
        def build(_first_row):
            return (tr(f'v2_export.column.{first_key}'), tr('v2_export.column.value')), rows
        return build

    charts_sheet = _layout_sheet('charts', (), (
        ('value_by_class', chart_table(class_rows, 'asset_class')),
        ('value_by_account', chart_table(account_rows, 'account')),
    ))
    notes_sheet = _layout_sheet('notes', (), (
        ('references', simple(lambda: _references_table(total))),
        ('assumptions', simple(lambda: _assumptions_table(total))),
        ('gaps', simple(lambda: _gaps_table(total, account_labels, instrument_labels))),
        ('observations', simple(lambda: _observations_table(total, account_labels))),
    ))
    return Book(
        title=tr('v2_export.title'),
        calculation_id=total['calculation_id'],
        valuation_time=total['valuation_time'],
        currency=total['report_currency'],
        locale=locale,
        sheets=(overview, securities_sheet, crypto_sheet, charts_sheet, notes_sheet),
        charts=charts,
    )


def column_widths(sheet: BookSheet) -> dict[int, float]:
    """One shared width rule for the ODS and Excel writers."""
    cells = sheet.cells()
    end_col = max((column for _, column in cells), default=1)
    widths = {}
    for column in range(1, end_col + 1):
        longest = 0
        for (_, other), cell in cells.items():
            if other != column:
                continue
            length = sum(2 if unicodedata.east_asian_width(char) in {'W', 'F'} else 1
                         for char in cell.value)
            longest = max(longest, length)
        widths[column] = float(min(max(6, longest + 2), 40))
    return widths

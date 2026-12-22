"""Markdown and PDF analysis exports rendered from the shared book."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from kurafolio.formatting import money as display_money, percent as display_percent, quantity as display_quantity
from kurafolio.i18n import presentation_context, tr
from kurafolio.reporting import ReportSection, ReportTable, _pdf
from .book import format_valuation_time


def _display(cell) -> str:
    if cell is None:
        return ''
    if cell.kind == 'text':
        return cell.value
    style = cell.style
    if style in ('money', 'subtotal'):
        return display_money(cell.value)
    if style == 'rate':
        return display_money(cell.value, 4)
    if style == 'quantity':
        return display_quantity(cell.value)
    if style == 'btc_quantity':
        return format(Decimal(cell.value), 'f')
    if style == 'percent':
        return display_percent(cell.value)
    if style == 'integer':
        return str(int(cell.value))
    return cell.value


def _display_rows(table) -> list[list[str]]:
    rows = []
    for row in table.rows:
        cells = [_display(cell) for cell in row]
        if len(cells) < len(table.headers):
            cells += [''] * (len(table.headers) - len(cells))
        rows.append(cells)
    return rows


def write_markdown(book, path: Path) -> None:
    path = Path(path)
    with presentation_context(book.locale):
        lines = [
            f'# {book.title}', '',
            f"{tr('v2_export.meta.calculation_id')}: {book.calculation_id}",
            f"{tr('v2_export.meta.valuation_time')}: {format_valuation_time(book.valuation_time)}",
            f"{tr('v2_export.meta.report_currency')}: {book.currency}",
            f"{tr('v2_export.meta.language')}: {book.locale}", '',
        ]
        clean = lambda text: str(text).replace('|', '\\|').replace('\n', '<br>')
        for sheet in book.sheets:
            lines += [f'## {sheet.title}', '']
            for note in sheet.notes:
                lines += [note, '']
            for table in sheet.tables:
                lines += [f'### {table.title}', '']
                lines += ['| ' + ' | '.join(map(clean, table.headers)) + ' |',
                          '| ' + ' | '.join('---' for _ in table.headers) + ' |']
                for row in _display_rows(table):
                    lines += ['| ' + ' | '.join(map(clean, row)) + ' |']
                lines.append('')
        path.write_text('\n'.join(lines), encoding='utf-8')


def write_pdf(book, charts: dict[str, Path], path: Path, font_path: Path) -> None:
    path = Path(path)
    with presentation_context(book.locale):
        sections = []
        for sheet in book.sheets:
            section = ReportSection(sheet.title, list(sheet.notes))
            for table in sheet.tables:
                rows = _display_rows(table)
                widths = []
                for index, header in enumerate(table.headers):
                    longest = max([len(str(header))] + [
                        len(str(row[index])) for row in rows if index < len(row)])
                    widths.append(max(4, min(longest, 70)))
                section.blocks.append(('table', ReportTable(list(table.headers), rows, widths)))
            sections.append(section)
        for sheet, section in zip(book.sheets, sections):
            if sheet.key != 'charts':
                continue
            for chart in book.charts:
                if chart.key not in charts:
                    raise ValueError('Missing chart image: ' + chart.key)
                section.blocks.append(('chart', Path(charts[chart.key])))
        _pdf(sections, {}, path, Path(font_path))

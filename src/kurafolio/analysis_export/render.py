"""Render one on-demand analysis export from pinned documents."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from pathlib import Path

from kurafolio.i18n import presentation_context
from kurafolio.reporting import _font_path
from .book import build_book
from .charts import render_charts
from .document import write_markdown, write_pdf
from .ods import write_ods
from .xlsx import write_xlsx

FORMATS = {
    'pdf': ('application/pdf', 'pdf'),
    'xlsx': ('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'xlsx'),
    'ods': ('application/vnd.oasis.opendocument.spreadsheet', 'ods'),
    'markdown': ('text/markdown; charset=utf-8', 'md'),
}


@dataclass(frozen=True, slots=True)
class RenderedFile:
    data: bytes
    media_type: str
    name: str
    sha256: str


def _file_stamp(valuation_time: str) -> str:
    stamp = datetime.fromisoformat(valuation_time.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def render_export(documents, fmt, locale, directory: Path) -> RenderedFile:
    """Build the shared book and one format inside the caller's directory."""
    if fmt not in FORMATS:
        raise ValueError('Unknown export format: ' + str(fmt))
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    media_type, extension = FORMATS[fmt]
    with presentation_context(locale):
        book = build_book(documents)
        font = _font_path()
        stamp = _file_stamp(book.valuation_time)
        name = f'kurafolio-analysis-{stamp}-{book.currency}-{locale}.{extension}'
        path = directory / name
        if fmt == 'markdown':
            write_markdown(book, path)
        elif fmt == 'pdf':
            chart_paths = render_charts(book, directory / 'charts', font)
            write_pdf(book, chart_paths, path, font)
        elif fmt == 'ods':
            chart_paths = render_charts(book, directory / 'charts', font)
            write_ods(book, chart_paths, path)
        else:
            write_xlsx(book, path)
        data = path.read_bytes()
        return RenderedFile(data=data, media_type=media_type, name=name,
                            sha256=hashlib.sha256(data).hexdigest())

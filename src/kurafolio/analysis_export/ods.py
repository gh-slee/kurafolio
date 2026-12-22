"""Write and verify the ODS analysis export without LibreOffice."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import math
import zipfile
import xml.etree.ElementTree as ET

from kurafolio.i18n import presentation_context, tr
from kurafolio.workbook import (
    FONT_MEDIA_TYPE, MIME, NS, OF, ROW_HEIGHT_CM, address, add_style, column,
    common_styles, document_font_family, document_font_package, element,
    font_declarations, font_embedding_permissions, load_document_font,
    png_dimensions, tag, xml_bytes,
)

STYLE_MAP = {
    'title': 'title', 'note': 'note', 'section': 'section', 'header': 'header',
    'text': 'body', 'warning': 'warning', 'money': 'money', 'quantity': 'quantity',
    'btc_quantity': 'btc_quantity', 'rate': 'rate',
    'percent': 'calc_exposure_percent', 'integer': 'integer', 'subtotal': 'total_money',
}
WIDTH_CM = Decimal('28')


def _formula(sum_formula) -> str:
    letter = column(sum_formula.column)
    return f'of:=SUM([.{letter}{sum_formula.first_row}:.{letter}{sum_formula.last_row}])'


def _sheet_widths_cm(sheet, end_col: int) -> dict[int, str]:
    """Convert the shared character-width rule to ODS centimetres."""
    from .book import column_widths
    shared = column_widths(sheet)
    widths = {}
    for col in range(1, end_col + 1):
        chars = shared.get(col, 0.5 if col == 1 else 4.0)
        cm = (Decimal(str(chars)) * Decimal('0.2')).quantize(Decimal('0.01'))
        widths[col] = f'{cm:.2f}'
    return widths


def _frame_widths(sheet):
    """Widths that cover the chart frame, extending default columns as needed."""
    cells = sheet.cells()
    end_col = max((col for _, col in cells), default=1)
    while True:
        widths = _sheet_widths_cm(sheet, end_col)
        if sum((Decimal(width) for width in widths.values()), Decimal(0)) >= WIDTH_CM:
            return widths
        end_col += 1


def _frame_end(widths: dict[int, str], width_cm: Decimal):
    cumulative = Decimal(0)
    for col in sorted(widths):
        column_width = Decimal(widths[col])
        if cumulative + column_width >= width_cm:
            return col, width_cm - cumulative
        cumulative += column_width
    raise ValueError('Chart sheet columns do not cover the frame width')


def _frames_for(book, sheet, charts: dict[str, Path]):
    if sheet.key != 'charts' or not book.charts:
        return {}, 0
    cells = sheet.cells()
    end_row = max((row for row, _ in cells), default=1) + 2
    widths = _frame_widths(sheet)
    end_col, end_x = _frame_end(widths, WIDTH_CM)
    placements = {}
    last_row = end_row
    for index, chart in enumerate(book.charts, 1):
        if chart.key not in charts:
            raise ValueError('Missing chart image: ' + chart.key)
        data = Path(charts[chart.key]).read_bytes()
        pixel_width, pixel_height = png_dimensions(data)
        height_cm = (WIDTH_CM * pixel_height / pixel_width).quantize(Decimal('0.0001'))
        whole = int(height_cm // ROW_HEIGHT_CM)
        remainder = height_cm - whole * ROW_HEIGHT_CM
        anchor = end_row + 2
        placements[(anchor, 1)] = {
            'chart': chart, 'data': data, 'width_cm': WIDTH_CM, 'height_cm': height_cm,
            'whole': whole, 'remainder': remainder, 'index': index,
            'end_column': end_col, 'end_x': end_x,
            'end_cell': address(sheet.title, anchor + whole, end_col),
        }
        bottom = anchor + math.ceil(height_cm / ROW_HEIGHT_CM)
        last_row = max(last_row, bottom)
        end_row = bottom + 2
    return placements, last_row


def _cell_xml(parent, cell, frames):
    style = STYLE_MAP[cell.style] if cell is not None else 'body'
    attributes = {'table:style-name': style}
    if cell is not None and cell.formula is not None:
        attributes['table:formula'] = _formula(cell.formula)
    display = None
    if cell is not None:
        if cell.kind == 'number':
            if not Decimal(cell.value).is_finite():
                raise ValueError('Non-finite spreadsheet value')
            attributes.update({'office:value-type': 'float', 'office:value': cell.value})
            display = cell.value
        else:
            attributes.update({'office:value-type': 'string', 'office:string-value': cell.value})
            display = cell.value
    node = element(parent, 'table:table-cell', attributes)
    if display:
        element(node, 'text:p', text=display)
    for frame in frames:
        chart = frame['chart']
        drawing = element(node, 'draw:frame', {
            'draw:name': chart.key, 'draw:z-index': frame['index'],
            'svg:width': f"{frame['width_cm']}cm",
            'svg:height': f"{frame['height_cm']}cm",
            'svg:x': '0cm', 'svg:y': '0cm',
            'table:end-cell-address': frame['end_cell'],
            'table:end-x': f"{frame['end_x']}cm", 'table:end-y': f"{frame['remainder']}cm",
        })
        element(drawing, 'draw:image', {
            'xlink:href': f"Pictures/{chart.key}.png", 'xlink:type': 'simple',
            'xlink:show': 'embed', 'xlink:actuate': 'onLoad',
        })
        element(drawing, 'svg:title', text=chart.title)
        element(drawing, 'svg:desc', text=tr('message.7da00772e44b'))
    return node


def write_ods(book, charts: dict[str, Path], path: Path) -> None:
    """Write one ODS package from the shared book and validate it."""
    path = Path(path)
    with presentation_context(book.locale):
        font_data, font_license = load_document_font()
        root = ET.Element(tag('office:document-content'),
                          {tag('office:version'): '1.2', 'xmlns:of': OF})
        font_declarations(root)
        automatic = element(root, 'office:automatic-styles')
        common_styles(automatic)
        sheet_cells = {sheet.key: sheet.cells() for sheet in book.sheets}
        placements = {}
        frame_rows = {}
        for sheet in book.sheets:
            frames, last_row = _frames_for(book, sheet, charts)
            placements[sheet.key] = frames
            frame_rows[sheet.key] = last_row
        column_styles = {}
        extents = {}
        for sheet in book.sheets:
            cells = sheet_cells[sheet.key]
            end_row = max(max((row for row, _ in cells), default=1), frame_rows[sheet.key])
            end_col = max((col for _, col in cells), default=1)
            if placements[sheet.key]:
                end_col = max(end_col, max(frame['end_column']
                                          for frame in placements[sheet.key].values()))
            extents[sheet.key] = (end_row, end_col)
            widths = _sheet_widths_cm(sheet, end_col)
            for col in range(1, end_col + 1):
                width = widths[col]
                if width not in column_styles:
                    name = f'col{len(column_styles) + 1}'
                    column_styles[width] = name
                    add_style(automatic, name, 'table-column',
                              style_table_column_properties={'style:column-width': f'{width}cm'})
        body = element(root, 'office:body')
        spreadsheet = element(body, 'office:spreadsheet')
        element(spreadsheet, 'table:calculation-settings',
                {'table:automatic-find-labels': 'false',
                 'table:use-regular-expressions': 'false', 'table:use-wildcards': 'true'})
        for sheet in book.sheets:
            table = element(spreadsheet, 'table:table',
                            {'table:name': sheet.title, 'table:style-name': 'table'})
            cells = sheet_cells[sheet.key]
            end_row, end_col = extents[sheet.key]
            widths = _sheet_widths_cm(sheet, end_col)
            for col in range(1, end_col + 1):
                element(table, 'table:table-column',
                        {'table:style-name': column_styles[widths[col]]})
            frames_map = placements[sheet.key]
            for row in range(1, end_row + 1):
                node = element(table, 'table:table-row', {'table:style-name': 'row'})
                for col in range(1, end_col + 1):
                    frame = frames_map.get((row, col))
                    _cell_xml(node, cells.get((row, col)), [frame] if frame else [])
        styles = ET.Element(tag('office:document-styles'), {tag('office:version'): '1.2'})
        font_declarations(styles)
        common_styles(element(styles, 'office:styles'))
        settings_root = ET.Element(tag('office:document-settings'), {tag('office:version'): '1.2'})
        configuration = element(settings_root, 'office:settings')
        view = element(configuration, 'config:config-item-set',
                       {'config:name': 'ooo:view-settings'})
        views = element(view, 'config:config-item-map-indexed', {'config:name': 'Views'})
        entry = element(views, 'config:config-item-map-entry')
        element(entry, 'config:config-item',
                {'config:name': 'ActiveTable', 'config:type': 'string'}, book.sheets[0].title)
        element(entry, 'config:config-item',
                {'config:name': 'ShowGrid', 'config:type': 'boolean'}, 'false')
        meta_root = ET.Element(tag('office:document-meta'), {tag('office:version'): '1.2'})
        metadata = element(meta_root, 'office:meta')
        element(metadata, 'meta:generator', text='Kurafolio analysis export')
        element(metadata, 'meta:user-defined',
                {'meta:name': 'report_locale', 'meta:value-type': 'string'}, book.locale)
        manifest = ET.Element(tag('manifest:manifest'), {tag('manifest:version'): '1.2'})
        element(manifest, 'manifest:file-entry',
                {'manifest:full-path': '/', 'manifest:media-type': MIME, 'manifest:version': '1.2'})
        files = {
            'content.xml': xml_bytes(root),
            'styles.xml': xml_bytes(styles),
            'settings.xml': xml_bytes(settings_root),
            'meta.xml': xml_bytes(meta_root),
        }
        for name in files:
            element(manifest, 'manifest:file-entry',
                    {'manifest:full-path': name, 'manifest:media-type': 'text/xml'})
        for chart in book.charts:
            data = Path(charts[chart.key]).read_bytes()
            package_path = f'Pictures/{chart.key}.png'
            files[package_path] = data
            element(manifest, 'manifest:file-entry',
                    {'manifest:full-path': package_path, 'manifest:media-type': 'image/png'})
        font_package = document_font_package()
        files[font_package] = font_data
        files['Fonts/OFL.txt'] = font_license
        element(manifest, 'manifest:file-entry',
                {'manifest:full-path': font_package, 'manifest:media-type': FONT_MEDIA_TYPE})
        element(manifest, 'manifest:file-entry',
                {'manifest:full-path': 'Fonts/OFL.txt', 'manifest:media-type': 'text/plain'})
        files['META-INF/manifest.xml'] = xml_bytes(manifest)
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as package:
            package.writestr('mimetype', MIME, compress_type=zipfile.ZIP_STORED)
            for name, data in files.items():
                package.writestr(name, data)
        verify_export_ods(path, book)


def verify_export_ods(path: Path, book) -> dict:
    """Validate ODS packaging, styles, formulas, charts, font and license."""
    path = Path(path)
    with presentation_context(book.locale):
        with zipfile.ZipFile(path) as package:
            infos = package.infolist()
            if (not infos or infos[0].filename != 'mimetype'
                    or infos[0].compress_type != zipfile.ZIP_STORED
                    or package.read('mimetype').decode('ascii') != MIME):
                raise ValueError('Invalid ODS package mimetype')
            names = set(package.namelist())
            roots = {}
            for name in names:
                if name.endswith('.xml'):
                    try:
                        roots[name] = ET.fromstring(package.read(name))
                    except ET.ParseError as error:
                        raise ValueError('Malformed ODS XML part: ' + name) from error
            content = roots['content.xml']
            tables = content.findall('.//table:table', NS)
            table_names = [table.attrib[tag('table:name')] for table in tables]
            if table_names != [sheet.title for sheet in book.sheets]:
                raise ValueError('ODS sheet names or order differ from the book')
            declared = {node.get(tag('style:name')) for name in ('content.xml', 'styles.xml')
                        for node in roots[name].findall('.//style:style', NS)}
            for node in content.iter():
                name = node.get(tag('table:style-name'))
                if name and name not in declared:
                    raise ValueError('Undefined ODS style: ' + name)
            formulas = 0
            for cell in content.findall('.//table:table-cell', NS):
                formula = cell.attrib.get(tag('table:formula'))
                if not formula:
                    continue
                formulas += 1
                if not formula.startswith('of:=SUM('):
                    raise ValueError('Unexpected ODS formula: ' + formula)
                if (cell.attrib.get(tag('office:value-type')) != 'float'
                        or cell.attrib.get(tag('office:value')) is None):
                    raise ValueError('ODS formula has no cached float')
            image_nodes = content.findall('.//draw:image', NS)
            references = [node.attrib.get(tag('xlink:href')) for node in image_nodes]
            expected = {f'Pictures/{chart.key}.png' for chart in book.charts}
            if len(references) != len(set(references)) or set(references) != expected:
                raise ValueError('ODS chart images are missing, duplicated or unexpected')
            if {name for name in names if name.startswith('Pictures/')} != expected:
                raise ValueError('Unreferenced or missing ODS chart image file')
            manifest = {entry.attrib[tag('manifest:full-path')]: entry.attrib[tag('manifest:media-type')]
                        for entry in roots['META-INF/manifest.xml'].findall('manifest:file-entry', NS)}
            for image in expected:
                if image not in names or manifest.get(image) != 'image/png':
                    raise ValueError('Missing ODS chart image or manifest entry')
                png_dimensions(package.read(image))
            font_package = document_font_package()
            if font_package not in names or manifest.get(font_package) != FONT_MEDIA_TYPE:
                raise ValueError('Missing embedded ODS document font')
            font_embedding_permissions(package.read(font_package))
            if (manifest.get('Fonts/OFL.txt') != 'text/plain'
                    or 'Fonts/OFL.txt' not in names
                    or b'SIL OPEN FONT LICENSE' not in package.read('Fonts/OFL.txt')):
                raise ValueError('Missing embedded ODS font license')
            return {'sheets': len(tables), 'charts': len(expected), 'formulas': formulas}

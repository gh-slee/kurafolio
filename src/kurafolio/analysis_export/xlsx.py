"""Write and structurally verify the Excel (.xlsx) analysis export with the standard library."""
from __future__ import annotations

from pathlib import Path
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from kurafolio.workbook import column
from .book import column_widths

MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG_REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'
CP = 'http://schemas.openxmlformats.org/package/2006/metadata/core-properties'
DC = 'http://purl.org/dc/elements/1.1/'
DCTERMS = 'http://purl.org/dc/terms/'
XSI = 'http://www.w3.org/2001/XMLSchema-instance'
APP = 'http://schemas.openxmlformats.org/officeDocument/2006/extended-properties'
XML_SPACE = '{http://www.w3.org/XML/1998/namespace}space'

STYLES = ('title', 'note', 'section', 'header', 'text', 'warning', 'money',
          'quantity', 'btc_quantity', 'rate', 'percent', 'integer', 'subtotal')
STYLE_INDEX = {name: index for index, name in enumerate(STYLES)}
BOLD_STYLES = {'title', 'header', 'section', 'subtotal'}
NUMBER_FORMATS = {
    'money': (164, '#,##0.00'),
    'subtotal': (164, '#,##0.00'),
    'quantity': (165, '#,##0.0000'),
    'btc_quantity': (166, '#,##0.00000000'),
    'rate': (167, '#,##0.0000'),
    'percent': (168, '0.00%'),
    'integer': (1, None),
}


def _tag(namespace, name):
    return f'{{{namespace}}}{name}'


def _node(parent, namespace, name, attributes=None, text=None):
    node = ET.SubElement(parent, _tag(namespace, name),
                         {key: str(value) for key, value in (attributes or {}).items()})
    if text is not None:
        node.text = str(text)
    return node


def _xml(root, default=None, prefixes=()):
    """Serialize one part with explicit namespace declarations, without global ET state."""
    by_uri = {}
    if default is not None:
        by_uri[default] = ''
    for prefix, uri in prefixes:
        by_uri[uri] = prefix

    def qname(value):
        if value == XML_SPACE:
            return 'xml:space'
        if value.startswith('{'):
            uri, local = value[1:].split('}', 1)
            if uri not in by_uri:
                raise ValueError('Undeclared XML namespace: ' + uri)
            prefix = by_uri[uri]
            return f'{prefix}:{local}' if prefix else local
        return value

    output = ['<?xml version="1.0" encoding="UTF-8"?>\n']

    def emit(node, is_root=False):
        attributes = []
        if is_root:
            if default is not None:
                attributes.append(f'xmlns="{default}"')
            for prefix, uri in prefixes:
                attributes.append(f'xmlns:{prefix}="{uri}"')
        for key, value in node.attrib.items():
            attributes.append(f'{qname(key)}={quoteattr(str(value))}')
        attr_text = (' ' + ' '.join(attributes)) if attributes else ''
        tag = qname(node.tag)
        children = list(node)
        if not children and not node.text:
            output.append(f'<{tag}{attr_text}/>')
        elif not children:
            output.append(f'<{tag}{attr_text}>{escape(node.text)}</{tag}>')
        else:
            output.append(f'<{tag}{attr_text}>')
            if node.text:
                output.append(escape(node.text))
            for child in children:
                emit(child)
                if child.tail:
                    output.append(escape(child.tail))
            output.append(f'</{tag}>')

    emit(root, True)
    return ''.join(output).encode('utf-8')


def _column_index(letters):
    value = 0
    for letter in letters:
        value = value * 26 + ord(letter) - 64
    return value


def _preserve(text):
    return text != text.strip() or any(char in text for char in '\t\n\r')


def _styles_xml():
    root = ET.Element(_tag(MAIN, 'styleSheet'))
    num_fmts = _node(root, MAIN, 'numFmts', {'count': 5})
    for fmt_id, code in ((164, '#,##0.00'), (165, '#,##0.0000'), (166, '#,##0.00000000'),
                         (167, '#,##0.0000'), (168, '0.00%')):
        _node(num_fmts, MAIN, 'numFmt', {'numFmtId': fmt_id, 'formatCode': code})
    fonts = _node(root, MAIN, 'fonts', {'count': 2})
    for bold in (False, True):
        font = _node(fonts, MAIN, 'font')
        if bold:
            _node(font, MAIN, 'b')
        _node(font, MAIN, 'sz', {'val': '11'})
        _node(font, MAIN, 'name', {'val': 'Calibri'})
        _node(font, MAIN, 'family', {'val': '2'})
    fills = _node(root, MAIN, 'fills', {'count': 2})
    _node(_node(fills, MAIN, 'fill'), MAIN, 'patternFill', {'patternType': 'none'})
    _node(_node(fills, MAIN, 'fill'), MAIN, 'patternFill', {'patternType': 'gray125'})
    borders = _node(root, MAIN, 'borders', {'count': 1})
    border = _node(borders, MAIN, 'border')
    for side in ('left', 'right', 'top', 'bottom', 'diagonal'):
        _node(border, MAIN, side)
    cell_style_xfs = _node(root, MAIN, 'cellStyleXfs', {'count': 1})
    _node(cell_style_xfs, MAIN, 'xf', {
        'numFmtId': 0, 'fontId': 0, 'fillId': 0, 'borderId': 0})
    cell_xfs = _node(root, MAIN, 'cellXfs', {'count': len(STYLES)})
    for style in STYLES:
        num_fmt_id = NUMBER_FORMATS.get(style, (0, None))[0]
        attributes = {
            'numFmtId': num_fmt_id,
            'fontId': 1 if style in BOLD_STYLES else 0,
            'fillId': 0, 'borderId': 0, 'xfId': 0,
        }
        if num_fmt_id:
            attributes['applyNumberFormat'] = 1
        if style in BOLD_STYLES:
            attributes['applyFont'] = 1
        _node(cell_xfs, MAIN, 'xf', attributes)
    cell_styles = _node(root, MAIN, 'cellStyles', {'count': 1})
    _node(cell_styles, MAIN, 'cellStyle', {'name': 'Normal', 'xfId': 0, 'builtinId': 0})
    return _xml(root, default=MAIN)


def _shared_strings_xml(unique, count):
    root = ET.Element(_tag(MAIN, 'sst'),
                      {'count': str(count), 'uniqueCount': str(len(unique))})
    for text in unique:
        item = _node(root, MAIN, 'si')
        attributes = {XML_SPACE: 'preserve'} if _preserve(text) else {}
        _node(item, MAIN, 't', attributes, text=text)
    return _xml(root, default=MAIN)


def _sheet_xml(book_sheet, shared_index):
    root = ET.Element(_tag(MAIN, 'worksheet'))
    cells = book_sheet.cells()
    rows = sorted({row for row, _ in cells})
    end_row = max(rows, default=1)
    end_col = max((col for _, col in cells), default=1)
    width_list = column_widths(book_sheet)
    _node(root, MAIN, 'dimension', {
        'ref': f'A1:{column(end_col)}{end_row}'})
    views = _node(root, MAIN, 'sheetViews')
    _node(views, MAIN, 'sheetView', {'workbookViewId': 0})
    cols = _node(root, MAIN, 'cols')
    for col in range(1, end_col + 1):
        _node(cols, MAIN, 'col', {
            'min': col, 'max': col, 'width': f'{width_list.get(col, 4.0):.2f}',
            'customWidth': 1})
    data = _node(root, MAIN, 'sheetData')
    for row in rows:
        row_node = _node(data, MAIN, 'row', {'r': row})
        for col in sorted(c for r, c in cells if r == row):
            cell = cells[row, col]
            reference = f'{column(col)}{row}'
            style = STYLE_INDEX[cell.style]
            if cell.kind == 'text':
                node = _node(row_node, MAIN, 'c',
                             {'r': reference, 's': style, 't': 's'})
                _node(node, MAIN, 'v', text=shared_index[cell.value])
            else:
                node = _node(row_node, MAIN, 'c', {'r': reference, 's': style})
                if cell.formula is not None:
                    letter = column(cell.formula.column)
                    formula = (f'SUM({letter}{cell.formula.first_row}:'
                               f'{letter}{cell.formula.last_row})')
                    _node(node, MAIN, 'f', text=formula)
                _node(node, MAIN, 'v', text=cell.value)
    return _xml(root, default=MAIN)


def write_xlsx(book, path: Path) -> None:
    """Write a single-sheet-set Excel package from the shared book and verify it."""
    path = Path(path)
    # Collect every shared string in sheet, row and column order.
    shared_index = {}
    unique = []
    reference_count = 0
    for sheet in book.sheets:
        cells = sheet.cells()
        for key in sorted(cells):
            cell = cells[key]
            if cell.kind != 'text':
                continue
            reference_count += 1
            if cell.value not in shared_index:
                shared_index[cell.value] = len(unique)
                unique.append(cell.value)
    parts = {}
    sheets = [(_sheet_xml(sheet, shared_index)) for sheet in book.sheets]
    for index, data in enumerate(sheets, 1):
        parts[f'xl/worksheets/sheet{index}.xml'] = data
    parts['xl/styles.xml'] = _styles_xml()
    parts['xl/sharedStrings.xml'] = _shared_strings_xml(unique, reference_count)

    workbook = ET.Element(_tag(MAIN, 'workbook'))
    sheet_nodes = _node(workbook, MAIN, 'sheets')
    for index, sheet in enumerate(book.sheets, 1):
        _node(sheet_nodes, MAIN, 'sheet', {
            'name': sheet.title, 'sheetId': index, f'{{{REL}}}id': f'rId{index}'})
    parts['xl/workbook.xml'] = _xml(workbook, default=MAIN, prefixes=(('r', REL),))

    relationships = ET.Element(_tag(PKG_REL, 'Relationships'))
    for index in range(1, len(book.sheets) + 1):
        _node(relationships, PKG_REL, 'Relationship', {
            'Id': f'rId{index}',
            'Type': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet',
            'Target': f'worksheets/sheet{index}.xml'})
    _node(relationships, PKG_REL, 'Relationship', {
        'Id': f'rId{len(book.sheets) + 1}',
        'Type': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles',
        'Target': 'styles.xml'})
    _node(relationships, PKG_REL, 'Relationship', {
        'Id': f'rId{len(book.sheets) + 2}',
        'Type': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings',
        'Target': 'sharedStrings.xml'})
    parts['xl/_rels/workbook.xml.rels'] = _xml(relationships, default=PKG_REL)

    package_rels = ET.Element(_tag(PKG_REL, 'Relationships'))
    for rel_id, rel_type, target in (
        ('rId1', 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument',
         'xl/workbook.xml'),
        ('rId2', 'http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties',
         'docProps/core.xml'),
        ('rId3', 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties',
         'docProps/app.xml'),
    ):
        _node(package_rels, PKG_REL, 'Relationship', {
            'Id': rel_id, 'Type': rel_type, 'Target': target})
    parts['_rels/.rels'] = _xml(package_rels, default=PKG_REL)

    content_types = ET.Element(_tag(CT, 'Types'))
    _node(content_types, CT, 'Default', {
        'Extension': 'rels',
        'ContentType': 'application/vnd.openxmlformats-package.relationships+xml'})
    _node(content_types, CT, 'Default', {'Extension': 'xml', 'ContentType': 'application/xml'})
    overrides = [
        ('/xl/workbook.xml',
         'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml'),
    ]
    for index in range(1, len(book.sheets) + 1):
        overrides.append((
            f'/xl/worksheets/sheet{index}.xml',
            'application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml'))
    overrides.extend([
        ('/xl/styles.xml', 'application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml'),
        ('/xl/sharedStrings.xml',
         'application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml'),
        ('/docProps/core.xml', 'application/vnd.openxmlformats-package.core-properties+xml'),
        ('/docProps/app.xml',
         'application/vnd.openxmlformats-officedocument.extended-properties+xml'),
    ])
    for part_name, content_type in overrides:
        _node(content_types, CT, 'Override', {
            'PartName': part_name, 'ContentType': content_type})
    parts['[Content_Types].xml'] = _xml(content_types, default=CT)

    core = ET.Element(_tag(CP, 'coreProperties'))
    _node(core, DC, 'creator', text='Kurafolio')
    parts['docProps/core.xml'] = _xml(
        core, default=CP, prefixes=(('dc', DC), ('dcterms', DCTERMS), ('xsi', XSI)))
    app = ET.Element(_tag(APP, 'Properties'))
    _node(app, APP, 'Application', text='Kurafolio')
    parts['docProps/app.xml'] = _xml(app, default=APP)

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as package:
        for name in sorted(parts):
            package.writestr(name, parts[name])
    verify_xlsx(path)


def verify_xlsx(path: Path) -> dict:
    """Structurally validate the hand-written Excel package."""
    path = Path(path)
    with zipfile.ZipFile(path) as package:
        names = package.namelist()
        if len(names) != len(set(names)):
            raise ValueError('Duplicate Excel package part')
        parts = {name: package.read(name) for name in names}
    roots = {}
    for name, data in parts.items():
        if name.endswith('.xml') or name.endswith('.rels'):
            try:
                roots[name] = ET.fromstring(data)
            except ET.ParseError as error:
                raise ValueError('Malformed Excel XML part: ' + name) from error
    for required in ('[Content_Types].xml', '_rels/.rels', 'docProps/core.xml',
                     'docProps/app.xml', 'xl/workbook.xml', 'xl/_rels/workbook.xml.rels',
                     'xl/styles.xml', 'xl/sharedStrings.xml'):
        if required not in parts:
            raise ValueError('Missing Excel package part: ' + required)
    content_types = roots['[Content_Types].xml']
    defaults = {node.get('Extension'): node.get('ContentType')
                for node in content_types.findall(_tag(CT, 'Default'))}
    overrides = {node.get('PartName'): node.get('ContentType')
                 for node in content_types.findall(_tag(CT, 'Override'))}
    for part_name in overrides:
        if not part_name.startswith('/') or part_name[1:] not in parts:
            raise ValueError('Content types name a missing part: ' + part_name)
    for name in parts:
        if '/' + name in overrides:
            continue
        extension = name.rsplit('.', 1)[-1] if '.' in name else ''
        if extension not in defaults:
            raise ValueError('Part is not covered by content types: ' + name)
    for rels_name, root in roots.items():
        if not rels_name.endswith('.rels'):
            continue
        base = '' if rels_name == '_rels/.rels' else rels_name.rsplit('_rels/', 1)[0]
        for relationship in root.findall(_tag(PKG_REL, 'Relationship')):
            if relationship.get('TargetMode') == 'External':
                continue
            target = posixpath.normpath(posixpath.join(base, relationship.get('Target')))
            target = target.lstrip('/')
            if target not in parts:
                raise ValueError('Dangling relationship target: ' + target)
    shared = roots['xl/sharedStrings.xml']
    items = shared.findall(_tag(MAIN, 'si'))
    try:
        unique_count = int(shared.get('uniqueCount'))
        count = int(shared.get('count'))
    except (TypeError, ValueError):
        raise ValueError('Invalid shared string counts') from None
    if unique_count != len(items):
        raise ValueError('Shared string uniqueCount mismatch')
    styles = roots['xl/styles.xml']
    cell_xfs = styles.find(_tag(MAIN, 'cellXfs'))
    if cell_xfs is None:
        raise ValueError('Missing cellXfs')
    xf_count = len(cell_xfs.findall(_tag(MAIN, 'xf')))
    sheet_names = [node.get('name')
                   for node in roots['xl/workbook.xml'].findall(
                       f'{{{MAIN}}}sheets/{{{MAIN}}}sheet')]
    if len(sheet_names) != len(set(sheet_names)):
        raise ValueError('Duplicate Excel sheet names')
    for name in sheet_names:
        if len(name) > 31 or any(char in '[]:*?\\/' for char in name):
            raise ValueError('Invalid Excel sheet name: ' + name)
    worksheet_parts = [name for name in roots if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', name)]
    if len(worksheet_parts) != len(sheet_names):
        raise ValueError('Worksheet count differs from sheet count')
    string_references = 0
    formulas = 0
    for name in sorted(worksheet_parts):
        root = roots[name]
        previous_row = 0
        for row in root.findall(f'{{{MAIN}}}sheetData/{{{MAIN}}}row'):
            try:
                row_number = int(row.get('r'))
            except (TypeError, ValueError):
                raise ValueError('Invalid Excel row number') from None
            if row_number <= previous_row:
                raise ValueError('Excel row numbers do not increase')
            previous_row = row_number
            previous_column = 0
            for cell in row.findall(_tag(MAIN, 'c')):
                reference = cell.get('r')
                match = re.fullmatch(r'([A-Z]+)([0-9]+)', reference or '')
                if not match:
                    raise ValueError('Invalid Excel cell reference: ' + str(reference))
                column_letters, row_text = match.groups()
                if int(row_text) != row_number:
                    raise ValueError('Excel cell row differs from its row element')
                column_number = _column_index(column_letters)
                if column_number <= previous_column:
                    raise ValueError('Excel cell references do not increase within a row')
                previous_column = column_number
                style = cell.get('s')
                if style is not None:
                    try:
                        index = int(style)
                    except ValueError:
                        raise ValueError('Invalid Excel style index') from None
                    if not 0 <= index < xf_count:
                        raise ValueError('Excel style index out of range')
                if cell.get('t') == 's':
                    string_references += 1
                    value = cell.find(_tag(MAIN, 'v'))
                    if value is None or value.text is None or not value.text.isdigit():
                        raise ValueError('Invalid shared string cell')
                    if not 0 <= int(value.text) < unique_count:
                        raise ValueError('Shared string index out of range')
                formula = cell.find(_tag(MAIN, 'f'))
                if formula is not None:
                    formulas += 1
                    cached = cell.find(_tag(MAIN, 'v'))
                    if cached is None or cached.text is None:
                        raise ValueError('Excel formula has no cached value')
    if count != string_references:
        raise ValueError('Shared string count mismatch')
    return {'sheets': len(sheet_names), 'shared_strings': unique_count, 'formulas': formulas}

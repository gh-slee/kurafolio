"""On-demand V2 export service, HTTP boundary and pinned-calculation tests."""
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import hashlib
import importlib.util
import json
import logging
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

if not all(importlib.util.find_spec(name) for name in ('fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional Web dependencies required')

import test_web_v2_analysis as base
from tests import test_projection_positions as projection
from kurafolio.analysis_export.book import cell_text
from kurafolio.analysis_export.render import FORMATS, RenderedFile, render_export
from kurafolio.analysis_export.xlsx import MAIN, PKG_REL
from kurafolio.market.store import StoredPrices
from kurafolio.market.contract import FxRate
from kurafolio.projection.references import ReferenceSnapshot
from kurafolio.web_v2.analysis import AnalysisService
from kurafolio.web_v2.auth import RequestError
from kurafolio.web_v2.exports import ExportService
from kurafolio.workbook import NS, tag

ROOT = Path(__file__).resolve().parents[1]
EXPORTS_FIXTURE = ROOT / 'tests/fixtures/web_v2/exports-openapi.json'
ANALYSIS_FIXTURE = ROOT / 'tests/fixtures/web_v2/analysis-openapi.json'


class MutableReferences:
    def __init__(self, snapshot):
        self.current = snapshot

    def snapshot(self):
        return self.current


def snapshot_s1():
    return base.snapshot()


def snapshot_s2():
    previous = base.snapshot()
    now = projection.NOW + timedelta(seconds=60)
    fx = tuple(FxRate(rate.base, rate.quote, rate.rate, now.date(), rate.source)
               for rate in previous.fx)
    quote = replace(previous.btc, price=Decimal('70000'), as_of=now)
    return ReferenceSnapshot(now, quote, fx)


def default_state():
    return replace(projection.state(base.purchases(), base.securities()),
                   tenant_id=base.id_(201), portfolio_id=base.id_(202))


def principal(user=None, tenant=None, portfolio=None):
    return SimpleNamespace(
        user_id=user or base.id_(100),
        context=SimpleNamespace(tenant_id=tenant or base.id_(101),
                                portfolio_id=portfolio or base.id_(102)))


def calc_id(number):
    return f'{number:064x}'


@contextmanager
def analysis_harness(*, state=None, reference=None, incarnation='first', epoch=0):
    state = state or default_state()
    references = MutableReferences(reference or snapshot_s1())
    unit = SimpleNamespace(connection=object(), incarnation=incarnation, epoch=epoch)

    @contextmanager
    def transaction(context, *, readonly):
        if not readonly:
            raise AssertionError('analysis reads must be read-only')
        yield unit

    with patch('kurafolio.web_v2.analysis.RequestDatabase') as database, \
         patch('kurafolio.web_v2.analysis.read_accepted_state', return_value=state) as accepted, \
         patch('kurafolio.web_v2.analysis.read_current_entities',
               return_value=base.EMPTY_ENTITIES) as entities:
        database.return_value.transaction.side_effect = transaction
        service = AnalysisService(lambda: object(), references)
        yield SimpleNamespace(service=service, references=references, accepted=accepted,
                              entities=entities, unit=unit, state=state,
                              principal=principal())


def pinned_documents(harness, currency='CAD'):
    identifiers = set()
    for scope in ('securities', 'crypto', 'total'):
        identifiers.add(harness.service.read(harness.principal, scope, currency)['calculation_id'])
    if len(identifiers) != 1:
        raise AssertionError('scopes of one read must share one calculation id')
    identifier = identifiers.pop()
    pin = harness.service.pin(harness.principal, identifier)
    documents = harness.service.pinned_documents(harness.principal, pin)
    return identifier, pin, documents


def parse_ods(path):
    with zipfile.ZipFile(path) as package:
        content = ET.fromstring(package.read('content.xml'))
    grids, formulas = {}, {}
    for table in content.findall('.//table:table', NS):
        name = table.attrib[tag('table:name')]
        grid, sheet_formulas = {}, {}
        for row_index, row in enumerate(table.findall('table:table-row', NS), 1):
            for column_index, cell in enumerate(row.findall('table:table-cell', NS), 1):
                value_type = cell.attrib.get(tag('office:value-type'))
                if value_type == 'float':
                    grid[(row_index, column_index)] = ('number', cell.attrib.get(tag('office:value')))
                elif value_type == 'string':
                    grid[(row_index, column_index)] = ('text', cell.attrib.get(tag('office:string-value')))
                formula = cell.attrib.get(tag('table:formula'))
                if formula:
                    match = re.fullmatch(r'of:=SUM\(\[\.([A-Z]+[0-9]+):\.([A-Z]+[0-9]+)\]\)',
                                         formula)
                    if not match:
                        raise AssertionError('Unexpected ODS formula: ' + formula)
                    sheet_formulas[(row_index, column_index)] = (
                        f'SUM({match.group(1)}:{match.group(2)})')
        grids[name] = grid
        formulas[name] = sheet_formulas
    return grids, formulas


def _column_index(letters):
    value = 0
    for letter in letters:
        value = value * 26 + ord(letter) - 64
    return value


def parse_xlsx(path):
    with zipfile.ZipFile(path) as package:
        shared_root = ET.fromstring(package.read('xl/sharedStrings.xml'))
        shared = [''.join(node.text or '' for node in item.findall(f'{{{MAIN}}}t'))
                  for item in shared_root.findall(f'{{{MAIN}}}si')]
        workbook = ET.fromstring(package.read('xl/workbook.xml'))
        relationships = ET.fromstring(package.read('xl/_rels/workbook.xml.rels'))
        targets = {node.get('Id'): node.get('Target')
                   for node in relationships.findall(f'{{{PKG_REL}}}Relationship')}
        grids, formulas = {}, {}
        sheets = workbook.findall(f'{{{MAIN}}}sheets/{{{MAIN}}}sheet')
        for sheet in sheets:
            target = targets[sheet.get(f'{{http://schemas.openxmlformats.org/officeDocument/2006/relationships}}id')]
            root = ET.fromstring(package.read('xl/' + target))
            grid, sheet_formulas = {}, {}
            for row in root.findall(f'{{{MAIN}}}sheetData/{{{MAIN}}}row'):
                row_number = int(row.get('r'))
                for cell in row.findall(f'{{{MAIN}}}c'):
                    match = re.fullmatch(r'([A-Z]+)([0-9]+)', cell.get('r'))
                    column = _column_index(match.group(1))
                    position = (int(match.group(2)), column)
                    if cell.get('t') == 's':
                        value = cell.find(f'{{{MAIN}}}v').text
                        grid[position] = ('text', shared[int(value)])
                    else:
                        value = cell.find(f'{{{MAIN}}}v')
                        if value is not None:
                            grid[position] = ('number', value.text)
                    formula = cell.find(f'{{{MAIN}}}f')
                    if formula is not None:
                        sheet_formulas[position] = formula.text
                if row_number < 0:
                    raise AssertionError('Invalid row')
            name = sheet.get('name')
            grids[name] = grid
            formulas[name] = sheet_formulas
    return grids, formulas


def grids_equal(first, second):
    if list(first) != list(second):
        return False
    for sheet in first:
        left, right = first[sheet], second[sheet]
        if set(left) != set(right):
            return False
        for position, (kind, value) in left.items():
            other_kind, other_value = right[position]
            if kind != other_kind:
                return False
            if kind == 'number':
                if Decimal(value) != Decimal(other_value):
                    return False
            elif value != other_value:
                return False
    return True


def dummy_rendered(size=4):
    data = b'x' * size
    return RenderedFile(data, FORMATS['markdown'][0],
                        'kurafolio-analysis-20260115T120000Z-CAD-en-CA.md',
                        hashlib.sha256(data).hexdigest())


class StubAnalysis:
    def __init__(self):
        self.pins = {}
        self.snapshot = SimpleNamespace(valuation_time=projection.NOW)
        self.lock = threading.Lock()

    @staticmethod
    def owner(principal):
        return (principal.user_id, principal.context.tenant_id, principal.context.portfolio_id)

    def add(self, principal, calculation_id, currency='CAD'):
        with self.lock:
            self.pins[self.owner(principal), calculation_id] = SimpleNamespace(
                calculation_id=calculation_id, currency=currency, snapshot=self.snapshot)

    def pin(self, principal, calculation_id):
        with self.lock:
            return self.pins.get((self.owner(principal), calculation_id))

    def pinned_documents(self, principal, pin):
        return {
            'total': {'calculation_id': pin.calculation_id,
                      'valuation_time': '2026-01-15T12:00:00.000000Z',
                      'references': {'btc': {'price': {'amount': '60000', 'currency': 'USD'}}},
                      'report_currency': pin.currency},
            'securities': {'calculation_id': pin.calculation_id},
            'crypto': {'calculation_id': pin.calculation_id},
        }


def wait_service(service, principal_value, job_id, statuses=('succeeded', 'failed'), timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = service.status(principal_value, job_id)
        if result['status'] in statuses:
            return result
        time.sleep(0.01)
    raise AssertionError('Timed out waiting for export job')


class Clock:
    def __init__(self, start):
        self.current = start

    def __call__(self):
        return self.current


class ExportServiceTests(unittest.TestCase):
    def setUp(self):
        self.principal = principal()
        self.stub = StubAnalysis()

    def body(self, calculation_id, **changes):
        body = {'calculation_id': calculation_id, 'format': 'markdown',
                'currency': 'CAD', 'locale': 'en-CA'}
        body.update(changes)
        return body

    def test_ac_01_every_export_error_code_is_in_exports_fixture_enum(self):
        """AC-RPT-013A-01: export error codes and boundary propagation are in the exports fixture."""
        from kurafolio.web_v2 import schemas
        frozen = json.loads(EXPORTS_FIXTURE.read_text(encoding='utf-8'))
        components = frozen['components']['schemas']
        self.assertIn('ExportError', components)
        self.assertIn('ExportErrorDetail', components)
        enum = components['ExportErrorDetail']['properties']['code']['enum']
        self.assertEqual(enum, list(schemas.ERROR_CODES))
        for code in ('export_busy', 'export_calculation_expired', 'export_not_ready'):
            self.assertIn(code, enum)
        raised = set()
        source_root = ROOT / 'src/kurafolio/web_v2'
        for name in ('exports.py', 'analysis.py', 'api.py'):
            text = (source_root / name).read_text(encoding='utf-8')
            raised.update(re.findall(r"RequestError\(\s*'([a-z_]+)'", text))
            raised.update(re.findall(r'RequestError\(\s*"([a-z_]+)"', text))
        self.assertIn('analysis_unavailable', raised)
        self.assertIn('export_busy', raised)
        self.assertIn('export_calculation_expired', raised)
        self.assertIn('export_not_ready', raised)
        self.assertLessEqual(raised, set(enum))
        for operations in frozen['paths'].values():
            for operation in operations.values():
                for status, response in operation['responses'].items():
                    if status in ('200', '202'):
                        continue
                    schema = response.get('content', {}).get('application/json', {}).get('schema')
                    if schema:
                        self.assertEqual(schema, {'$ref': '#/components/schemas/ExportError'})

    def test_ac_01_no_job_on_analysis_reads_and_static_import_boundary(self):
        """AC-RPT-013A-01: static import boundary keeps rendering out of ingestion paths."""
        root = ROOT / 'src/kurafolio'
        hits = []
        for path in root.rglob('*.py'):
            relative = path.relative_to(root).as_posix()
            if 'analysis_export' in path.read_text(encoding='utf-8'):
                hits.append(relative)
        self.assertEqual(hits, ['web_v2/exports.py'])
        for forbidden in ('ingestion', 'projection'):
            for path in (root / forbidden).rglob('*.py'):
                self.assertNotIn('analysis_export', path.read_text(encoding='utf-8'))
        self.assertNotIn('analysis_export', (root / 'web_v2/imports.py').read_text(encoding='utf-8'))

    def test_ac_02_recording_renderer_receives_pinned_documents(self):
        """AC-RPT-013A-02: export renders the S1 pin after newer prices arrive."""
        received = []
        done = threading.Event()

        def recording(documents, fmt, locale, directory):
            received.append(documents)
            done.set()
            return dummy_rendered()

        with analysis_harness() as harness:
            first = harness.service.read(harness.principal, 'total', 'CAD')
            s1_id = first['calculation_id']
            harness.references.current = snapshot_s2()
            second = harness.service.read(harness.principal, 'total', 'CAD')
            self.assertNotEqual(second['calculation_id'], s1_id)
            service = ExportService(lambda: harness.service, renderer=recording)
            self.addCleanup(service.close)
            job = service.submit(harness.principal, self.body(s1_id))
            wait_service(service, harness.principal, job['id'])
            self.assertTrue(done.wait(2))
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]['total']['calculation_id'], s1_id)
        self.assertEqual(received[0]['total']['references']['btc']['price']['amount'], '60000')

    def test_ac_02_moved_facts_incarnation_epoch_and_restart_expire_the_pin(self):
        """AC-RPT-013A-02: changed generations, realm or a restart give 409 and no job."""
        with analysis_harness() as harness:
            first = harness.service.read(harness.principal, 'total', 'CAD')
            s1_id = first['calculation_id']
            service = ExportService(lambda: harness.service, renderer=lambda *args: dummy_rendered())
            self.addCleanup(service.close)
            harness.accepted.return_value = replace(harness.state, accepted_generation=3)
            with self.assertRaises(RequestError) as caught:
                service.submit(harness.principal, self.body(s1_id))
            self.assertEqual((caught.exception.code, caught.exception.status),
                             ('export_calculation_expired', 409))
            self.assertEqual(service._jobs, {})
            self.assertIsNone(service._executor)
            harness.accepted.return_value = harness.state
            harness.unit.incarnation = 'replacement'
            with self.assertRaises(RequestError) as caught:
                service.submit(harness.principal, self.body(s1_id))
            self.assertEqual((caught.exception.code, caught.exception.status),
                             ('export_calculation_expired', 409))
            harness.unit.incarnation = 'first'
            harness.unit.epoch = 1
            with self.assertRaises(RequestError) as caught:
                service.submit(harness.principal, self.body(s1_id))
            self.assertEqual((caught.exception.code, caught.exception.status),
                             ('export_calculation_expired', 409))
            harness.unit.epoch = 0
            restarted = ExportService(lambda: AnalysisService(lambda: object(), harness.references),
                                      renderer=lambda *args: dummy_rendered())
            self.addCleanup(restarted.close)
            with self.assertRaises(RequestError) as caught:
                restarted.submit(harness.principal, self.body(s1_id))
            self.assertEqual((caught.exception.code, caught.exception.status),
                             ('export_calculation_expired', 409))
            self.assertEqual(restarted._jobs, {})
            self.assertIsNone(restarted._executor)

    def test_limits_and_dedupe_replay(self):
        """Default-suite coverage: pending limits give export_busy and same-key replay returns one job."""
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking(documents, fmt, locale, directory):
            release.wait(timeout=5)
            return dummy_rendered()

        service = ExportService(lambda: self.stub, renderer=blocking)
        self.addCleanup(service.close)
        for number in range(1, 3):
            identifier = calc_id(number)
            self.stub.add(self.principal, identifier)
            created = service.submit(self.principal, self.body(identifier))
            self.assertEqual(created['attempt'], 1)
            repeated = service.submit(self.principal, self.body(identifier))
            self.assertEqual(repeated['id'], created['id'])
        third_id = calc_id(3)
        self.stub.add(self.principal, third_id)
        with self.assertRaises(RequestError) as caught:
            service.submit(self.principal, self.body(third_id))
        self.assertEqual((caught.exception.code, caught.exception.status), ('export_busy', 429))

        other_service = ExportService(lambda: self.stub, renderer=blocking)
        self.addCleanup(other_service.close)
        for owner_index in range(4):
            owner = principal(user=base.id_(300 + owner_index),
                              tenant=base.id_(310 + owner_index),
                              portfolio=base.id_(320 + owner_index))
            for number in range(1, 3):
                identifier = calc_id(owner_index * 10 + number)
                self.stub.add(owner, identifier)
                other_service.submit(owner, self.body(identifier))
        extra = principal(user=base.id_(399), tenant=base.id_(398), portfolio=base.id_(397))
        extra_id = calc_id(99)
        self.stub.add(extra, extra_id)
        with self.assertRaises(RequestError) as caught:
            other_service.submit(extra, self.body(extra_id))
        self.assertEqual((caught.exception.code, caught.exception.status), ('export_busy', 429))

    def test_failed_render_retries_same_job_three_times_without_data_in_logs(self):
        """Default-suite coverage: a failed render is fixed-code, replay-safe and logs no amounts."""
        calls = []
        failure_message = 'Synthetic broker amount 5140'

        def failing(documents, fmt, locale, directory):
            calls.append(documents)
            raise RuntimeError(failure_message)

        identifier = calc_id(4)
        self.stub.add(self.principal, identifier)
        service = ExportService(lambda: self.stub, renderer=failing)
        self.addCleanup(service.close)
        with self.assertLogs('kurafolio.web_v2.exports', level='WARNING') as captured:
            first = service.submit(self.principal, self.body(identifier))
            failed = wait_service(service, self.principal, first['id'], statuses=('failed',))
            self.assertEqual(failed['error_code'], 'export_render_failed')
            self.assertIsNone(failed['file'])
            second = service.submit(self.principal, self.body(identifier))
            self.assertEqual(second['id'], first['id'])
            failed = wait_service(service, self.principal, first['id'], statuses=('failed',))
            self.assertEqual(failed['attempt'], 2)
            third = service.submit(self.principal, self.body(identifier))
            self.assertEqual(third['id'], first['id'])
            failed = wait_service(service, self.principal, first['id'], statuses=('failed',))
            self.assertEqual(failed['attempt'], 3)
            fourth = service.submit(self.principal, self.body(identifier))
            self.assertEqual(fourth, failed)
        self.assertEqual(len(calls), 3)
        logs = '\n'.join(captured.output)
        self.assertIn('export_render_failed', logs)
        self.assertIn(first['id'], logs)
        self.assertNotIn('5140', logs)
        self.assertNotIn('Synthetic broker', logs)

    def test_closed_service_refuses_submit_and_requeue_checks_pending_limits(self):
        """Default-suite coverage: closed services return 503 and failed retries obey pending limits."""
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        def flaky(documents, fmt, locale, directory):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('first render fails')
            release.wait(timeout=5)
            return dummy_rendered()

        first_id, second_id, third_id = calc_id(40), calc_id(41), calc_id(42)
        for identifier in (first_id, second_id, third_id):
            self.stub.add(self.principal, identifier)
        service = ExportService(lambda: self.stub, renderer=flaky,
                                max_pending_per_owner=1, max_pending=2)
        self.addCleanup(service.close)
        job1 = service.submit(self.principal, self.body(first_id))
        failed = wait_service(service, self.principal, job1['id'], statuses=('failed',))
        self.assertEqual(failed['attempt'], 1)
        service.submit(self.principal, self.body(second_id))
        with self.assertRaises(RequestError) as caught:
            service.submit(self.principal, self.body(first_id))
        self.assertEqual((caught.exception.code, caught.exception.status), ('export_busy', 429))
        still = service.status(self.principal, job1['id'])
        self.assertEqual((still['status'], still['attempt']), ('failed', 1))
        service.close()
        with self.assertRaises(RequestError) as caught:
            service.submit(self.principal, self.body(third_id))
        self.assertEqual((caught.exception.code, caught.exception.status),
                         ('instance_not_ready', 503))
        self.assertIsNone(service._executor)
        self.assertEqual(len(service._jobs), 2)
        release.set()

    def test_retention_eviction_and_limits_by_clock(self):
        """Default-suite coverage: finished jobs expire, evict per owner and by total bytes."""
        clock = Clock(projection.NOW)
        sizes = iter([10] * 20)

        def renderer(documents, fmt, locale, directory):
            return dummy_rendered(next(sizes))

        identifier = calc_id(5)
        self.stub.add(self.principal, identifier)
        service = ExportService(lambda: self.stub, renderer=renderer, clock=clock,
                                retention_seconds=900)
        self.addCleanup(service.close)
        job = service.submit(self.principal, self.body(identifier))
        wait_service(service, self.principal, job['id'])
        self.assertEqual(service.status(self.principal, job['id'])['status'], 'succeeded')
        clock.current = projection.NOW + timedelta(seconds=900)
        with self.assertRaises(RequestError) as caught:
            service.status(self.principal, job['id'])
        self.assertEqual((caught.exception.code, caught.exception.status), ('not_found', 404))

        clock.current = projection.NOW
        eviction = ExportService(lambda: self.stub, renderer=renderer, clock=clock,
                                 files_per_owner=4, max_bytes=256 * 1024 * 1024)
        self.addCleanup(eviction.close)
        job_ids = []
        for number in range(1, 6):
            item = calc_id(100 + number)
            self.stub.add(self.principal, item)
            clock.current = clock.current + timedelta(seconds=1)
            created = eviction.submit(self.principal, self.body(item))
            job_ids.append(created['id'])
            wait_service(eviction, self.principal, created['id'])
        with self.assertRaises(RequestError) as caught:
            eviction.status(self.principal, job_ids[0])
        self.assertEqual(caught.exception.status, 404)
        for remaining in job_ids[1:]:
            self.assertEqual(eviction.status(self.principal, remaining)['status'], 'succeeded')

        byte_clock = Clock(projection.NOW)
        bytes_service = ExportService(lambda: self.stub, renderer=lambda *args: dummy_rendered(10),
                                      clock=byte_clock, max_bytes=25, files_per_owner=10)
        self.addCleanup(bytes_service.close)
        byte_ids = []
        for number in range(1, 4):
            item = calc_id(200 + number)
            self.stub.add(self.principal, item)
            byte_clock.current = byte_clock.current + timedelta(seconds=1)
            created = bytes_service.submit(self.principal, self.body(item))
            byte_ids.append(created['id'])
            wait_service(bytes_service, self.principal, created['id'])
        with self.assertRaises(RequestError) as caught:
            bytes_service.status(self.principal, byte_ids[0])
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(bytes_service.status(self.principal, byte_ids[1])['status'], 'succeeded')
        self.assertEqual(bytes_service.status(self.principal, byte_ids[2])['status'], 'succeeded')


class ExportFakeAuth:
    def __init__(self, settings):
        self.settings = settings
        self.calls = []
        self.financial = object()
        self.principals = {
            'x' * 43: principal(),
            'y' * 43: principal(user=base.id_(110), tenant=base.id_(1101),
                                portfolio=base.id_(1102)),
        }

    def ready(self):
        return True

    def close(self):
        pass

    def resolve(self, token):
        self.calls.append(('resolve', token))
        if token not in self.principals:
            raise RequestError('authentication_required', 401)
        return self.principals[token]

    def csrf(self, token):
        return 'a' * 64

    def budget(self, *args):
        pass

    def admit(self, principal_value, bucket):
        self.calls.append(('admit', bucket))


class ExportHttpTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.references = MutableReferences(snapshot_s1())
        self.state = default_state()
        self.unit = SimpleNamespace(connection=object(), incarnation='first', epoch=0)
        self.stack.enter_context(patch(
            'kurafolio.web_v2.api.MarketReader',
            lambda: SimpleNamespace(read=lambda connection, held: StoredPrices(
                securities={}, btc=None, splits={}, btc_current=False))))
        database = self.stack.enter_context(patch('kurafolio.web_v2.analysis.RequestDatabase'))
        self.accepted = self.stack.enter_context(
            patch('kurafolio.web_v2.analysis.read_accepted_state', return_value=self.state))
        self.stack.enter_context(
            patch('kurafolio.web_v2.analysis.read_current_entities',
                  return_value=base.EMPTY_ENTITIES))

        @contextmanager
        def transaction(context, *, readonly):
            yield self.unit

        database.return_value.transaction.side_effect = transaction
        self.stack.enter_context(patch('kurafolio.web_v2.api.Auth', ExportFakeAuth))

    def make_client(self, profile='ingestion', token='x' * 43, authenticated=True):
        from fastapi.testclient import TestClient
        from kurafolio.web_v2.api import create_app
        settings = SimpleNamespace(schema_profile=profile, origin='http://localhost',
                                   host='localhost', secure=False, cookie_name='session')
        app = create_app(settings, references=self.references)
        client = TestClient(app, base_url=settings.origin)
        self.addCleanup(client.close)
        if authenticated:
            client.cookies.set('session', token)
        return client, app

    def post(self, client, body, *, csrf=True, content=None, query=''):
        headers = {'Origin': 'http://localhost'}
        if csrf:
            headers['X-CSRF-Token'] = 'a' * 64
        if content is not None:
            headers['Content-Type'] = 'application/json'
            return client.post('/api/v2/exports' + query, content=content, headers=headers)
        return client.post('/api/v2/exports' + query, json=body, headers=headers)

    def read_analysis(self, client, scope='total', currency='CAD'):
        response = client.get(f'/api/v2/analysis/{scope}?currency={currency}')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def wait_http_job(self, client, job_id, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = client.get('/api/v2/exports/' + job_id)
            self.assertEqual(response.status_code, 200, response.text)
            value = response.json()
            if value['status'] in ('succeeded', 'failed'):
                return value
            time.sleep(0.02)
        raise AssertionError('Timed out waiting for export job')

    def test_ac_01_reads_create_no_job_executor_or_temp_directory(self):
        """AC-RPT-013A-01: analysis reads and reference refresh render nothing."""
        client, app = self.make_client()
        with tempfile.TemporaryDirectory(prefix='exports-empty-') as directory:
            with patch('tempfile.tempdir', directory):
                for currency in ('CAD', 'USD', 'TWD'):
                    for scope in ('securities', 'crypto', 'total'):
                        self.read_analysis(client, scope, currency)
                self.references.current = snapshot_s2()
                for currency in ('CAD', 'USD', 'TWD'):
                    for scope in ('securities', 'crypto', 'total'):
                        self.read_analysis(client, scope, currency)
                leftovers = [path.name for path in Path(directory).iterdir()
                             if path.name.startswith('kurafolio-export-')]
            self.assertEqual(leftovers, [])
        self.assertEqual(app.state.exports._jobs, {})
        self.assertIsNone(app.state.exports._executor)
        self.assertNotIn('admit', [call[0] for call in app.state.auth.calls])

    def test_ac_06_owner_only_status_file_and_post_refusals(self):
        """AC-RPT-013A-06: another user's job is 404 with the same body as a random id."""
        alpha, app = self.make_client()
        from fastapi.testclient import TestClient
        beta_client = TestClient(app, base_url='http://localhost')
        self.addCleanup(beta_client.close)
        beta_client.cookies.set('session', 'y' * 43)
        analysis = self.read_analysis(alpha)
        identifier = analysis['calculation_id']
        response = self.post(alpha, {'calculation_id': identifier, 'format': 'markdown',
                                     'currency': 'CAD', 'locale': 'en-CA'})
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()['id']
        random_id = base.id_(999)
        def normalized(resp):
            value = resp.json()
            value['error']['request_id'] = 'normalized'
            return resp.status_code, value
        missing = normalized(beta_client.get('/api/v2/exports/' + random_id))
        self.assertEqual(missing, (404, {'error': {'code': 'not_found',
            'message': 'Request could not be completed.', 'request_id': 'normalized'}}))
        other_status = beta_client.get('/api/v2/exports/' + job_id)
        other_file = beta_client.get('/api/v2/exports/' + job_id + '/file')
        self.assertEqual(normalized(other_status), missing)
        self.assertEqual(normalized(other_file), missing)
        refused = self.post(beta_client, {'calculation_id': identifier, 'format': 'markdown',
                                          'currency': 'CAD', 'locale': 'en-CA'})
        self.assertEqual((refused.status_code, refused.json()['error']['code']),
                         (409, 'export_calculation_expired'))
        self.assertEqual(len(app.state.exports._jobs), 1)
        anonymous, _ = self.make_client(authenticated=False)
        self.assertEqual(normalized(anonymous.get('/api/v2/exports/' + job_id))[0], 401)
        self.assertEqual(anonymous.get('/api/v2/exports/' + job_id).json()['error']['code'],
                         'authentication_required')
        self.assertEqual(normalized(self.post(anonymous, {'calculation_id': identifier,
            'format': 'markdown', 'currency': 'CAD', 'locale': 'en-CA'}))[0], 401)

    def test_ac_02_ac_05_file_response_headers_bytes_and_sha(self):
        """AC-RPT-013A-02 AC-RPT-013A-05: the file route serves exact bytes and headers."""
        from kurafolio.web_v2.api import SECURITY_HEADERS
        client, _ = self.make_client()
        identifier = self.read_analysis(client)['calculation_id']
        for fmt in ('markdown', 'xlsx', 'ods', 'pdf'):
            response = self.post(client, {'calculation_id': identifier, 'format': fmt,
                                          'currency': 'CAD', 'locale': 'en-CA'})
            self.assertEqual(response.status_code, 202, response.text)
            job_id = response.json()['id']
            finished = self.wait_http_job(client, job_id)
            self.assertEqual(finished['status'], 'succeeded', finished)
            file_info = finished['file']
            downloaded = client.get('/api/v2/exports/' + job_id + '/file')
            self.assertEqual(downloaded.status_code, 200)
            self.assertEqual(downloaded.headers['content-type'], file_info['media_type'])
            self.assertEqual(downloaded.headers['content-disposition'],
                             f'attachment; filename="{file_info["name"]}"')
            self.assertEqual(len(downloaded.content), file_info['bytes'])
            self.assertEqual(hashlib.sha256(downloaded.content).hexdigest(), file_info['sha256'])
            for name, value in SECURITY_HEADERS.items():
                self.assertEqual(downloaded.headers[name.lower()], value)

    def test_ac_02_moved_calculation_returns_409_without_a_job(self):
        """AC-RPT-013A-02: HTTP export refuses moved facts and creates no job."""
        client, app = self.make_client()
        identifier = self.read_analysis(client)['calculation_id']
        self.accepted.return_value = replace(self.state, accepted_generation=3)
        response = self.post(client, {'calculation_id': identifier, 'format': 'markdown',
                                      'currency': 'CAD', 'locale': 'en-CA'})
        self.assertEqual((response.status_code, response.json()['error']['code']),
                         (409, 'export_calculation_expired'))
        self.assertEqual(app.state.exports._jobs, {})
        self.assertIsNone(app.state.exports._executor)

    def test_ac_06_validation_queries_csrf_and_unsupported_profiles(self):
        """AC-RPT-013A-06: invalid input, query strings, CSRF and profile gating."""
        client, app = self.make_client()
        identifier = self.read_analysis(client)['calculation_id']
        valid = {'calculation_id': identifier, 'format': 'markdown',
                 'currency': 'CAD', 'locale': 'en-CA'}
        for body in (
            {**valid, 'extra': 1},
            {**valid, 'format': 'zip'},
            {**valid, 'currency': 'USD'},
            {**valid, 'locale': 'fr-CA'},
            {**valid, 'calculation_id': '0' * 63},
        ):
            response = self.post(client, body)
            self.assertEqual((response.status_code, response.json()['error']['code']),
                             (422, 'invalid_input'), body)
        duplicate = ('{"calculation_id":"%s","calculation_id":"%s","format":"markdown",'
                     '"currency":"CAD","locale":"en-CA"}') % (identifier, identifier)
        response = self.post(client, None, content=duplicate)
        self.assertEqual((response.status_code, response.json()['error']['code']),
                         (422, 'invalid_input'))
        response = self.post(client, valid, csrf=False)
        self.assertEqual((response.status_code, response.json()['error']['code']),
                         (403, 'csrf_rejected'))
        for method, path in (('post', '/api/v2/exports?x=1'),
                             ('get', '/api/v2/exports/' + base.id_(1) + '?x=1'),
                             ('get', '/api/v2/exports/' + base.id_(1) + '/file?x=1')):
            if method == 'post':
                response = self.post(client, valid, query='?x=1')
            else:
                response = client.get(path)
            self.assertEqual((response.status_code, response.json()['error']['code']),
                             (422, 'invalid_input'))
        response = client.get('/api/v2/exports/not-a-uuid')
        self.assertEqual((response.status_code, response.json()['error']['code']),
                         (422, 'invalid_input'))
        self.assertEqual(app.state.exports._jobs, {})
        for profile in ('identity', 'sources'):
            other, _ = self.make_client(profile=profile)
            for method, path in (('post', '/api/v2/exports'),
                                 ('get', '/api/v2/exports/' + base.id_(1)),
                                 ('get', '/api/v2/exports/' + base.id_(1) + '/file')):
                if method == 'post':
                    response = self.post(other, valid)
                else:
                    response = other.get(path)
                self.assertEqual((response.status_code, response.json()['error']['code']),
                                 (404, 'not_found'))
            openapi = other.get('/api/v2/openapi.json').json()
            active = self.make_client('ingestion')[0].get('/api/v2/openapi.json').json()
            for path in active['paths']:
                if path.startswith('/api/v2/exports'):
                    self.assertNotIn(path, openapi['paths'])

    def test_openapi_exports_fixture_and_unchanged_analysis_fixture(self):
        """Default-suite coverage: live ingestion OpenAPI matches the exports fixture."""
        client, _ = self.make_client()
        live = client.get('/api/v2/openapi.json').json()
        frozen = json.loads(EXPORTS_FIXTURE.read_text(encoding='utf-8'))
        self.assertTrue(set(frozen['paths']) <= set(live['paths']))
        for path, operations in frozen['paths'].items():
            self.assertEqual(live['paths'][path], operations)
        for name in ('ExportRequest', 'ExportJob', 'ExportFile', 'ExportError',
                     'ExportErrorDetail'):
            self.assertEqual(live['components']['schemas'][name],
                             frozen['components']['schemas'][name])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            for contract, fixture in (('analysis', ANALYSIS_FIXTURE), ('exports', EXPORTS_FIXTURE)):
                target = output / f'{contract}.json'
                subprocess.run([sys.executable, str(ROOT / 'scripts/export_web_v2_analysis_schema.py'),
                                '--contract', contract, '--output', str(target)],
                               check=True, capture_output=True)
                self.assertEqual(target.read_bytes(), fixture.read_bytes())


if __name__ == '__main__':
    unittest.main()

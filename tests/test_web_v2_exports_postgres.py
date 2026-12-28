"""Opt-in V2 export HTTP acceptance against disposable migrated PostgreSQL."""
import os
import time
import unittest

from tests import test_web_v2_analysis_postgres as analysis_postgres
from tests import test_web_v2_exports as exports_fixture


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion PostgreSQL HTTP acceptance')
class ExportPostgresTests(analysis_postgres.AnalysisPostgresTests):
    def post_export(self, name, calculation_id, fmt='markdown'):
        client = self.clients[name]
        token = client.get('/api/v2/auth/csrf').json()['csrf_token']
        return client.post(
            '/api/v2/exports',
            json={'calculation_id': calculation_id, 'format': fmt,
                  'currency': 'CAD', 'locale': 'en-CA'},
            headers={'Origin': self.settings.origin, 'X-CSRF-Token': token})

    def wait_job(self, name, job_id, timeout=20):
        client = self.clients[name]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = client.get('/api/v2/exports/' + job_id)
            self.assertEqual(response.status_code, 200, response.text)
            value = response.json()
            if value['status'] in ('succeeded', 'failed'):
                return value
            time.sleep(0.05)
        raise AssertionError('Timed out waiting for export job')

    def test_ac_01_postgres_import_generates_no_job_until_request(self):
        """AC-RPT-013A-01: a new accepted generation renders nothing until POST."""
        before = self.report('SyntheticAlpha')
        self.assertEqual(self.app.state.exports._jobs, {})
        self.assertIsNone(self.app.state.exports._executor)
        with self.owner.engine.begin() as conn:
            self.seed(conn, self.alpha, activities=exports_fixture.base.purchases(), append=True)
        after = self.report('SyntheticAlpha')
        self.assertNotEqual(after['calculation_id'], before['calculation_id'])
        self.assertEqual(self.app.state.exports._jobs, {})
        self.assertIsNone(self.app.state.exports._executor)
        response = self.post_export('SyntheticAlpha', after['calculation_id'])
        self.assertEqual(response.status_code, 202, response.text)
        job = self.wait_job('SyntheticAlpha', response.json()['id'])
        self.assertEqual(job['status'], 'succeeded', job)
        self.assertEqual(len(self.app.state.exports._jobs), 1)
        downloaded = self.clients['SyntheticAlpha'].get(
            '/api/v2/exports/' + job['id'] + '/file')
        self.assertEqual(downloaded.status_code, 200)
        self.assertEqual(len(downloaded.content), job['file']['bytes'])

    def test_ac_06_postgres_two_real_users_never_share_jobs_or_labels(self):
        """AC-RPT-013A-06: two real tenants are refused each other's export."""
        alpha = self.report('SyntheticAlpha')
        identifier = alpha['calculation_id']
        response = self.post_export('SyntheticAlpha', identifier)
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()['id']
        job = self.wait_job('SyntheticAlpha', job_id)
        self.assertEqual(job['status'], 'succeeded', job)
        beta = self.clients['SyntheticBeta']
        random_id = analysis_postgres.fixture.id_(999)
        missing = beta.get('/api/v2/exports/' + random_id)
        self.assertEqual((missing.status_code, missing.json()['error']['code']),
                         (404, 'not_found'))
        alpha_label = 'Synthetic observation A'

        def normalized(result):
            value = result.json()
            value['error']['request_id'] = 'normalized'
            return result.status_code, value

        for path in ('/api/v2/exports/' + job_id, '/api/v2/exports/' + job_id + '/file'):
            response = beta.get(path)
            self.assertEqual(normalized(response), normalized(missing))
            self.assertNotIn(alpha_label, response.text)
        refused = self.post_export('SyntheticBeta', identifier)
        self.assertEqual((refused.status_code, refused.json()['error']['code']),
                         (409, 'export_calculation_expired'))
        self.assertNotIn(alpha_label, refused.text)
        self.assertEqual(len(self.app.state.exports._jobs), 1)
        beta_read = self.report('SyntheticBeta')
        self.assertNotIn(alpha_label, str(beta_read))


# Reuse only the disposable PostgreSQL setup, not its inherited test methods.
for inherited in dir(analysis_postgres.AnalysisPostgresTests):
    if inherited.startswith('test_'):
        setattr(ExportPostgresTests, inherited, None)

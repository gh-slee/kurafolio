"""Database-free APP-011I route contracts: profile gating, closed bodies, anonymous-only access."""
import hashlib
import importlib.util
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TOKEN = 'T' * 42 + '_'
ANONYMOUS, SIGNED_IN = 'x' * 43, 'y' * 43
PATH = '/api/v2/auth/invitation-status'
ORIGIN = 'http://localhost'
HEADERS = {'Origin': ORIGIN, 'X-CSRF-Token': 'a' * 64}


class FakeAuth:
    def __init__(self, settings):
        self.settings, self.calls, self.answer, self.failure = settings, [], 'usable', None

    def ready(self): return True
    def close(self): pass
    def csrf(self, token): return 'a' * 64

    def resolve(self, token):
        from kurafolio.web_v2.auth import RequestError
        if token == ANONYMOUS: return None
        if token == SIGNED_IN: return SimpleNamespace(user_id='10000000-0000-4000-8000-000000000001')
        raise RequestError('authentication_required', 401)

    def invite_status(self, body, peer):
        self.calls.append((body.invite_token, peer))
        if self.failure: raise self.failure
        return {'status': self.answer}


@unittest.skipUnless(importlib.util.find_spec('fastapi') and importlib.util.find_spec('pwdlib'),
                     'Optional Web dependencies required')
class InvitationStatusRouteTests(unittest.TestCase):
    def client(self, profile='ingestion', cookie=ANONYMOUS):
        from fastapi.testclient import TestClient
        from kurafolio.web_v2.api import create_app
        settings = SimpleNamespace(schema_profile=profile, origin=ORIGIN, host='localhost',
                                   secure=False, cookie_name='session')
        with patch('kurafolio.web_v2.api.Auth', FakeAuth): app = create_app(settings)
        client = TestClient(app, base_url=ORIGIN)
        if cookie: client.cookies.set('session', cookie)
        self.addCleanup(client.close)
        return client, app.state.auth

    def paths(self, client):
        # The OpenAPI document needs a signed-in session; restore the anonymous one after.
        client.cookies.set('session', SIGNED_IN)
        try: return client.get('/api/v2/openapi.json').json()['paths']
        finally: client.cookies.set('session', ANONYMOUS)

    def post(self, client, body=None, headers=HEADERS, **kwargs):
        return client.post(PATH, json={'invite_token': TOKEN} if body is None else body, headers=headers, **kwargs)

    def test_ac_01_each_state_is_a_closed_status_body(self):
        """AC-APP-011I-01: usable, expired, revoked and consumed answer exactly {status}."""
        client, auth = self.client()
        for state in ('usable', 'expired', 'revoked', 'consumed'):
            auth.answer = state
            response = self.post(client)
            self.assertEqual((response.status_code, response.json()), (200, {'status': state}))
            self.assertEqual(response.headers['cache-control'], 'no-store, private')
        self.assertEqual(auth.calls[0], (TOKEN, 'testclient'))
        self.assertIn(PATH, self.paths(client))
        # A lapsed anonymous session is not a 200 and never clears the cookie.
        self.assertNotIn('set-cookie', response.headers)

    def test_ac_02_identity_and_sources_profiles_have_no_route(self):
        """AC-APP-011I-02: 404 before origin and CSRF checks, and absent from the OpenAPI document."""
        for profile in ('identity', 'sources'):
            client, auth = self.client(profile)
            for headers in (HEADERS, {}, {'Origin': 'http://wrong'}):
                response = self.post(client, headers=headers)
                self.assertEqual((response.status_code, response.json()['error']['code']), (404, 'not_found'))
            self.assertEqual(client.get(PATH).status_code, 404)
            self.assertEqual(auth.calls, [])
            self.assertNotIn(PATH, self.paths(client))

    def test_ac_04_an_unknown_token_is_the_registration_rejection(self):
        """AC-APP-011I-04: two unknown tokens give the same body apart from request_id."""
        from kurafolio.persistence.identity import IdentityError
        client, auth = self.client()
        auth.failure = IdentityError('registration_rejected')
        first, second = self.post(client), self.post(client, {'invite_token': 'U' * 43})
        self.assertEqual((first.status_code, second.status_code), (400, 400))
        bodies = [response.json() for response in (first, second)]
        for body in bodies: body['error'].pop('request_id')
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[0]['error']['code'], 'registration_rejected')
        self.assertNotIn('set-cookie', first.headers)
        for code, status in (('setup_required', 409), ('rate_limited', 429), ('instance_not_ready', 503)):
            auth.failure = IdentityError(code)
            response = self.post(client)
            self.assertEqual((response.status_code, response.json()['error']['code']), (status, code))

    def test_ac_04_only_an_anonymous_same_origin_caller_with_a_closed_body(self):
        """AC-APP-011I-04: signed-in, missing CSRF, wrong Origin, extra field and query string are refused."""
        client, auth = self.client(cookie=SIGNED_IN)
        response = self.post(client)
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'anonymous_session_required'))
        client, auth = self.client()
        response = self.post(client, headers={'Origin': ORIGIN})
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'csrf_rejected'))
        response = self.post(client, headers={'Origin': 'http://wrong', 'X-CSRF-Token': 'a' * 64})
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'origin_rejected'))
        for body in ({'invite_token': TOKEN, 'username': 'x'}, {}, {'invite_token': 'short'},
                     {'invite_token': TOKEN + 'A'}, {'invite_token': 'é' * 43}, {'invite_token': None}):
            self.assertEqual(self.post(client, body).status_code, 422, body)
        self.assertEqual(client.post(PATH + '?token=' + TOKEN, json={'invite_token': TOKEN},
                                     headers=HEADERS).status_code, 422)
        self.assertEqual(client.get(PATH, headers=HEADERS).status_code, 405)
        no_cookie = self.client(cookie=None)[0]
        self.assertEqual(self.post(no_cookie).status_code, 401)
        self.assertEqual(auth.calls, [])


class InvitationStatusAuthTests(unittest.TestCase):
    """The orchestration shares the registration budget and sends only a digest."""
    def auth(self, failure=None):
        from kurafolio.web_v2.auth import Auth
        auth = Auth.__new__(Auth)
        auth.settings = SimpleNamespace(key=b'k' * 32)
        auth.calls = []
        def call(name, *arguments, **kwargs):
            auth.calls.append((name, *arguments))
            if failure and name == 'consume_budget_v1': raise failure
        auth.store = SimpleNamespace(call=call, invite_status=lambda digest: auth.calls.append(('invite_status', digest)) or 'expired')
        return auth

    def test_ac_04_the_check_spends_one_register_attempt_before_any_lookup(self):
        """AC-APP-011I-04: budgets apply as for registration; the token never reaches the database."""
        auth = self.auth()
        body = SimpleNamespace(invite_token=TOKEN)
        self.assertEqual(auth.invite_status(body, '127.0.0.1'), {'status': 'expired'})
        self.assertEqual(auth.calls, [('consume_budget_v1', 'register', auth.keyed('peer', '127.0.0.1'), None),
                                      ('invite_status', hashlib.sha256(TOKEN.encode()).hexdigest())])
        self.assertNotIn(TOKEN, json.dumps(auth.calls))

    def test_ac_04_an_exhausted_budget_stops_before_the_lookup(self):
        """AC-APP-011I-04: a sixth attempt from one peer is rate_limited and reads nothing."""
        from kurafolio.persistence.identity import IdentityError
        auth = self.auth(IdentityError('rate_limited'))
        with self.assertRaises(IdentityError) as caught:
            auth.invite_status(SimpleNamespace(invite_token=TOKEN), '127.0.0.1')
        self.assertEqual((caught.exception.code, caught.exception.status), ('rate_limited', 429))
        self.assertEqual([call[0] for call in auth.calls], ['consume_budget_v1'])


if __name__ == '__main__':
    unittest.main()

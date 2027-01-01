"""Loopback-only coverage for browser connection capabilities."""
import http.client
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

import connections
import server


class ConnectionHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = server.Server(('127.0.0.1', 0), server.Handler)
        cls.thread = threading.Thread(target=cls.app.serve_forever, daemon=True)
        cls.thread.start()
        cls.host = f'127.0.0.1:{cls.app.server_address[1]}'

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        self.app.vault.purge(all_sessions=True)

    def request(self, path, value, token=None, origin=True):
        conn = http.client.HTTPConnection('127.0.0.1', self.app.server_address[1], timeout=3)
        headers = {'Host': self.host, 'Content-Type': 'application/json'}
        if origin:
            headers['Origin'] = 'http://' + self.host
        if token:
            headers[connections.HEADER] = token
        conn.request('POST', path, json.dumps(value), headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def connect(self, key='test-provider-secret', limit=3):
        return self.request('/v1/connection/connect', {'key': key, 'search_limit': limit})

    def test_test_endpoint_does_not_retain_key_and_report_is_sanitized(self):
        key = 'never-return-this-secret'
        report = {'verified': True, 'routes': {'tavily': True, 'exa': False, 'firecrawl': False}, 'message': 'ready'}
        with patch.object(server.providers, 'probe_routes', return_value=report) as probe:
            status, body = self.request('/v1/connection/test', {'key': key})
        self.assertEqual(status, 200)
        self.assertFalse(body['connected'])
        self.assertNotIn('token', body)
        self.assertEqual(self.app.vault.sessions, {})
        self.assertNotIn(key, json.dumps(body))
        probe.assert_called_once_with(key)

    def test_connect_token_authorizes_live_and_live_research(self):
        key = 'provider-secret-123'
        with patch.object(server.providers, 'probe_routes', return_value={
                'verified': True, 'routes': {'tavily': True, 'exa': False, 'firecrawl': True}}):
            status, body = self.connect(key, limit=2)
        self.assertEqual(status, 200)
        token = body['token']
        captured = []
        def run(request):
            captured.append(request.copy())
            return {'evidence': [], 'failures': [], 'warnings': [], 'usage': {'calls': 0}, 'status': 'ok'}, {}
        with patch.object(server, 'run_search', side_effect=run):
            status1, out1 = self.request('/v1/search', {'query': 'plain live query', 'mode': 'live'}, token)
            status2, out2 = self.request('/v1/search', {'query': 'research question', 'mode': 'live',
                'workflow': 'research', 'include_domains': ['docs.example.org']}, token)
        self.assertEqual((status1, status2), (200, 200))
        self.assertEqual([r['_provider_key'] for r in captured], [key, key])
        self.assertEqual([r.get('workflow') for r in captured], [None, 'research'])
        for output in (out1, out2):
            self.assertNotIn(key, json.dumps(output))
            self.assertNotIn('_provider_key', json.dumps(output))
        self.assertEqual(out2['connection_remaining'], 0)

    def test_expired_or_revoked_tokens_do_not_fall_back_to_environment(self):
        key = 'stored-provider-secret'
        owner = None
        before = time.monotonic()
        token = self.app.vault.issue(key, owner, 2, '')
        self.assertGreaterEqual(self.app.vault.sessions[token].expires, before + connections.TTL)
        self.app.vault.drop(token, owner)
        with patch.dict(os.environ, {'PRODUCK_API_KEY': 'environment-fallback-secret'}), \
             patch.object(server, 'run_search') as run:
            status, body = self.request('/v1/search', {'query': 'live', 'mode': 'live'}, token)
        self.assertEqual(status, 200)
        self.assertTrue(body.get('connection_unavailable'))
        run.assert_not_called()
        self.assertNotIn('environment-fallback-secret', json.dumps(body))
        token = self.app.vault.issue(key, owner, 1, '')
        with self.app.vault.lock:
            self.app.vault.sessions[token].expires = time.monotonic() - 1
        with patch.dict(os.environ, {'PRODUCK_API_KEY': 'environment-fallback-secret'}), \
             patch.object(server, 'run_search') as run:
            _, body = self.request('/v1/search', {'query': 'live', 'mode': 'live'}, token)
        self.assertTrue(body.get('connection_unavailable'))
        run.assert_not_called()

    def test_bad_keys_and_limits_are_rejected(self):
        with patch.object(server.providers, 'probe_routes') as probe:
            for key in ('short', 'contains spaces 123', 'non-ascii-key-ā', 'x' * 513):
                status, _ = self.request('/v1/connection/connect', {'key': key})
                self.assertEqual(status, 400)
            for limit in (0, 11, True, '3', 1.0):
                status, _ = self.request('/v1/connection/connect', {'key': 'valid-provider-key', 'search_limit': limit})
                self.assertEqual(status, 400)
            probe.assert_not_called()

    def test_wrong_origins_are_rejected(self):
        with patch.object(server.providers, 'probe_routes') as probe:
            self.assertEqual(self.request('/v1/connection/connect', {'key': 'valid-provider-key'}, origin=False)[0], 403)
            conn = http.client.HTTPConnection('127.0.0.1', self.app.server_address[1], timeout=3)
            conn.request('POST', '/v1/connection/connect', json.dumps({'key': 'valid-provider-key'}),
                         {'Host': self.host, 'Content-Type': 'application/json', 'Origin': 'https://evil.example'})
            response = conn.getresponse(); response.read(); conn.close()
            self.assertEqual(response.status, 403)
            probe.assert_not_called()

    def test_search_limit_is_consumed_and_enforced(self):
        with patch.object(server.providers, 'probe_routes', return_value={
                'verified': True, 'routes': {'tavily': True, 'exa': False, 'firecrawl': False}}):
            _, body = self.connect(limit=1)
        token = body['token']
        def run(request):
            return {'evidence': [], 'failures': [], 'warnings': [], 'usage': {'calls': 0}, 'status': 'ok'}, {}
        with patch.object(server, 'run_search', side_effect=run) as search:
            self.assertEqual(self.request('/v1/search', {'query': 'first', 'mode': 'live'}, token)[0], 200)
            status, result = self.request('/v1/search', {'query': 'second', 'mode': 'live'}, token)
        self.assertEqual(status, 200)
        self.assertTrue(result.get('connection_unavailable'))
        self.assertEqual(search.call_count, 1)
        self.assertIn('search limit', result['failures'][0]['reason'].lower())

    def test_concurrent_search_is_rejected_and_disconnect_cancels_active(self):
        with patch.object(server.providers, 'probe_routes', return_value={
                'verified': True, 'routes': {'tavily': True, 'exa': False, 'firecrawl': False}}):
            _, body = self.connect(limit=3)
        token = body['token']
        started, release = threading.Event(), threading.Event()
        captured_events = []
        def run(request):
            captured_events.append(request['_cancelled'])
            started.set()
            release.wait(2)
            return {'evidence': [], 'failures': [], 'warnings': [], 'usage': {'calls': 0}, 'status': 'ok'}, {}
        first = {}
        def request_first():
            first['result'] = self.request('/v1/search', {'query': 'blocking', 'mode': 'live'}, token)
        with patch.object(server, 'run_search', side_effect=run):
            thread = threading.Thread(target=request_first); thread.start()
            self.assertTrue(started.wait(1))
            status, result = self.request('/v1/search', {'query': 'parallel', 'mode': 'live'}, token)
            self.assertEqual(status, 200)
            self.assertIn('already running', result['failures'][0]['reason'])
            _, disconnected = self.request('/v1/connection/disconnect', {}, token)
            self.assertFalse(disconnected['connected'])
            self.assertTrue(captured_events[0].is_set())
            release.set(); thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.app.vault.sessions)

    def test_probe_failure_does_not_return_provider_error(self):
        with patch.object(server.providers, 'probe_routes', side_effect=RuntimeError('secret-key diagnostics')):
            status, body = self.request('/v1/connection/test', {'key': 'private-provider-key'})
        self.assertEqual(status, 502)
        self.assertNotIn('secret-key', json.dumps(body))


class VaultUnitTests(unittest.TestCase):
    def test_ttl_and_owner_isolation(self):
        vault = connections.Vault()
        token = vault.issue('private-key', 'alice', 2, '')
        with self.assertRaisesRegex(ValueError, 'expired'):
            vault.begin(token, 'bob', threading.Event())
        self.assertIn(token, vault.sessions)
        vault.sessions[token].expires = time.monotonic() - 1
        with self.assertRaisesRegex(ValueError, 'expired'):
            vault.begin(token, 'alice', threading.Event())
        self.assertNotIn(token, vault.sessions)

    def test_reconnecting_replaces_owner_previous_token_only(self):
        vault = connections.Vault()
        first = vault.issue('first-private-key', 'alice', 2, '')
        bob = vault.issue('bob-private-key', 'bob', 2, '')
        second = vault.issue('second-private-key', 'alice', 2, first)
        self.assertNotIn(first, vault.sessions)
        self.assertIn(bob, vault.sessions)
        self.assertEqual(vault.sessions[second].key, 'second-private-key')
        self.assertEqual(vault.sessions[bob].key, 'bob-private-key')


if __name__ == '__main__':
    unittest.main()

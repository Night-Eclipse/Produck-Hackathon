import http.client
import importlib.util
import json
import sys
import threading
import types
import unittest
from pathlib import Path

# Load the server against deterministic collaborators so these tests never make live calls.
old_modules = {name: sys.modules.get(name) for name in ('engine', 'fixtures', 'providers')}
engine = types.ModuleType('engine')
fixtures = types.ModuleType('fixtures')
providers = types.ModuleType('providers')
def search(request, sources):
    evidence = [{'id': 'example', 'passage': 'café'}] if sources else []
    return ({'request_id': 'test', 'mode': request['mode'], 'query': request['query'],
             'status': 'ok' if evidence else 'no_evidence', 'evidence': evidence,
             'failures': [], 'warnings': [], 'usage': {'elapsed_ms': 0, 'calls': 0,
             'output_chars': 4, 'input_chars': len(request['query']), 'cost_usd': None}},
            {'example': 'café'} if evidence else {})
engine.search = search
engine.check_citation = lambda e, s, p: {'integrity': 'verified', 'quotation': 'exact' if p['quote'] in s else 'absent', 'support': 'not_checked', 'reason': 'checked'}
fixtures.load = lambda scenario: [{'text': 'café'}] if scenario != 'empty' else []
providers.live_search = lambda request: ([{'text': 'café'}], [{'url': '', 'reason': 'provider error'}], 2, ['warning'])
sys.modules.update(engine=engine, fixtures=fixtures, providers=providers)
spec = importlib.util.spec_from_file_location('proofsearch_test_server', Path(__file__).resolve().parents[1] / 'server.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
for name, original in old_modules.items():
    if original is None:
        del sys.modules[name]
    else:
        sys.modules[name] = original

class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.Server(('127.0.0.1', 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def setUp(self):
        with server.rate_lock:
            server.rate_times.clear()
        with server.store.lock:
            server.store.data.clear()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        data = response.read()
        result = response.status, dict(response.getheaders()), json.loads(data) if response.getheader('Content-Type', '').startswith('application/json') else data
        conn.close()
        return result

    def post(self, path, value, headers=None):
        h = {'Content-Type': 'application/json'}
        h.update(headers or {})
        return self.request('POST', path, json.dumps(value).encode(), h)

    def test_health_and_security_headers(self):
        status, headers, body = self.request('GET', '/health')
        self.assertEqual(status, 200)
        self.assertIsInstance(body['live_available'], bool)
        self.assertIn("default-src 'self'", headers['Content-Security-Policy'])
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')

    def test_host_origin_and_paths(self):
        self.assertEqual(self.request('GET', '/health', headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.request('GET', '/health', headers={'Origin': 'http://evil.example'})[0], 403)
        self.assertEqual(self.request('GET', '/server.py')[0], 404)
        self.assertEqual(self.request('GET', '/static/../server.py')[0], 404)

    def test_session_isolation_and_citation(self):
        status, headers, result = self.post('/v1/search', {'query': 'test', 'mode': 'fixture'})
        self.assertEqual(status, 200)
        self.assertEqual(result['status'], 'ok')
        cookie = headers['Set-Cookie']
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        self.assertEqual(self.request('GET', '/v1/evidence/example')[0], 404)
        status, _, result = self.request('GET', '/v1/evidence/example', headers={'Cookie': cookie.split(';')[0]})
        self.assertEqual((status, result['snapshot']), (200, 'café'))
        status, _, result = self.post('/v1/citations/check', {'evidence_id': 'example', 'quote': 'café'}, {'Cookie': cookie.split(';')[0]})
        self.assertEqual((status, result['quotation'], result['support']), (200, 'exact', 'not_checked'))
        self.assertEqual(self.post('/v1/citations/check', {'evidence_id': 'missing', 'quote': 'x'}, {'Cookie': cookie.split(';')[0]})[0], 404)

    def test_forged_cookie_is_replaced(self):
        forged = 'proofsearch_session=' + 'a' * 64
        _, headers, _ = self.post('/v1/search', {'query': 'test', 'mode': 'fixture'}, {'Cookie': forged})
        self.assertNotIn(forged, headers['Set-Cookie'])
        self.assertEqual(self.request('GET', '/v1/evidence/example', headers={'Cookie': forged})[0], 404)

    def test_outage_and_partial(self):
        _, _, result = self.post('/v1/search', {'query': 'test', 'mode': 'fixture', 'scenario': 'outage'})
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(result['failures'])
        _, _, result = self.post('/v1/search', {'query': 'test', 'mode': 'live'})
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['usage']['calls'], 2)
        self.assertEqual(result['warnings'], ['warning'])

    def test_strict_validation(self):
        for value in ({'query': '', 'mode': 'fixture'}, {'query': 'x', 'mode': 'fixture', 'max_results': True}, {'query': 'x', 'mode': 'fixture', 'published_after': '2025-02-29'}, {'query': 'x', 'mode': 'fixture', 'include_domains': ['https://example.com/']}, {'query': 'x', 'mode': 'fixture', 'extra': 1}):
            with self.subTest(value=value):
                self.assertEqual(self.post('/v1/search', value)[0], 400)
        for raw in (b'{"query":"x","query":"y","mode":"fixture"}', b'{"query":NaN}', b'\xff'):
            self.assertEqual(self.request('POST', '/v1/search', raw, {'Content-Type': 'application/json'})[0], 400)
        self.assertEqual(self.request('POST', '/v1/search', b'x' * (server.MAX_BODY + 1), {'Content-Type': 'application/json'})[0], 400)

    def test_store_expiry_and_bounds(self):
        cache = server.Store()
        cache.put('session', [{'id': 'one'}], {'one': 'text'})
        self.assertIsNotNone(cache.get('session', 'one'))
        timestamp, entries = cache.data['session']
        cache.data['session'] = (timestamp - server.STORE_TTL, entries)
        self.assertIsNone(cache.get('session', 'one'))
        for i in range(server.MAX_SESSIONS + 1):
            cache.put(str(i), [], {})
        self.assertEqual(len(cache.data), server.MAX_SESSIONS)

if __name__ == '__main__':
    unittest.main()

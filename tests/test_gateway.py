import base64
import hashlib
import http.client
import json
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import gateway


@unittest.skipUnless(shutil.which('openssl'), 'openssl is required for a temporary test certificate')
class GatewayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cert, key = (str(Path(cls.temp.name) / x) for x in ('cert.pem', 'key.pem'))
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-keyout', key, '-out', cert],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.tokens = {name: secrets.token_urlsafe(32) for name in ('alice', 'bob')}
        users = {name: hashlib.sha256(token.encode()).hexdigest() for name, token in cls.tokens.items()}
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        cls.app = gateway.Gateway(('127.0.0.1', 0), 'localhost', users, context, quota=100)
        cls.host = 'localhost:' + str(cls.app.server_address[1])
        cls.app.expected_host = cls.host
        cls.thread = threading.Thread(target=cls.app.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        cls.thread.join()
        cls.temp.cleanup()

    def request(self, method, path, user=None, value=None, origin=True, token=None):
        conn = http.client.HTTPSConnection('127.0.0.1', self.app.server_address[1],
                                           context=ssl._create_unverified_context(), timeout=5)
        headers = {'Host': self.host}
        if user:
            raw = (user + ':' + (token or self.tokens[user])).encode()
            headers['Authorization'] = 'Basic ' + base64.b64encode(raw).decode()
        if method == 'POST':
            headers['Content-Type'] = 'application/json'
            if origin:
                headers['Origin'] = 'https://' + self.host
        conn.request(method, path, body=json.dumps(value) if value is not None else None, headers=headers)
        response = conn.getresponse()
        result = response.status, dict(response.getheaders()), json.loads(response.read())
        conn.close()
        return result

    def test_teaching_is_scoped_to_authenticated_user(self):
        for user in ('alice','bob'):
            code,_,review=self.request('POST','/v1/search',user,
                dict(query='What is the monthly price?',mode='local',documents=['The plan costs $10 per month.']))
            self.assertEqual(code,200)
            if user=='alice':
                correction=dict(request_id=review['request_id'],topic='refund')
        self.assertEqual(self.request('POST','/v1/coach','alice',correction,origin=False)[0],403)
        self.assertEqual(self.request('POST','/v1/coach','bob',correction)[0],400)
        status,_,step=self.request('POST','/v1/coach','alice',correction)
        self.assertEqual(status,200)
        self.assertEqual(step['topic'],'refund')
        self.assertEqual(step['action'],'request')

    def test_authentication_and_origin(self):
        self.assertEqual(self.request('GET', '/health')[0], 401)
        self.assertEqual(self.request('GET', '/health', 'alice', token='wrong')[0], 401)
        self.assertEqual(self.request('GET', '/health', 'alice')[0], 200)
        self.assertEqual(self.request('POST', '/v1/search', 'alice', {}, origin=False)[0], 403)

    def test_evidence_is_isolated(self):
        status, headers, result = self.request('POST', '/v1/search', 'alice',
            {'query': 'battery recycling', 'mode': 'fixture', 'scenario': 'battery'})
        self.assertEqual(status, 200)
        self.assertNotIn('Set-Cookie', headers)
        self.assertTrue(result['evidence'])
        eid = result['evidence'][0]['id']
        self.assertEqual(self.request('GET', '/v1/evidence/' + eid, 'alice')[0], 200)
        self.assertEqual(self.request('GET', '/v1/evidence/' + eid, 'bob')[0], 404)

    def test_quota_is_per_user(self):
        with self.app.state_lock:
            old = self.app.quota
            self.app.quota = 1
            self.app.times['alice'].clear()
            self.app.times['bob'].clear()
        try:
            self.assertEqual(self.request('GET', '/health', 'alice')[0], 200)
            self.assertEqual(self.request('GET', '/health', 'alice')[0], 429)
            self.assertEqual(self.request('GET', '/health', 'bob')[0], 200)
        finally:
            with self.app.state_lock:
                self.app.quota = old
                self.app.times['alice'].clear()
                self.app.times['bob'].clear()

    def test_failed_authentication_is_throttled(self):
        with self.app.state_lock:
            self.app.auth_failures.clear()
            self.app.global_failures.clear()
            old = self.app.auth_limit
            self.app.auth_limit = 2
        try:
            self.assertEqual(self.request('GET', '/health', 'alice', token='wrong')[0], 401)
            self.assertEqual(self.request('GET', '/health', 'alice', token='wrong')[0], 401)
            self.assertEqual(self.request('GET', '/health', 'alice')[0], 429)
        finally:
            with self.app.state_lock:
                self.app.auth_limit = old
                self.app.auth_failures.clear()
                self.app.global_failures.clear()

    def test_idle_handshake_does_not_block_other_clients(self):
        idle = socket.create_connection(('127.0.0.1', self.app.server_address[1]), timeout=3)
        try:
            self.assertEqual(self.request('GET', '/health', 'alice')[0], 200)
        finally:
            idle.close()

    def test_user_file_validation(self):
        path = Path(self.temp.name) / 'users.json'
        path.write_text('{"alice":"bad"}', encoding='utf-8')
        with self.assertRaises(ValueError):
            gateway.load_users(path)

    def test_cancellation_is_scoped_and_allowed_during_search(self):
        entered, release = threading.Event(), threading.Event()
        token = 'c' * 64
        result = []
        def slow(request):
            entered.set()
            release.wait(4)
            return [], [], 1, []
        with patch.object(gateway.server.providers, 'live_search', side_effect=slow):
            worker = threading.Thread(target=lambda: result.append(self.request('POST', '/v1/search', 'alice',
                {'query': 'test', 'mode': 'live', 'cancellation_token': token})))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                payload = {'cancellation_token': token}
                self.assertEqual(self.request('POST', '/v1/search/cancel', 'bob', payload)[0], 200)
                with gateway.server.cancel_lock:
                    self.assertFalse(gateway.server.active_searches[('alice', token)].is_set())
                self.assertEqual(self.request('POST', '/v1/search/cancel', 'alice', payload)[0], 200)
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(result[0][0], 200)
                self.assertEqual(result[0][2]['status'], 'failed')
                self.assertIsNone(result[0][2]['usage']['calls'])
            finally:
                release.set()
                worker.join(4)


if __name__ == '__main__':
    unittest.main()

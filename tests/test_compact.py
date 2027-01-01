import http.client
import json
import threading
import unittest
from unittest.mock import patch

import server


class CompactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.Server(('127.0.0.1', 0), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def post(self, payload):
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=4)
        conn.request('POST', '/v1/search', json.dumps(payload).encode(), {'Content-Type': 'application/json'})
        res = conn.getresponse()
        raw = res.read()
        status = res.status
        conn.close()
        return status, raw, json.loads(raw)

    def test_real_unicode_query_wire_budget(self):
        query = '\U0001f680' * 2000
        status, raw, data = self.post({'query': query, 'mode': 'fixture'})
        self.assertEqual(status, 200)
        self.assertLessEqual(len(raw), 10000)
        self.assertEqual(data['query'], query)
        self.assertLessEqual(sum(len(x['passage']) for x in data['evidence']), 3000)
        self.assertLessEqual(len(data['evidence']), 5)

    def test_oversized_metadata_and_control_query(self):
        req = server.validate_request({'query': '\x01' * 2000, 'mode': 'fixture', 'max_results': 10, 'max_output_chars': 12000})
        self.assertEqual((req['max_results'], req['max_output_chars']), (5, 3000))
        response = server.failure_response(req, 'x' * 20000)
        server.compact_search_response(response)
        self.assertLessEqual(len(server.json_bytes(response)), 10000)
        self.assertTrue(response['response_truncated'])
        self.assertTrue(response['query_truncated'])

    def test_echo_does_not_displace_battery_evidence(self):
        status, raw, data = self.post({'mode':'fixture','query':'Aurora battery '+chr(0x1f50d)*1985})
        self.assertEqual(status, 200)
        self.assertLessEqual(len(raw), 10000)
        self.assertTrue(data['query_truncated'])
        self.assertEqual(len(data['evidence']), 3)
        self.assertEqual(data['status'], 'ok')

    def test_removal_preserves_honest_counts(self):
        response = server.failure_response({'mode':'fixture', 'query':'test'}, 'error')
        response.update(status='partial', evidence=[{'id':'a', 'passage':'a'*3000, 'title':'x'*12000}], failures=[])
        server.compact_search_response(response)
        self.assertEqual(response['evidence'], [])
        self.assertEqual(response['usage']['output_chars'], 0)
        self.assertEqual(response['status'], 'failed')
        self.assertTrue(response['response_truncated'])
        self.assertLessEqual(len(server.json_bytes(response)), 10000)

    def test_timeout_calls_are_unknown(self):
        gate = threading.Event()
        def slow(request):
            gate.wait(3)
            return server.failure_response(request, 'done'), {}
        try:
            with patch.object(server, 'run_search', slow):
                status, raw, data = self.post({'query':'test', 'mode':'live', 'timeout_ms':1000})
                self.assertEqual(status, 200)
                self.assertIsNone(data['usage']['calls'])
        finally:
            gate.set()

    def test_two_search_slots(self):
        # A prior timed-out worker still owns its permit until the worker exits.
        # Use a bounded wait to verify that both permits are actually returned.
        for _ in range(2):
            self.assertTrue(server.search_slots.acquire(timeout=2))
            self.addCleanup(server.search_slots.release)
        self.assertFalse(server.search_slots.acquire(False))
        status, _, _ = self.post({'query':'test', 'mode':'fixture'})
        self.assertEqual(status, 429)


if __name__ == '__main__':
    unittest.main()

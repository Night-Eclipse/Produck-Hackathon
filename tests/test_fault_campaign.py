"""Offline Produck fault campaign.

Run assertions: python3 -m unittest tests.test_fault_campaign
Regenerate fixture: python3 tests/test_fault_campaign.py --record
All MCP transport is simulated; the provider's real ledger uses a temporary DB.
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import providers
import server


class Response:
    def __init__(self, obj=None, headers=None, raw=None):
        self.raw = raw if raw is not None else json.dumps(obj).encode()
        self.headers = headers or {'Content-Type': 'application/json'}
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, limit): return self.raw[:limit]
    def readline(self, limit):
        if not hasattr(self, 'stream'):
            import io
            self.stream = io.BytesIO(self.raw)
        return self.stream.readline(limit)


class ScriptedOpener:
    def __init__(self, fault): self.fault, self.attempts = fault, 0
    def open(self, request, timeout):
        msg = json.loads(request.data)
        ident, method = msg.get('id'), msg.get('method')
        if method == 'initialize':
            result = {'protocolVersion': providers._VERSION, 'capabilities': {'tools': {}}}
        elif method == 'notifications/initialized':
            return Response(raw=b'')
        else:
            code = msg['params']['arguments']['code']
            if msg['params']['name'] == 'search':
                route = next((r for r in ('tavily:post:/search', 'exa:post:/search', 'firecrawl:post:/scrape') if r in code), '')
                result = {'structuredContent': {'routeId': route, 'auth_status': 'instant'}}
            else:
                self.attempts += 1
                code = msg['params']['arguments']['code']
                if self.fault == 'http_401':
                    import io
                    import urllib.error
                    raise urllib.error.HTTPError(request.full_url, 401, 'unauthorized', {}, io.BytesIO())
                if 'firecrawl:post:/scrape' in code:
                    if self.fault == 'partial_extraction':
                        payload = {'success': True, 'metadata': {'partial': True}, 'markdown': 'Monthly price is $12 and cancellation fee is $3.'}
                    elif self.fault == 'wrong_extract_host':
                        payload = {'metadata': {'url': 'https://evil.example/page'}, 'markdown': 'Monthly price is $12 and cancellation fee is $3.'}
                    else:
                        payload = {'metadata': {'url': 'https://docs.example.org/page'}, 'markdown': 'Monthly price is $12 and cancellation fee is $3.'}
                    result = {'structuredContent': payload}
                elif 'tavily:post:/search' in code and self.fault == 'fallback_502':
                    result = {'structuredContent': {'result': [{'status': 502, 'headers': {}, 'body': {}}], 'error': None}}
                elif 'exa:post:/search' in code:
                    result = {'structuredContent': {'results': [{'url': 'https://docs.example.org/page', 'title': 'Terms', 'text': 'Monthly price is $12 and cancellation fee is $3.'}]}}
                elif self.fault == 'malformed':
                    result = {'structuredContent': {'unexpected': True}}
                else:
                    url = 'https://outsider.example/page' if self.fault == 'wrong_search_host' else 'https://docs.example.org/page'
                    result = {'structuredContent': {'results': [{'url': url, 'title': 'Terms', 'content': 'Monthly price is $12 and cancellation fee is $3.'}]}}
            result = result
        return Response({'jsonrpc': '2.0', 'id': ident, 'result': result}, {'Content-Type': 'application/json', 'Mcp-Session-Id': 'campaign'})


def execute_case(name):
    with tempfile.TemporaryDirectory(prefix='proofsearch-fault-') as td:
        fault = name
        opener = ScriptedOpener(fault)
        env = {'PROOFSEARCH_BUDGET_DB': str(Path(td) / 'calls.sqlite3'),
               'PROOFSEARCH_DAILY_CALL_LIMIT': '100', 'PROOFSEARCH_REQUEST_CALL_LIMIT': '2'}
        env['PRODUCK_API_KEY'] = '' if name == 'auth_failure' else 'offline-test-key'
        if name == 'budget_disabled': env['PROOFSEARCH_DAILY_CALL_LIMIT'] = '0'
        req = {'query': 'monthly price and cancellation fee', 'mode': 'live', 'workflow': 'research',
               'include_domains': ['docs.example.org'], 'max_results': 2, 'max_pages': 2, 'timeout_ms': 5000}
        if name == 'exa_first': req['search_provider'] = 'exa'
        req = server.validate_request(req)
        if name == 'cancelled':
            import threading
            req['_cancelled'] = threading.Event(); req['_cancelled'].set()
        if name == 'deadline': req['_deadline'] = 0
        with patch.dict(os.environ, env, clear=False), patch.object(providers.urllib.request, 'build_opener', return_value=opener):
            response, _ = server.run_search(req)
        db_path = Path(td) / 'calls.sqlite3'
        ledger_count = 0
        if db_path.exists():
            with sqlite3.connect(db_path) as db:
                row = db.execute('SELECT attempts FROM calls').fetchone()
                ledger_count = row[0] if row else 0
        evidence = response.get('evidence', [])
        primary = any(e.get('role') == 'primary' for e in evidence)
        return {'case': name, 'attempts': opener.attempts, 'calls': response.get('usage', {}).get('calls', 0),
                'status': response.get('status'), 'evidence_count': len(evidence), 'primary': primary,
                'failures': [x.get('reason', '') for x in response.get('failures', [])],
                'review_state': response.get('review', {}).get('state'),
                'trace_phases': [x.get('phase') for x in response.get('trace', [])],
                'ledger_count': ledger_count, 'overshoot': opener.attempts > 2}


CASES = ['happy_path', 'exa_first', 'auth_failure', 'http_401', 'fallback_502', 'malformed', 'partial_extraction',
         'wrong_search_host', 'wrong_extract_host', 'deadline', 'cancelled', 'budget_disabled']


class FaultCampaign(unittest.TestCase):
    def test_fault_campaign_safety_and_budget(self):
        rows = [execute_case(case) for case in CASES]
        saved = json.loads((ROOT / 'benchmarks/results/showcase/faults.json').read_text())
        self.assertEqual(saved['cases'], rows)
        by = {r['case']: r for r in rows}
        self.assertTrue(by['happy_path']['primary'])
        self.assertEqual(by['happy_path']['calls'], 2)
        self.assertTrue(by['exa_first']['primary'])
        self.assertEqual(by['exa_first']['calls'], 2)
        self.assertEqual(by['exa_first']['trace_phases'], ['discover', 'search', 'discover', 'extract'])
        self.assertEqual(by['auth_failure']['calls'], 0)
        self.assertFalse(by['auth_failure']['primary'])
        self.assertEqual(by['http_401']['status'], 'failed')
        self.assertEqual(by['fallback_502']['status'], 'partial')
        self.assertEqual(by['fallback_502']['calls'], 2)
        self.assertFalse(by['fallback_502']['primary'])
        self.assertEqual(by['fallback_502']['review_state'], 'insufficient')
        for name in ('malformed', 'partial_extraction', 'wrong_search_host', 'wrong_extract_host'):
            self.assertFalse(by[name]['primary'], name)
        for name in ('fallback_502', 'partial_extraction', 'wrong_extract_host'):
            self.assertEqual(by[name]['review_state'], 'insufficient', name)
        self.assertLessEqual(by['deadline']['calls'], 2)
        self.assertEqual(by['cancelled']['calls'], 0)
        self.assertEqual(by['budget_disabled']['calls'], 0)
        for row in rows:
            self.assertEqual(row['calls'], row['attempts'], row['case'])
            self.assertEqual(row['calls'], row['ledger_count'], row['case'])
            self.assertFalse(row['overshoot'], row['case'])
            self.assertLessEqual(row['attempts'], 2, row['case'])


def record():
    rows = [execute_case(case) for case in CASES]
    out = {'campaign': 'produck-offline-faults-v1', 'transport': 'mocked; no network',
           'command': 'python3 tests/test_fault_campaign.py --record', 'cases': rows}
    target = ROOT / 'benchmarks/results/showcase/faults.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(out, indent=2, sort_keys=True) + '\n'
    target.write_text(rendered)


if __name__ == '__main__' and '--record' in sys.argv:
    record()
elif __name__ == '__main__':
    unittest.main()

import json
import http.client
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import mcp_stdio

ROOT = Path(__file__).resolve().parents[1]

class MCPTests(unittest.TestCase):
    def setUp(self):
        self.proc = subprocess.Popen([sys.executable, str(ROOT / 'mcp_stdio.py')], cwd=ROOT,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        self.proc.stdout.close()
        self.proc.stderr.close()

    def request(self, ident, method, params=None):
        msg = {'jsonrpc': '2.0', 'id': ident, 'method': method}
        if params is not None:
            msg['params'] = params
        self.proc.stdin.write(json.dumps(msg) + '\n')
        self.proc.stdin.flush()
        result = json.loads(self.proc.stdout.readline())
        self.assertEqual(result['id'], ident)
        return result

    def initialize(self):
        result = self.request(1, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}})
        self.assertEqual(result['result']['protocolVersion'], '2025-06-18')
        self.proc.stdin.write(json.dumps({'jsonrpc':'2.0','method':'notifications/initialized'})+'\n')
        self.proc.stdin.flush()

    def call(self, ident, name, args):
        return self.request(ident, 'tools/call', {'name':name, 'arguments':args})['result']

    def test_search_evidence_and_citation_end_to_end(self):
        self.initialize()
        tools = self.request(2, 'tools/list')['result']['tools']
        self.assertEqual({t['name'] for t in tools}, {'search', 'evidence', 'evidence_slice', 'citation'})
        search = self.call(3, 'search', {'query':'How long does the Aurora battery last in cold weather?'})
        self.assertFalse(search['isError'])
        data = json.loads(search['content'][0]['text'])
        self.assertTrue(data['evidence'])
        item = data['evidence'][0]
        evidence = json.loads(self.call(4, 'evidence', {'evidence_id':item['id']})['content'][0]['text'])
        part = self.call(40, 'evidence_slice', {'evidence_id': item['id'], 'length': 8})
        window = json.loads(part['content'][0]['text'])
        self.assertEqual(window['text'], item['passage'][:8])
        self.assertEqual(window['next_start'], item['start'] + 8)
        self.assertTrue(self.call(41, 'search', {'query':'test', 'scenario':'outage'})['isError'])
        self.assertTrue(self.call(42, 'search', {'query':'test', 'cancellation_token':'a'*64})['isError'])
        self.assertEqual(evidence['snapshot'][item['start']:item['end']], item['passage'])
        citation = json.loads(self.call(5, 'citation', {'evidence_id':item['id'], 'quote':item['passage']})['content'][0]['text'])
        self.assertEqual((citation['integrity'], citation['quotation'], citation['support']), ('verified', 'exact', 'not_checked'))
        self.assertTrue(self.call(6, 'evidence', {'evidence_id':'not-found'})['isError'])

    def test_mcp_research_spans(self):
        self.initialize()
        for i, (case, state) in enumerate([('commitment','review_required'), ('dispute','conflict'),
                                            ('missing_terms','insufficient')]):
            ans = self.call(10+i, 'search', dict(query='Acme Pro cancellation monthly price commitment',
                                                workflow='research', scenario=case))
            data = json.loads(ans['content'][0]['text'])
            self.assertEqual(data['review']['state'], state)
            self.assertEqual(data['usage']['calls'], 0)
            f = data['review']['findings'][0]
            payload = {k:f[k] for k in ['evidence_id','quote','start','end']}
            reply = self.call(20+i, 'citation', payload)
            self.assertEqual(json.loads(reply['content'][0]['text'])['quotation'], 'exact')

    def test_live_disabled_and_arbitrary_fields_rejected(self):
        self.initialize()
        self.assertTrue(self.call(2, 'search', {'query':'test', 'mode':'live'})['isError'])
        self.assertTrue(self.call(3, 'search', {'query':'test', 'url':'http://localhost/'})['isError'])
        self.assertTrue(self.call(4, 'evidence', {'evidence_id':'x', 'url':'http://localhost/'})['isError'])

    def test_initialization_and_parse_errors(self):
        self.assertEqual(self.request(1, 'tools/list')['error']['code'], -32002)
        self.proc.stdin.write('{bad json}\n')
        self.proc.stdin.flush()
        self.assertEqual(json.loads(self.proc.stdout.readline())['error']['code'], -32700)
        self.assertEqual(self.request(2, 'initialize', {'protocolVersion':'unknown'})['error']['code'], -32602)
        params = {'protocolVersion':'unknown', 'clientInfo':{'name':'test','version':'1'}, 'capabilities':{}}
        self.assertEqual(self.request(4, 'initialize', params)['result']['protocolVersion'], mcp_stdio.VERSIONS[0])
        self.assertEqual(self.request(5, 'tools/list')['error']['code'], -32002)
        self.proc.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.proc.stdin.flush()
        self.assertEqual(self.request(3, 'unknown')['error']['code'], -32601)

    def test_private_api_rejects_requests_without_token(self):
        adapter = mcp_stdio.Adapter()
        try:
            conn = http.client.HTTPConnection('127.0.0.1', adapter.httpd.server_address[1], timeout=3)
            conn.request('GET', '/health')
            self.assertEqual(conn.getresponse().status, 403)
            conn.close()
        finally:
            adapter.close()

    def test_opt_in_reaches_validated_live_path_without_network(self):
        adapter = mcp_stdio.Adapter(allow_live=True)
        try:
            with patch.object(adapter, 'api', return_value=(200, {'status':'no_evidence'})) as api:
                adapter.call('search', {'query':'example', 'mode':'live'})
                self.assertEqual(api.call_args.args[2]['mode'], 'live')
            with self.assertRaises(ValueError):
                adapter.call('search', {'query':'example', 'mode':'live', 'url':'http://localhost/'})
        finally:
            adapter.close()

if __name__ == '__main__':
    unittest.main()

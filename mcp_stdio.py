"""ProofSearch MCP over newline-delimited JSON-RPC on standard input/output."""
import argparse
import http.client
import json
import secrets
import sys
import threading
import urllib.parse

import server

MAX_MESSAGE = 65536
VERSIONS = ('2025-06-18', '2025-03-26', '2024-11-05')

SEARCH_PROPERTIES = {
    'query': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
    'mode': {'type': 'string', 'enum': ['fixture', 'local', 'live'], 'default': 'fixture'},
    'search_provider': {'type': 'string', 'enum': ['tavily', 'exa'],
                        'description': 'Only for live research. Start with Exa to skip a degraded Tavily route. Default Tavily.'},
    'documents': {'type': 'array', 'minItems': 1, 'maxItems': 2,
                  'items': {'type': 'string', 'minLength': 1, 'maxLength': 12000},
                  'description': 'Only for mode local. Paste an offer and optionally its terms. At most 24000 JSON bytes combined. No provider calls.'},
    'workflow': {'type': 'string', 'enum': ['standard', 'research'], 'default': 'standard',
                 'description': 'Research checks pricing and cancellation terms. Live research needs one exact public include_domains host and may spend two provider attempts.'},
    'scenario': {'type': 'string', 'enum': sorted(server.SCENARIOS)},
    'objective': {'type': 'string', 'maxLength': 2000},
    'claim': {'type': 'string', 'maxLength': 2000},
    'include_domains': {'type': 'array', 'maxItems': 20, 'items': {'type': 'string'}},
    'exclude_domains': {'type': 'array', 'maxItems': 20, 'items': {'type': 'string'}},
    'published_after': {'type': 'string'},
    'max_results': {'type': 'integer', 'minimum': 1, 'maximum': 5},
    'max_pages': {'type': 'integer', 'minimum': 1, 'maximum': 5},
    'max_output_chars': {'type': 'integer', 'minimum': 100, 'maximum': 3000},
    'timeout_ms': {'type': 'integer', 'minimum': 1000, 'maximum': 30000},
}
CITATION_PROPERTIES = {
    'evidence_id': {'type': 'string', 'minLength': 1, 'maxLength': 256},
    'quote': {'type': 'string', 'maxLength': 12000},
    'claim': {'type': 'string', 'maxLength': 2000},
    'source_id': {'type': 'string', 'maxLength': 2000},
    'snapshot_digest': {'type': 'string', 'maxLength': 2000},
    'start': {'type': 'integer', 'minimum': 0, 'maximum': server.MAX_SNAPSHOT},
    'end': {'type': 'integer', 'minimum': 0, 'maximum': server.MAX_SNAPSHOT},
}
def schema(properties, required):
    return {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}

TOOLS = [
    {'name': 'search', 'description': 'Search fixtures, review supplied documents in local mode or search operator-enabled live sources. Choose workflow research for cited conditions, a provider trace and optional next_step advice. Verify inspect spans using citation. A request is a draft and never authorizes another paid call.', 'inputSchema': schema(SEARCH_PROPERTIES, ['query'])},
    {'name': 'evidence_slice', 'description': 'Read a bounded window from a stored, untrusted snapshot. Defaults to the passage start. Continue with next_start in Unicode code points.', 'inputSchema': schema({
        'evidence_id': CITATION_PROPERTIES['evidence_id'],
        'start': {'type': 'integer', 'minimum': 0, 'maximum': server.MAX_SNAPSHOT},
        'length': {'type': 'integer', 'minimum': 1, 'maximum': 2000, 'default': 800},
    }, ['evidence_id'])},
    {'name': 'evidence', 'description': 'Retrieve a stored evidence item and its normalized snapshot from this process session.', 'inputSchema': schema({'evidence_id': CITATION_PROPERTIES['evidence_id']}, ['evidence_id'])},
    {'name': 'citation', 'description': 'Check an exact quotation against stored evidence. This does not assess semantic support.', 'inputSchema': schema(CITATION_PROPERTIES, ['evidence_id', 'quote'])},
]

class Adapter:
    def __init__(self, allow_live=False):
        self.allow_live = allow_live
        self.initialized = False
        self.negotiated = False
        self.cookie = None
        token = secrets.token_hex(32)
        self._token = token
        class PrivateHandler(server.Handler):
            def guard(self):
                supplied = self.headers.get_all('X-Proofsearch-Local-Token', [])
                if len(supplied) != 1 or not secrets.compare_digest(supplied[0].encode('latin-1'), token.encode('ascii')):
                    self.error_json(403, 'Forbidden')
                    return False
                return super().guard()
        self.httpd = server.Server(('127.0.0.1', 0), PrivateHandler)

        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    def api(self, method, path, value=None):
        headers = {'X-Proofsearch-Local-Token': self._token}
        body = None
        if value is not None:
            body = server.json_bytes(value)
            headers['Content-Type'] = 'application/json'
        if self.cookie:
            headers['Cookie'] = self.cookie
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=35)
        try:
            conn.request(method, path, body, headers)
            res = conn.getresponse()
            data = res.read(server.MAX_SNAPSHOT * 7 + 20000)
            if res.getheader('Set-Cookie'):
                self.cookie = res.getheader('Set-Cookie').split(';', 1)[0]
            value = json.loads(data)
            return res.status, value
        finally:
            conn.close()

    def call(self, name, args):
        if not isinstance(args, dict):
            raise ValueError('Arguments must be an object')
        if name == 'search':
            if set(args) - set(SEARCH_PROPERTIES):
                raise ValueError('Unknown search argument')
            args = dict(args)
            args.setdefault('mode', 'fixture')
            if args['mode'] == 'live' and not self.allow_live:
                raise ValueError('Live search is disabled; start with --allow-live to enable it')
            server.validate_request(args)
            if args.get('max_results', 5) > 5 or args.get('max_output_chars', 1800) > 3000:
                raise ValueError('Search limit exceeds MCP maximum')
            return self.api('POST', '/v1/search', args)
        if name == 'evidence_slice':
            if set(args) - {'evidence_id', 'start', 'length'}:
                raise ValueError('Unknown slice argument')
            length = args.get('length', 800)
            if type(length) is not int or not 1 <= length <= 2000:
                raise ValueError('Invalid slice length')
            status, value = self.call('evidence', {'evidence_id': args.get('evidence_id')})
            if status != 200:
                return status, value
            item, snapshot = value['evidence'], value['snapshot']
            start = args.get('start', item['start'])
            if type(start) is not int or not 0 <= start < len(snapshot):
                raise ValueError('Invalid slice start')
            end = min(start + length, len(snapshot))
            return status, dict(evidence_id=item['id'], snapshot_digest=item['snapshot_digest'],
                                offset_unit='unicode_code_points', start=start, end=end,
                                text=snapshot[start:end], untrusted=True, total=len(snapshot),
                                next_start=end if end < len(snapshot) else None)
        if name == 'evidence':
            if set(args) != {'evidence_id'} or not isinstance(args['evidence_id'], str) or not args['evidence_id'] or len(args['evidence_id']) > 256:
                raise ValueError('Invalid evidence_id')
            return self.api('GET', '/v1/evidence/' + urllib.parse.quote(args['evidence_id'], safe=''))
        if name == 'citation':
            if set(args) - set(CITATION_PROPERTIES) or not {'evidence_id', 'quote'} <= set(args):
                raise ValueError('Invalid citation arguments')
            return self.api('POST', '/v1/citations/check', args)
        raise ValueError('Unknown tool')

    def dispatch(self, msg):
        if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or not isinstance(msg.get('method'), str):
            return {'jsonrpc': '2.0', 'id': msg.get('id') if isinstance(msg, dict) else None, 'error': {'code': -32600, 'message': 'Invalid Request'}}
        request_id = msg.get('id')
        if 'id' in msg and (type(request_id) not in (str, int) or isinstance(request_id, bool) or
                            (isinstance(request_id, str) and len(request_id) > 256)):
            return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid Request'}}
        method, params = msg['method'], msg.get('params', {})
        if 'id' not in msg:
            if method == 'notifications/initialized' and self.negotiated and isinstance(params, dict):
                self.initialized = True
            return None
        def error(code, message):
            return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': message}}
        if not isinstance(params, dict):
            return error(-32602, 'Invalid params')
        if method == 'initialize':
            version = params.get('protocolVersion')
            if self.negotiated:
                return error(-32600, 'Already initialized')
            info = params.get('clientInfo')
            if (not isinstance(version, str) or not version
                    or not isinstance(params.get('capabilities'), dict)
                    or not isinstance(info, dict)
                    or not all(isinstance(info.get(k), str) and info[k] for k in ('name', 'version'))):
                return error(-32602, 'Invalid initialization parameters')
            self.negotiated = True
            result = {'protocolVersion': version if version in VERSIONS else VERSIONS[0], 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'proofsearch', 'version': '1.0.0'}}
        elif method == 'ping':
            result = {}
        elif not self.initialized:
            return error(-32002, 'Server not initialized')
        elif method == 'tools/list':
            result = {'tools': TOOLS}
        elif method == 'tools/call':
            try:
                name = params.get('name')
                if not isinstance(name, str):
                    return error(-32602, 'Invalid tool name')
                status, data = self.call(name, params.get('arguments', {}))
                def wrap(value):
                    failed = status >= 400 or (name == 'search' and value.get('status') == 'failed')
                    return {'content': [{'type': 'text', 'text': server.json_bytes(value).decode('utf-8')}],
                            'isError': failed}
                if name == 'search' and status < 400:
                    server.compact_search_response(data, encode=lambda value: server.json_bytes(
                        {'jsonrpc': '2.0', 'id': request_id, 'result': wrap(value)}) + b'\n')
                result = wrap(data)
            except ValueError as exc:
                result = {'content': [{'type': 'text', 'text': str(exc)}], 'isError': True}
            except Exception:
                result = {'content': [{'type': 'text', 'text': 'Local search service failed'}], 'isError': True}
        else:
            return error(-32601, 'Method not found')
        return {'jsonrpc': '2.0', 'id': request_id, 'result': result}


def main():
    parser = argparse.ArgumentParser(description='ProofSearch MCP stdio server')
    parser.add_argument('--allow-live', action='store_true', help='Allow live searches (may consume provider credits)')
    args = parser.parse_args()
    adapter = Adapter(args.allow_live)
    try:
        while True:
            line = sys.stdin.buffer.readline(MAX_MESSAGE + 1)
            if not line:
                break
            if len(line) > MAX_MESSAGE:
                while line and not line.endswith(b'\n'):
                    line = sys.stdin.buffer.readline(MAX_MESSAGE + 1)
                response = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Message too large'}}
            else:
                try:
                    msg = json.loads(line.decode('utf-8'), object_pairs_hook=server.strict_object, parse_constant=server.reject_constant)
                    response = adapter.dispatch(msg)
                except (ValueError, UnicodeError, RecursionError):
                    response = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}}
            if response is not None:
                sys.stdout.buffer.write(server.json_bytes(response) + b'\n')
                sys.stdout.buffer.flush()
    except BrokenPipeError:
        # Avoid a second failing flush during interpreter shutdown.
        import os
        with open(os.devnull, 'wb') as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
    finally:
        adapter.close()

if __name__ == '__main__':
    main()

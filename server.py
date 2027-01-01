"""Loopback-only JSON API for ProofSearch (Python 3.10+)."""
import argparse
import datetime
import http.cookies
import http.server
import json
import os
import queue
import re
import secrets
import threading
import time
import urllib.parse
from collections import OrderedDict, deque
from pathlib import Path

import agent
import connections
import engine
import fixtures
import providers

MAX_BODY = 32768
MAX_SEARCH_BYTES = 10000
MAX_SEARCH_RESULTS = 5
MAX_SEARCH_CHARS = 3000
MAX_SESSIONS = 32
MAX_EVIDENCE = 30
STORE_TTL = 1800
MAX_SNAPSHOT = 100000
STATIC = {'/': ('index.html', 'text/html; charset=utf-8'), '/index.html': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/styles.css': ('styles.css', 'text/css; charset=utf-8'), '/favicon.svg': ('favicon.svg', 'image/svg+xml')}
STATIC_DIR = Path(__file__).resolve().parent / 'static'
DOMAIN = re.compile(r'^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$')
RESEARCH_SCENARIOS = {'commitment', 'dispute', 'missing_terms'}
SCENARIOS = RESEARCH_SCENARIOS | {'battery', 'hostile', 'stale', 'locked', 'empty', 'partial', 'outage', 'unicode'}

class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = OrderedDict()

    def _purge(self, now):
        for key in list(self.data):
            if now - self.data[key][0] >= STORE_TTL:
                del self.data[key]

    def put(self, session, evidence, snapshots):
        now = time.monotonic()
        with self.lock:
            self._purge(now)
            _, entries = self.data.pop(session, (now, OrderedDict()))
            for item in evidence:
                eid = item.get('id')
                snapshot = snapshots.get(eid)
                if isinstance(eid, str) and isinstance(snapshot, str) and len(snapshot) <= MAX_SNAPSHOT:
                    entries.pop(eid, None)
                    entries[eid] = (item, snapshot)
            while len(entries) > MAX_EVIDENCE:
                entries.popitem(last=False)
            self.data[session] = (now, entries)
            while len(self.data) > MAX_SESSIONS:
                self.data.popitem(last=False)

    def exists(self, session):
        with self.lock:
            self._purge(time.monotonic())
            return session in self.data

    def get(self, session, eid):
        with self.lock:
            self._purge(time.monotonic())
            record = self.data.get(session)
            return record[1].get(eid) if record else None

store = Store()
search_slots = threading.BoundedSemaphore(2)
rate_lock = threading.Lock()
rate_times = deque()
cancel_lock = threading.Lock()
active_searches = {}
pending_cancels = OrderedDict()


def cancellation_token(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ValueError('Invalid cancellation token')
    return value


def purge_cancellations():
    now = time.monotonic()
    for key, stamp in list(pending_cancels.items()):
        if now - stamp >= 60:
            del pending_cancels[key]
    while len(pending_cancels) > 128:
        pending_cancels.popitem(last=False)

def rate_allowed():
    now = time.monotonic()
    with rate_lock:
        while rate_times and now - rate_times[0] >= 60:
            rate_times.popleft()
        if len(rate_times) >= 120:
            return False
        rate_times.append(now)
        return True

def validate_request(value):
    if not isinstance(value, dict):
        raise ValueError('Request must be an object')
    allowed = {'query', 'objective', 'claim', 'mode', 'scenario', 'include_domains', 'exclude_domains', 'published_after', 'max_results', 'max_pages', 'max_output_chars', 'timeout_ms', 'cancellation_token', 'workflow', 'documents', 'search_provider'}
    if set(value) - allowed:
        raise ValueError('Unknown request field')
    out = dict(value)
    if 'cancellation_token' in out:
        cancellation_token(out['cancellation_token'])
    for name, limit in [('query', 2000), ('objective', 2000), ('claim', 2000)]:
        if name == 'query' or name in out:
            v = out.get(name)
            if not isinstance(v, str) or len(v) > limit or (name == 'query' and not v.strip()):
                raise ValueError('Invalid ' + name)
    if out.get('mode') not in ('fixture', 'live', 'local'):
        raise ValueError('Invalid mode')
    if out['mode'] == 'local':
        documents = out.get('documents')
        if (not isinstance(documents, list) or not 1 <= len(documents) <= 2
                or any(not isinstance(d, str) or not d.strip() or len(d) > 12000
                       or any(0xD800 <= ord(c) <= 0xDFFF for c in d) for d in documents)
                or len(json_bytes(documents)) > 24000):
            raise ValueError('Provide one or two nonempty documents, up to 12000 characters each and 24000 JSON bytes combined')
        if (out.get('workflow', 'research') != 'research'
                or set(out) & {'scenario', 'published_after', 'include_domains', 'exclude_domains'}):
            raise ValueError('Local reviews do not accept web filters, fixture scenarios or standard search')
        out['workflow'] = 'research'
    elif 'documents' in out:
        raise ValueError('Documents require local mode')
    if 'scenario' in out and (not isinstance(out['scenario'], str) or out['scenario'] not in SCENARIOS):
        raise ValueError('Invalid scenario')
    if out.get('workflow', 'standard') not in ('standard', 'research'):
        raise ValueError('Invalid workflow')
    if out['mode'] == 'fixture' and out.get('scenario') in RESEARCH_SCENARIOS:
        if out.get('workflow') == 'standard':
            raise ValueError('This fixture requires research mode')
        out['workflow'] = 'research'
    reviewing = out.get('workflow') == 'research'
    if out['mode'] != 'local':
        out.setdefault('scenario', 'commitment' if reviewing else 'battery')
    if reviewing and out['mode'] == 'fixture' and out['scenario'] not in RESEARCH_SCENARIOS:
        raise ValueError('Select commitment, dispute or missing_terms for research')
    for name in ('include_domains', 'exclude_domains'):
        if name in out:
            domains = out[name]
            if not isinstance(domains, list) or len(domains) > 20 or any(not isinstance(d, str) or not DOMAIN.fullmatch(d) for d in domains):
                raise ValueError('Invalid ' + name)
    if 'search_provider' in out and (not reviewing or out['mode'] != 'live'
            or out['search_provider'] not in ('tavily', 'exa')):
        raise ValueError('Select tavily or exa only for live research')
    if reviewing and out['mode'] == 'live':
        if out.get('published_after'):
            raise ValueError('Research pages have no verified publication date')
        domains = out.get('include_domains', [])
        if len(domains) != 1 or not providers._safe_host('https://' + domains[0]):
            raise ValueError('Live research requires one public host in include_domains')
        host = domains[0].lower()
        if any(host == d.lower() or host.endswith('.' + d.lower()) for d in out.get('exclude_domains', [])):
            raise ValueError('Research host is excluded')
    if 'published_after' in out:
        date = out['published_after']
        if not isinstance(date, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            raise ValueError('Invalid published_after')
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            raise ValueError('Invalid published_after') from None
    for name, low, high, default in [('max_results', 1, 10, 5), ('max_pages', 1, 5, 5), ('max_output_chars', 100, 12000, 1800), ('timeout_ms', 1000, 30000, 30000 if reviewing and out['mode'] == 'live' else 15000)]:
        v = out.get(name, default)
        if type(v) is not int or not low <= v <= high:
            raise ValueError('Invalid ' + name)
        out[name] = v
    if out['mode'] == 'local' and min(out['max_pages'], out['max_results']) < len(out['documents']):
        raise ValueError('Allow at least one page and result per supplied document')
    out['max_results'] = min(out['max_results'], MAX_SEARCH_RESULTS)
    out['max_output_chars'] = min(out['max_output_chars'], MAX_SEARCH_CHARS)
    return out

def incomplete_review(reason):
    return {'state': 'insufficient', 'summary': reason, 'findings': []}


def fixture_trace(scenario):
    # These are illustrative stages. Zero execution time and no external service names.
    missing = scenario == 'missing_terms'
    return [
        dict(phase='discover', provider='Fixture', status='ok', elapsed_ms=0,
             detail='Loaded a synthetic research case. No API calls.'),
        dict(phase='search', provider='Fixture', status='ok', elapsed_ms=0,
             detail='Retrieved the advertised policy.'),
        dict(phase='extract', provider='Fixture', status='failed' if missing else 'ok',
             elapsed_ms=0, detail='Terms unavailable.' if missing else 'Loaded the governing terms.')
    ]


def run_search(request):
    started = time.monotonic()
    sources, failures, calls, warnings = [], [], 0, []
    try:
        if request.get('_cancelled') is not None and request['_cancelled'].is_set():
            return failure_response(request, 'Search cancelled'), {}
        reviewing = request.get('workflow') == 'research'
        if reviewing:
            import research
            if request['mode'] == 'local':
                sources = [dict(url=f'proofsearch://document/{index}', text=text,
                                title='Offer' if index == 1 else 'Additional terms',
                                role='supplied', provider='user', retrieval_mode='pasted', access_status='ok')
                           for index, text in enumerate(request['documents'], 1)]
                trace = [dict(provider='Local', phase='input', status='ok', elapsed_ms=0,
                              detail=f'{len(sources)} supplied document(s). No provider calls.')]
            elif request['mode'] == 'fixture':
                sources = research.fixtures(request['scenario'])
                trace = fixture_trace(request['scenario'])
                if request['scenario'] == 'missing_terms':
                    failures.append({'url': '', 'reason': 'Synthetic terms page unavailable'})
            else:
                sources, failures, calls, warnings, trace = providers.research_search(request)
        elif request['mode'] == 'fixture':
            if request['scenario'] == 'outage':
                failures = [{'url': '', 'reason': 'Simulated fixture outage'}]
            else:
                sources = fixtures.load(request['scenario'])
        else:
            sources, failures, calls, warnings = providers.live_search(request)
        if request.get('_cancelled') is not None and request['_cancelled'].is_set():
            return failure_response(request, 'Search cancelled', int((time.monotonic() - started) * 1000), calls), {}
        response, snapshots = engine.search(request, sources)
        response['failures'] = list(response.get('failures', [])) + list(failures)
        response['warnings'] = list(response.get('warnings', [])) + list(warnings)
        response.setdefault('usage', {})['calls'] = calls
        if response['failures']:
            response['status'] = 'partial' if response.get('evidence') else 'failed'
        if reviewing:
            response.update(workflow='research', trace=trace)
            response['review'] = research.analyze(request, sources, response, snapshots)
            if request['mode'] == 'local':
                represented = {e['url'] for e in response['evidence'] if not e.get('span_clipped')}
                complete = len(represented) == len(sources)
                trace.append(dict(provider='Local', phase='retrieve', status='ok' if complete else 'partial',
                                  elapsed_ms=int((time.monotonic()-started)*1000),
                                  detail=f'{len(represented)}/{len(sources)} documents with unclipped evidence.'))
                if not complete:
                    response['review'].pop('calculation', None)
                    response['review'].update(state='insufficient', summary='Some supplied text has no complete passage. Check the original or adjust the question and limits.')
                    if response['evidence']:
                        response['status'] = 'partial'
            if request['mode'] == 'live' and (not any(e.get('role') == 'primary' for e in response['evidence']) or not any(
                    step.get('phase') == 'extract' and step.get('status') == 'ok' for step in trace)):
                response['review'] = incomplete_review('Primary text unavailable. Check the terms before relying on a search excerpt.')
                response['review']['coverage'] = research.coverage(request['query'], [])
        response['usage']['elapsed_ms'] = int((time.monotonic() - started) * 1000)
        return response, snapshots
    except Exception:
        response = failure_response(request, 'Search failed', int((time.monotonic() - started) * 1000), calls)
        response['failures'] = list(failures) + response['failures']
        response['warnings'] = list(warnings)
        return response, {}

def failure_response(request, reason, elapsed=0, calls=0):
    response = {'request_id': secrets.token_hex(16), 'mode': request['mode'], 'query': request['query'], 'status': 'failed', 'evidence': [], 'failures': [{'url': '', 'reason': reason}], 'warnings': [], 'usage': {'elapsed_ms': elapsed, 'calls': calls, 'output_chars': 0, 'input_chars': len(request['query']), 'cost_usd': None}}

    if request.get('workflow') == 'research':
        response.update(workflow='research', trace=[], review=incomplete_review(reason))
    return response


def json_bytes(value):
    # Backslash-escape lone surrogates while keeping ordinary Unicode compact.
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8', errors='backslashreplace')


def compact_search_response(response, encode=json_bytes):
    """Fit the actual wire representation without changing citation-bearing spans."""
    omitted = False
    evidence = response['evidence']
    while len(evidence) > MAX_SEARCH_RESULTS or sum(len(x.get('passage', '')) for x in evidence) > MAX_SEARCH_CHARS:
        evidence.pop()
        omitted = True
    def refresh():
        response['usage']['output_chars'] = sum(len(x.get('passage', '')) for x in evidence)
        if omitted:
            response.pop('next_step', None)
            if 'review' in response:
                response['review'] = incomplete_review('The response was shortened. Inspect the retained sources before deciding.')
            response['response_truncated'] = True
            if response['status'] in ('ok', 'no_evidence', 'partial'):
                response['status'] = 'partial' if evidence else 'failed'
    refresh()
    # Preserve evidence before optional guidance, including the MCP envelope.
    if len(encode(response)) > MAX_SEARCH_BYTES:
        response.pop('next_step', None)
    if len(encode(response)) > MAX_SEARCH_BYTES and len(response['query']) > 120:
        # Preserve the actual evidence before spending space on a duplicate query.
        response['query'] = response['query'][:120]
        response['query_truncated'] = True
    if len(encode(response)) > MAX_SEARCH_BYTES and response.get('trace'):
        for step in response['trace']:
            step.pop('detail', None)
        response['trace_compacted'] = True
    while len(encode(response)) > MAX_SEARCH_BYTES:
        omitted = True
        if evidence:
            evidence.pop()
        elif response['warnings']:
            response['warnings'].pop()
        elif response.get('trace'):
            response['trace'].pop()
        elif response['failures']:
            response['failures'].pop()
        else:
            # A query consisting of escaped control characters can alone exceed
            # the budget. Preserve the longest prefix that fits and disclose it.
            query = response['query']
            response['query_truncated'] = True
            lo, hi = 0, len(query)
            refresh()
            while lo < hi:
                mid = (lo + hi + 1) // 2
                response['query'] = query[:mid]
                if len(encode(response)) <= MAX_SEARCH_BYTES:
                    lo = mid
                else:
                    hi = mid - 1
            response['query'] = query[:lo]
            break
        refresh()
    refresh()
    return response


def strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate key')
        result[key] = value
    return result

def reject_constant(_):
    raise ValueError('Invalid number')

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'ProofSearch'
    sys_version = ''

    def log_message(self, format, *args):
        pass

    def send_bytes(self, status, body, content_type, cookie=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        if cookie:
            self.send_header('Set-Cookie', 'proofsearch_session=' + cookie + '; Path=/; HttpOnly; SameSite=Strict; Max-Age=1800')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def send_json(self, status, value, cookie=None):
        self.send_bytes(status, json_bytes(value), 'application/json; charset=utf-8', cookie)

    def error_json(self, status, message):
        self.close_connection = True
        self.send_json(status, {'error': message})

    def guard(self):
        port = self.server.server_address[1]
        host = self.headers.get('Host', '').lower()
        if len(self.headers.get_all('Host', [])) != 1 or host not in (f'localhost:{port}', f'127.0.0.1:{port}'):
            self.error_json(403, 'Invalid host')
            return False
        origins = self.headers.get_all('Origin', [])
        if len(origins) > 1 or (origins and origins[0].lower() != 'http://' + host):
            self.error_json(403, 'Invalid origin')
            return False
        if not rate_allowed():
            self.error_json(429, 'Rate limit exceeded')
            return False
        return True

    def session(self):
        cookie = http.cookies.SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            value = cookie['proofsearch_session'].value
            if re.fullmatch(r'[0-9a-f]{64}', value) and store.exists(value):
                return value
        except (KeyError, http.cookies.CookieError):
            pass
        return None

    def cancellation_owner(self):
        identity = getattr(self, 'identity', None)
        if identity is not None:
            return identity
        # Keep the request namespace stable if its evidence session expires or
        # is evicted while provider work is outstanding. This grants no access
        # to evidence: the separate, unguessable cancellation token is required.
        cookie = http.cookies.SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            value = cookie['proofsearch_session'].value
            if re.fullmatch(r'[0-9a-f]{64}', value):
                return value
        except (KeyError, http.cookies.CookieError):
            pass
        return None

    def read_json(self):
        if self.headers.get_all('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
            raise ValueError('Invalid content length')
        length = self.headers.get('Content-Length', '')
        if not re.fullmatch(r'[0-9]{1,8}', length) or int(length) > MAX_BODY:
            raise ValueError('Invalid content length')
        if self.headers.get_content_type() != 'application/json':
            raise ValueError('Content-Type must be application/json')
        raw = self.rfile.read(int(length))
        if len(raw) != int(length):
            raise ValueError('Incomplete request')
        try:
            return json.loads(raw.decode('utf-8'), object_pairs_hook=strict_object, parse_constant=reject_constant)
        except (UnicodeError, ValueError, RecursionError):
            raise ValueError('Invalid JSON') from None

    def do_GET(self):
        if not self.guard():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == '/health':
            self.send_json(200, {'live_available': bool(os.environ.get('PRODUCK_API_KEY'))})
        elif path in STATIC:
            filename, mime = STATIC[path]
            try:
                data = (STATIC_DIR / filename).read_bytes()
            except OSError:
                self.error_json(404, 'Not found')
                return
            self.send_bytes(200, data, mime)
        elif path.startswith('/v1/evidence/'):
            eid = path[len('/v1/evidence/'):]
            if not eid or len(eid) > 256 or '/' in eid:
                self.error_json(404, 'Evidence not found')
                return
            item = store.get(self.session(), eid)
            if item is None:
                self.error_json(404, 'Evidence not found')
            else:
                self.send_json(200, {'evidence': item[0], 'snapshot': item[1]})
        else:
            self.error_json(404, 'Not found')

    def do_POST(self):
        if not self.guard():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path not in connections.PATHS and path not in ('/v1/coach', '/v1/search', '/v1/search/cancel', '/v1/citations/check'):
            self.error_json(404, 'Not found')
            return
        try:
            payload = self.read_json()
            if path == '/v1/coach':
                if len(self.headers.get_all('Origin', [])) != 1 or self.headers.get_all(connections.HEADER):
                    self.error_json(403, 'Use this browser session without provider credentials')
                    return
                owner = (getattr(self, 'identity', None), self.session())
                self.send_json(200,self.server.coaches.teach(owner,payload))
                return
            if path in connections.PATHS or self.headers.get_all(connections.HEADER):
                # Browser credentials are only accepted at the guarded origin.
                if len(self.headers.get_all('Origin', [])) != 1:
                    self.error_json(403, 'Same-origin requests only')
                    return
                if path in connections.PATHS:
                    connections.handle(self, path, payload, providers.probe_routes)
                    return
            if path == '/v1/search':
                request = validate_request(payload)
                if self.headers.get_all(connections.HEADER):
                    if request['mode'] != 'live' or len(self.headers.get_all(connections.HEADER)) != 1:
                        raise ValueError('Invalid connection header')
                    request['_connection'] = self.headers[connections.HEADER]
                self.handle_search(request)
            elif path == '/v1/search/cancel':
                if not isinstance(payload, dict) or set(payload) != {'cancellation_token'}:
                    raise ValueError('Invalid cancellation request')
                token = cancellation_token(payload['cancellation_token'])
                owner = self.cancellation_owner()
                key = (owner, token)
                with cancel_lock:
                    purge_cancellations()
                    pending_cancels[key] = time.monotonic()
                    event = active_searches.get(key)
                    if event is not None:
                        event.set()
                    purge_cancellations()
                self.send_json(200, {'cancellation_requested': True})
            else:
                self.handle_citation(payload)
        except ValueError as exc:
            self.error_json(400, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def handle_search(self, request):
        if not search_slots.acquire(blocking=False):
            self.error_json(429, 'Search capacity exceeded')
            return
        result = queue.Queue(maxsize=1)
        # Share the outer deadline so queue/setup time cannot restart a fresh
        # provider timeout or permit a fallback after the HTTP deadline.
        started = time.monotonic()
        request = dict(request, _deadline=started + request['timeout_ms'] / 1000,
                       _cancelled=threading.Event())
        key = None
        if 'cancellation_token' in request:
            owner = self.cancellation_owner()
            key = (owner, request['cancellation_token'])
            with cancel_lock:
                purge_cancellations()
                if key in active_searches:
                    search_slots.release()
                    self.error_json(409, 'Cancellation token already in use')
                    return
                if key in pending_cancels:
                    request['_cancelled'].set()
                active_searches[key] = request['_cancelled']
        connection = request.pop('_connection', None)
        def work():
            try:
                if connection is not None:
                    try:
                        secret, remaining = self.server.vault.begin(connection, getattr(self, 'identity', None), request['_cancelled'])
                    except ValueError as exc:
                        failure = failure_response(request, str(exc))
                        failure['connection_unavailable'] = True
                        result.put((failure, {}))
                        return
                    try:
                        response, snaps = run_search(dict(request, _provider_key=secret))
                        # Defense in depth against a provider reflecting credentials.
                        if secret.encode() in json_bytes(response) or any(secret in s for s in snaps.values()):
                            response, snaps = failure_response(request, 'Unsafe provider response withheld', calls=response['usage']['calls']), {}
                        response['connection_remaining'] = remaining
                        result.put((response, snaps))
                    finally:
                        self.server.vault.end(connection, request['_cancelled'])
                else:
                    result.put(run_search(request))
            finally:
                if key is not None:
                    with cancel_lock:
                        active_searches.pop(key, None)
                search_slots.release()
        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError:
            if key is not None:
                with cancel_lock:
                    active_searches.pop(key, None)
            search_slots.release()
            self.error_json(503, 'Search worker unavailable')
            return
        while True:
            if request['_cancelled'].is_set():
                elapsed = int((time.monotonic() - started) * 1000)
                response, snapshots = failure_response(request, 'Search cancelled', elapsed, None), {}
                break
            remaining = request['_deadline'] - time.monotonic()
            if remaining <= 0:
                request['_cancelled'].set()
                response, snapshots = failure_response(request, 'Search deadline exceeded', request['timeout_ms'], None), {}
                break
            try:
                response, snapshots = result.get(timeout=min(0.05, remaining))
                if request['_cancelled'].is_set() or time.monotonic() >= request['_deadline']:
                    continue
                break
            except queue.Empty:
                continue
        session = self.session()
        new_session = not session
        if new_session:
            session = secrets.token_hex(32)
        kept = [item for item in response.get('evidence', []) if isinstance(snapshots.get(item.get('id')), str) and len(snapshots[item['id']]) <= MAX_SNAPSHOT]
        if len(kept) != len(response.get('evidence', [])):
            response['evidence'] = kept
            if 'review' in response:
                response['review'] = incomplete_review('Snapshot unavailable for one or more findings.')
            response['failures'].append({'url': '', 'reason': 'Snapshot storage limit exceeded'})
            response['status'] = 'partial' if kept else 'failed'
        if 'review' in response:
            owner = (getattr(self, 'identity', None), session)
            try:
                response['next_step'] = self.server.coaches.suggest(owner,response)
            except (OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError):
                response['warnings'].append('Topic model unavailable. Review evidence manually.')
        compact_search_response(response)
        store.put(session, response['evidence'], snapshots)
        self.send_json(200, response, session)

    def handle_citation(self, payload):
        if not isinstance(payload, dict) or set(payload) - {'evidence_id', 'quote', 'claim', 'start', 'end', 'source_id', 'snapshot_digest'}:
            raise ValueError('Invalid citation request')
        eid = payload.get('evidence_id')
        if not isinstance(eid, str) or not eid or len(eid) > 256:
            self.error_json(404, 'Evidence not found')
            return
        item = store.get(self.session(), eid)
        if item is None:
            self.error_json(404, 'Evidence not found')
            return
        if not isinstance(payload.get('quote'), str) or len(payload['quote']) > 12000:
            raise ValueError('Invalid quote')
        for name in ('claim', 'source_id', 'snapshot_digest'):
            if name in payload and (not isinstance(payload[name], str) or len(payload[name]) > 2000):
                raise ValueError('Invalid ' + name)
        for name in ('start', 'end'):
            if name in payload and (type(payload[name]) is not int or payload[name] < 0 or payload[name] > MAX_SNAPSHOT):
                raise ValueError('Invalid ' + name)
        try:
            checked = engine.check_citation(item[0], item[1], payload)
        except Exception:
            self.error_json(500, 'Citation check failed')
            return
        self.send_json(200, checked)

class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32
    connection_slots = threading.BoundedSemaphore(32)

    def __init__(self, *args, **kwargs):
        self.vault = connections.Vault()
        self.coaches = agent.Coaches()
        super().__init__(*args, **kwargs)

    def service_actions(self):
        self.vault.purge()
        with self.coaches.lock:
            self.coaches.purge()

    def server_close(self):
        self.vault.purge(all_sessions=True)
        super().server_close()

    def process_request(self, request, client_address):
        if not self.connection_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connection_slots.release()

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(5)
        return conn, addr

    def handle_error(self, request, client_address):
        pass

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('port must be between 1 and 65535')
    server = Server(('127.0.0.1', args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

if __name__ == '__main__':
    main()

"""Short-lived browser capabilities. Provider keys never enter process-wide settings."""
import os
import secrets
import threading
import time
from dataclasses import dataclass, field

TTL = 900
HEADER = 'X-ProofSearch-Connection'
PATHS = ('/v1/connection/test', '/v1/connection/connect', '/v1/connection/disconnect')


@dataclass(repr=False)
class Connection:
    key: str
    owner: object
    expires: float
    remaining: int
    active: set = field(default_factory=set)


class Vault:
    def __init__(self):
        self.lock = threading.RLock()
        self.sessions = {}
        self.probes = threading.BoundedSemaphore(3)

    def purge(self, all_sessions=False):
        with self.lock:
            for token, session in list(self.sessions.items()):
                if all_sessions or session.expires <= time.monotonic():
                    self.drop(token, session.owner)

    def drop(self, token, owner):
        with self.lock:
            session = self.sessions.get(token)
            if session and session.owner == owner:
                del self.sessions[token]
                for event in session.active:
                    event.set()

    def issue(self, key, owner, limit, previous):
        with self.lock:
            self.purge()
            self.drop(previous, owner)
            if len(self.sessions) >= 32:
                return None
            token = secrets.token_hex(32)
            self.sessions[token] = Connection(key, owner, time.monotonic()+TTL, limit)
            return token

    def begin(self, token, owner, event):
        with self.lock:
            self.purge()
            session = self.sessions.get(token)
            if not session or session.owner != owner:
                raise ValueError('Session expired. Connect Produck again.')
            if session.remaining <= 0:
                raise ValueError('Session search limit reached. Reconnect to authorize more searches.')
            if session.active:
                raise ValueError('A live search is already running for this connection.')
            session.remaining -= 1
            session.active.add(event)
            return session.key, session.remaining

    def end(self, token, event):
        with self.lock:
            if token in self.sessions:
                self.sessions[token].active.discard(event)


def handle(handler, path, body, probe):
    vault = handler.server.vault
    owner = getattr(handler, 'identity', None)
    header = handler.headers.get(HEADER, '')
    if not isinstance(body, dict) or len(handler.headers.get_all(HEADER, [])) > 1:
        raise ValueError('Invalid connection request')
    if path.endswith('/disconnect'):
        if body:
            raise ValueError('No input required for disconnect')
        vault.drop(header, owner)
        handler.send_json(200, {'connected': False})
        return
    if set(body) - {'key', 'search_limit'}:
        raise ValueError('Unknown connection field')
    key = body.get('key', os.environ.get('PRODUCK_API_KEY'))
    if (not isinstance(key, str) or not 12 <= len(key) <= 512 or not key.isascii()
            or not key.isprintable() or ' ' in key):
        raise ValueError('Enter a valid Produck key without spaces')
    limit = body.get('search_limit', 3)
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError('Choose 1 to 10 live searches')
    if not vault.probes.acquire(blocking=False):
        handler.error_json(429, 'Connection checks busy. Try again shortly.')
        return
    try:
        report = probe(key)
        routes = {name: report['routes'].get(name) is True for name in ('tavily','exa','firecrawl')}
        verified = report['verified'] is True and any(routes.values())
    except Exception:
        handler.error_json(502, 'Could not contact Produck. Check connectivity and retry.')
        return
    finally:
        vault.probes.release()
    result = dict(verified=verified, routes=routes, connected=False)
    if not verified:
        result['message'] = 'No route verified. Check the key, service access and network.'
    elif path.endswith('/connect'):
        token = vault.issue(key, owner, limit, header)
        if not token:
            handler.error_json(503, 'Connection capacity reached. Try again later.')
            return
        result.update(connected=True, token=token, expires_in=TTL, remaining=limit)
    handler.send_json(200, result)

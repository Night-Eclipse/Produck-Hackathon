"""Optional TLS gateway; keep the ordinary loopback server as the default."""
import argparse
import base64
import binascii
import hashlib
import hmac
import json
import re
import ssl
import threading
import time
from collections import OrderedDict, deque

import server

USER = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
HOST = re.compile(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def load_users(path):
    # Digest random, high-entropy tokens; this is not a password hashing scheme.
    with open(path, encoding="utf-8") as f:
        users = json.load(f, object_pairs_hook=server.strict_object)
    if not isinstance(users, dict) or not users or len(users) > 1000:
        raise ValueError("users must be a nonempty object with at most 1000 entries")
    if any(not isinstance(u, str) or not USER.fullmatch(u) or
           not isinstance(d, str) or not DIGEST.fullmatch(d) for u, d in users.items()):
        raise ValueError("invalid user or token digest")
    return users


class Gateway(server.Server):
    def __init__(self, address, host, users, tls_context, quota=60, auth_limit=10):
        if not HOST.fullmatch(host) or not 1 <= quota <= 10000 or not 1 <= auth_limit <= 1000:
            raise ValueError("invalid host or quota")
        self.tls_context = tls_context
        self.auth_limit = auth_limit
        self.auth_failures = OrderedDict()
        self.global_failures = deque()
        self.expected_host = host.lower()
        self.users = dict(users)
        self.quota = quota
        self.state_lock = threading.Lock()
        self.user_locks = {u: threading.Lock() for u in users}
        self.times = {u: deque() for u in users}
        self.sessions = {}
        super().__init__(address, Handler)

    def process_request_thread(self, request, client_address):
        # A slow peer consumes one bounded connection slot, never the accept loop.
        secured = None
        try:
            request.settimeout(3)
            secured = self.tls_context.wrap_socket(request, server_side=True,
                                                   do_handshake_on_connect=False)
            secured.do_handshake()
            secured.settimeout(5)
        except (OSError, ssl.SSLError):
            self.shutdown_request(secured if secured is not None else request)
            self.connection_slots.release()
            return
        super().process_request_thread(secured, client_address)

    def authenticate(self, address, username, token):
        # Bound both memory and the number of failures admitted in each window.
        now = time.monotonic()
        with self.state_lock:
            while self.global_failures and now - self.global_failures[0] >= 60:
                self.global_failures.popleft()
            for key in list(self.auth_failures):
                failures = self.auth_failures[key]
                while failures and now - failures[0] >= 60:
                    failures.popleft()
                if not failures:
                    del self.auth_failures[key]
            failures = self.auth_failures.get(address)
            if len(self.global_failures) >= 300 or (failures is not None and len(failures) >= self.auth_limit):
                return None
            if failures is None and len(self.auth_failures) >= 1024:
                return None
            candidate = hashlib.sha256(token.encode('utf-8')).hexdigest()
            expected = self.users.get(username, '0' * 64)
            if hmac.compare_digest(candidate, expected) and username in self.users:
                return True
            if failures is None:
                failures = self.auth_failures[address] = deque()
            failures.append(now)
            self.global_failures.append(now)
            return False


class Handler(server.Handler):
    def handle_one_request(self):
        self.identity = None
        self.user_lock = None
        try:
            super().handle_one_request()
        finally:
            if self.user_lock is not None:
                self.user_lock.release()
                self.user_lock = None

    def guard(self):
        hosts = self.headers.get_all('Host', [])
        origins = self.headers.get_all('Origin', [])
        if len(hosts) != 1 or hosts[0].lower() != self.server.expected_host:
            self.error_json(403, 'Invalid host')
            return False
        if len(origins) > 1 or (origins and origins[0].lower() != 'https://' + self.server.expected_host):
            self.error_json(403, 'Invalid origin')
            return False
        if self.command == 'POST' and not origins:
            self.error_json(403, 'Origin required')
            return False
        auth = self.headers.get_all('Authorization', [])
        username, token = '', ''
        try:
            if len(auth) == 1 and auth[0].startswith('Basic '):
                decoded = base64.b64decode(auth[0][6:], validate=True).decode('ascii')
                username, token = decoded.split(':', 1)
        except (ValueError, UnicodeError, binascii.Error):
            pass
        authenticated = self.server.authenticate(self.client_address[0], username, token)
        if authenticated is None:
            self.error_json(429, 'Authentication rate limit exceeded')
            return False
        if not authenticated:
            self.close_connection = True
            body = server.json_bytes({'error': 'Authentication required'})
            self.send_response(401)
            self.send_header('WWW-Authenticate', 'Basic realm="ProofSearch", charset="UTF-8"')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
            return False
        # Cancellation must reach an in-flight search owned by this identity.
        if self.path != '/v1/search/cancel':
            lock = self.server.user_locks[username]
            if not lock.acquire(blocking=False):
                self.error_json(429, 'User concurrency limit exceeded')
                return False
            self.user_lock = lock
        self.identity = username
        now = time.monotonic()
        with self.server.state_lock:
            times = self.server.times[username]
            while times and now - times[0] >= 60:
                times.popleft()
            if len(times) >= self.server.quota:
                allowed = False
            else:
                times.append(now)
                allowed = True
        if not allowed:
            self.error_json(429, 'User request quota exceeded')
            return False
        return True

    def session(self):
        with self.server.state_lock:
            return self.server.sessions.get(self.identity)

    def send_bytes(self, status, body, content_type, cookie=None):
        if cookie and self.identity:
            with self.server.state_lock:
                self.server.sessions[self.identity] = cookie
        super().send_bytes(status, body, content_type, cookie=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8443)
    parser.add_argument('--host', required=True, help='Expected external Host, including port if non-default')
    parser.add_argument('--cert', required=True)
    parser.add_argument('--key', required=True)
    parser.add_argument('--users', required=True, help='JSON mapping identities to SHA-256 token digests')
    parser.add_argument('--quota', type=int, default=60, help='Requests per user per minute')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('invalid port')
    try:
        users = load_users(args.users)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.cert, args.key)
        app = Gateway((args.bind, args.port), args.host, users, context, args.quota)
    except (ValueError, OSError, ssl.SSLError) as exc:
        parser.error(str(exc))
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.server_close()


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
"""Offline end-to-end checks against a disposable ProofSearch server."""
import hashlib
import http.cookiejar
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def main():
    # Reserve an ephemeral port; the CLI binds it after the reservation closes.
    # Another process could take it in between, so startup failures are explicit.
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = f'http://127.0.0.1:{port}'
    client = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )

    def request(path, data=None, headers=None):
        body = None if data is None else json.dumps(data).encode('utf-8')
        headers = dict(headers or {})
        if body is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(base + path, data=body, headers=headers)
        try:
            response = client.open(req, timeout=3)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    proc = subprocess.Popen(
        [sys.executable, '-B', 'server.py', '--port', str(port)],
        cwd=ROOT, env={'PYTHONDONTWRITEBYTECODE': '1'},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 8
        while True:
            check(proc.poll() is None, 'server exited during startup')
            try:
                status, health = request('/health')
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                if time.monotonic() >= deadline:
                    raise AssertionError('server did not become ready in time')
                time.sleep(0.05)
        check(status == 200 and health.get('live_available') is False,
              f'health should report offline availability: {status} {health}')
        status, found = request('/v1/search', {'query': 'battery cold weather runtime', 'mode': 'fixture'})
        check(status == 200 and found.get('status') == 'ok' and found.get('evidence'),
              f'default battery search failed: {status} {found}')
        check(found.get('mode') == 'fixture' and not found.get('failures'), 'unexpected fixture response')

        def verify_evidence(item):
            eid = item['id']
            status, detail = request('/v1/evidence/' + urllib.parse.quote(eid, safe=''))
            check(status == 200 and detail.get('evidence') == item, 'evidence retrieval mismatch')
            snapshot = detail['snapshot']
            start, end = item['start'], item['end']
            check(type(start) is int and type(end) is int and 0 <= start < end <= len(snapshot), 'invalid offsets')
            check(item['offset_unit'] == 'unicode_code_points' and snapshot[start:end] == item['passage'], 'span mismatch')
            check(hashlib.sha256(snapshot.encode('utf-8')).hexdigest() == item['snapshot_digest'], 'digest mismatch')
            check(item['integrity'] == 'verified' and item['quotation'] == item['support'] == 'not_checked', 'evidence labels mismatch')
            return snapshot

        for item in found['evidence']:
            verify_evidence(item)
        item = found['evidence'][0]
        citation = {'evidence_id': item['id'], 'quote': item['passage'], 'start': item['start'],
                    'end': item['end'], 'source_id': item['source_id'], 'snapshot_digest': item['snapshot_digest'],
                    'claim': 'An arbitrary claim whose support has not been assessed.'}
        status, result = request('/v1/citations/check', citation)
        check(status == 200 and (result.get('integrity'), result.get('quotation'), result.get('support')) ==
              ('verified', 'exact', 'not_checked') and isinstance(result.get('reason'), str), 'exact citation failed')
        fabricated = dict(citation, quote='A fabricated quotation that does not appear in the source.')
        status, result = request('/v1/citations/check', fabricated)
        check(status == 200 and result.get('quotation') == 'absent' and result.get('support') == 'not_checked', 'fabricated quote accepted')
        status, result = request('/v1/citations/check', dict(citation, snapshot_digest='0' * 64))
        check(status == 200 and result.get('integrity') == 'invalid', 'forged digest accepted')
        for path, payload in [('/v1/evidence/not-a-real-id', None),
                              ('/v1/citations/check', {'evidence_id': 'not-a-real-id', 'quote': 'x'})]:
            status, result = request(path, payload)
            check(status == 404 and isinstance(result.get('error'), str), 'unknown evidence must return 404')

        status, uni = request('/v1/search', {'query': 'Café Rivera address Montréal', 'mode': 'fixture', 'scenario': 'unicode'})
        check(status == 200 and uni.get('status') == 'ok' and uni.get('evidence'), 'unicode search failed')
        snapshots = [verify_evidence(entry) for entry in uni['evidence']]
        check(any(not snapshot.isascii() for snapshot in snapshots), 'unicode fixture was not exercised')

        status, offline = request('/v1/search', {'query': 'battery', 'mode': 'live', 'timeout_ms': 1000})
        check(status == 200 and offline.get('status') == 'failed' and not offline.get('evidence')
              and offline.get('failures') and offline.get('usage', {}).get('calls') == 0, 'offline live search did not fail safely')
        check(all(isinstance(f.get('url'), str) and isinstance(f.get('reason'), str) and f['reason']
                  for f in offline['failures']), 'missing per-source failure details')
        status, result = request('/health', headers={'Origin': base + '/malformed'})
        check(status == 403 and isinstance(result.get('error'), str), 'malformed origin was accepted')
        print('PASS: health, battery search, snapshot spans/digests, citations, Unicode, offline errors, origin')
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


if __name__ == '__main__':
    main()

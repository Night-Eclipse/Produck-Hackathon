"""Opt-in live rehearsal. Public prompts only. Never print provider payloads or keys."""
import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import threading

import server
from qualify_research import PROBES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', required=True, action='store_true')
    parser.add_argument('--key-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.key_file.stat().st_mode & 0o077:
        parser.error('Choose a new output file and a private key file.')
    key = args.key_file.read_text().strip()
    os.environ.pop('PRODUCK_API_KEY', None)
    if not key:
        parser.error('Empty key')
    rows = []
    with server.Server(('127.0.0.1',0),server.Handler) as app:
        threading.Thread(target=app.serve_forever,daemon=True).start()
        port = app.server_port
        token = ''
        cookie = ''
        def post(path, data, authorized=False):
            nonlocal cookie
            headers = {'Origin':f'http://127.0.0.1:{port}', 'Content-Type':'application/json'}
            if cookie:
                headers['Cookie'] = cookie
            if authorized:
                headers['X-ProofSearch-Connection'] = token
            conn = http.client.HTTPConnection('127.0.0.1',port,timeout=40)
            try:
                conn.request('POST','/v1/'+path,server.json_bytes(data),headers)
                res = conn.getresponse()
                if res.getheader('Set-Cookie'):
                    cookie = res.getheader('Set-Cookie').split(';')[0]
                raw = res.read()
                if key.encode() in raw or (token and token.encode() in raw):
                    raise RuntimeError('Credential reflection')
                if res.status != 200:
                    raise RuntimeError('Local HTTP error ' + str(res.status))
                return json.loads(raw)
            finally:
                conn.close()
        try:
            connection = post('connection/connect', {'key':key,'search_limit':6})
            token = connection.pop('token','')
            if not token:
                raise RuntimeError('No verified route')
            for route in ('tavily','exa'):
                for case, (host,query) in PROBES.items():
                    result = post('search',dict(query=query, mode='live', workflow='research',
                                  include_domains=[host],search_provider=route,max_results=3,timeout_ms=30000),True)
                    review = result['review']
                    checked = []
                    for f in review['findings']:
                        check = post('citations/check',{k:f[k] for k in ['evidence_id','start','end','quote']})
                        checked.append(check['quotation']=='exact' and check['integrity']=='verified')
                    rows.append(dict(case=case,route=route,status=result['status'],calls=result['usage']['calls'],
                        elapsed_ms=result['usage']['elapsed_ms'],primary=any(e.get('role')=='primary' for e in result['evidence']),
                        exact=sum(checked),findings=len(checked),review=review['state'],
                        next_step={k:result.get('next_step',{}).get(k) for k in ('topic','action','source')},
                        issues=[{'label':i['label'],'cited':bool(i['evidence_id'])} for i in review.get('coverage',[])],
                        trace=[{k:s[k] for k in ('phase','provider','status','elapsed_ms')} for s in result['trace']]))
                    print(case,route,result['status'],rows[-1]['primary'],sum(checked),len(checked),flush=True)
            post('connection/disconnect',{},True)
            disconnected = post('search',dict(query='Disconnected',mode='live'),True).get('connection_unavailable') is True
        finally:
            app.shutdown()
    report = dict(time=datetime.now(timezone.utc).isoformat(),routes=connection['routes'],disconnected=disconnected,
                  source_sha256={p: hashlib.sha256(Path(__file__).with_name(p).read_bytes()).hexdigest()
                                     for p in ['providers.py','connections.py','server.py','engine.py','research.py','agent.py','agent_weights.json']},
                  scope='Public documentation via browser-session API. Cost unknown. Exactness concerns wording only.',rows=rows)
    with args.output.open('x') as f:
        json.dump(report,f,indent=2)
    if (not disconnected or len(rows) != 6 or any(
            not r['primary'] or not r['findings'] or r['exact'] != r['findings'] or r['calls'] != 2
            or [s['phase'] for s in r['trace']] != ['discover', 'search', 'discover', 'extract']
            or not all(s['status'] == 'ok' for s in r['trace']) for r in rows)):
        raise SystemExit(1)

if __name__ == '__main__':
    main()

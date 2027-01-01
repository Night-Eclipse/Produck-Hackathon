"""Explicit opt-in live qualification; at most two provider attempts.

Never run as part of the offline checks. Routes are fixed; no source text or
credentials are written to the sanitized report. Provider cost is unknown.
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
import providers
import server
import engine

import argparse
parser=argparse.ArgumentParser(description='Optional live route and retrieval check; can incur provider charges.')
parser.add_argument('--key-file', type=Path, help='Optional protected key file; otherwise use PRODUCK_API_KEY')
parser.add_argument('--output', type=Path, required=True, help='Unused path for sanitized run summary')
args=parser.parse_args()
if args.output.exists(): parser.error('Choose an unused output path')
key=args.key_file.read_text().strip() if args.key_file else os.environ.get('PRODUCK_API_KEY', '')
if not key: parser.error('Supply a key securely through the environment or --key-file')
os.environ['PRODUCK_API_KEY']=key
daily = os.environ.get('PROOFSEARCH_DAILY_CALL_LIMIT', '2')
per_request = os.environ.get('PROOFSEARCH_REQUEST_CALL_LIMIT', '2')
if (not daily.isascii() or not daily.isdecimal() or len(daily) > 7
        or not 1 <= int(daily) <= 1000000 or per_request not in ('1', '2')):
    parser.error('Provider calls disabled or invalid provider limits')
# Respect the shared ledger's configured ceiling. This search can use at most two attempts.
os.environ.setdefault('PROOFSEARCH_DAILY_CALL_LIMIT', '2')
os.environ.setdefault('PROOFSEARCH_REQUEST_CALL_LIMIT', '2')
report={'recorded_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'provider_attempt_budget':min(int(daily),int(per_request)),'cost_usd':None,'public_query':'What is the Model Context Protocol (MCP)?',
        'domain':'modelcontextprotocol.io','provider_attempts':0,'workflow_replay':'not_tested'}
headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),providers._NoRedirect())
def rpc(method,params,ident):
    message={'jsonrpc':'2.0','method':method,'params':params}
    if ident is not None:message['id']=ident
    req=urllib.request.Request(providers._URL,json.dumps(message).encode(),headers)
    deadline=time.monotonic()+10
    with opener.open(req,timeout=10) as response:
        session=response.headers.get('Mcp-Session-Id')
        if session:headers['Mcp-Session-Id']=session
        obj=providers.read_rpc_response(response, ident, deadline)
        if ident is None:return None
        return obj['result']
def unwrap(result):
    if result.get('isError'):raise ValueError('tool')
    obj=result.get('structuredContent')
    if obj is None:obj=json.loads(result['content'][0]['text'])
    for _ in range(5):
        if isinstance(obj,dict) and 'result' in obj:obj=obj['result']
        else:return obj
    raise ValueError('nesting')
try:
    init=rpc('initialize',{'protocolVersion':providers._VERSION,'capabilities':{},'clientInfo':{'name':'proofsearch-read-only-qualification','version':'1'}},1)
    if init.get('protocolVersion')!=providers._VERSION:raise ValueError('protocol')
    if not isinstance(init.get('capabilities', {}).get('tools'), dict):
        raise ValueError('Missing tools capability')
    headers['MCP-Protocol-Version']=providers._VERSION
    rpc('notifications/initialized',{},None)
    listing=rpc('tools/list',{},2)
    names={tool.get('name') for tool in listing.get('tools',[])}
    report['tools']=sorted(name for name in names if name in ('search','execute'))
    if not {'search','execute'} <= names:raise ValueError('tools')
    code='async () => ({tavily: await produck.getRoute("tavily:post:/search"), exa: await produck.getRoute("exa:post:/search")})'
    routes=unwrap(rpc('tools/call',{'name':'search','arguments':{'code':code}},3))
    report['routes']={}
    for provider in ('tavily','exa'):
        route=routes[provider]
        if route.get('routeId')!=provider+':post:/search':raise ValueError('route')
        report['routes'][provider]={field:route.get(field) for field in ('routeId','method','path','auth_policy','auth_status')}
        report['routes'][provider]['schema_sha256']=hashlib.sha256(json.dumps(route.get('schema'),sort_keys=True).encode()).hexdigest()
        card=route.get('card') or {}
        report['routes'][provider]['request_fields']=sorted((card.get('requestBody') or {}).get('properties',{}))
    report['qualification']='passed'
    request=server.validate_request({'query':report['public_query'],'mode':'live','include_domains':[report['domain']], 'max_results':3,'max_pages':3,'max_output_chars':1800,'timeout_ms':15000})
    started=time.monotonic()
    sources,failures,calls,warnings=providers.live_search(request)
    report.update(provider_attempts=calls,elapsed_ms=round((time.monotonic()-started)*1000),failures=failures,warnings=warnings)
    response,snapshots=engine.search(request,sources)
    server.compact_search_response(response)
    checks=[engine.check_citation(item,snapshots[item['id']],{'evidence_id':item['id'],'quote':item['passage']}) for item in response['evidence']]
    report.update(status='passed' if checks and not failures and all(c['integrity']=='verified' and c['quotation']=='exact' for c in checks) else 'blocked',
                  evidence=len(checks),integrity_passes=sum(c['integrity']=='verified' for c in checks),exact_quote_passes=sum(c['quotation']=='exact' for c in checks),
                  input_chars=response['usage']['input_chars'],output_chars=response['usage']['output_chars'],
                  providers=sorted({s['provider'] for s in sources}),retrieval_modes=sorted({s['retrieval_mode'] for s in sources}),
                  source_hosts=[providers._safe_host(item['url']) for item in response['evidence']])
except urllib.error.HTTPError as exc:
    report.update(status='blocked',qualification='failed',reason='Hosted MCP returned HTTP '+str(exc.code))
    exc.close()
except Exception as exc:
    report.update(status='blocked',qualification='failed',reason='Qualification could not complete: '+type(exc).__name__)
encoded=json.dumps(report,indent=2).replace(key,'[REDACTED]')
args.output.parent.mkdir(parents=True, exist_ok=True)
with args.output.open('x') as destination: destination.write(encoded+'\n')
print(encoded)
raise SystemExit(0 if report.get('status') == 'passed' else 1)

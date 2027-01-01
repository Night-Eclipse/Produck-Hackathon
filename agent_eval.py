"""Evaluate frozen next-step routing on supplied documents without network calls."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

import agent
import engine
import server

ROOT = agent.ROOT
FILES = ('agent.py','agent_weights.json','train_agent.py','agent_eval.py','server.py',
         'research.py','engine.py','benchmarks/agent_train.jsonl','benchmarks/agent_blind.jsonl','benchmarks/agent_audit.jsonl','benchmarks/agent_final.jsonl')


def inventory():
    return {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in FILES}


def norm(q):
    return ' '.join(re.findall(r'\w+',q.casefold()))


def evaluate(audit=False, final=False):
    def load(name):
        return [json.loads(s) for s in (ROOT/'benchmarks'/name).read_text().splitlines() if s.strip()]
    test = load('agent_final.jsonl' if final else 'agent_audit.jsonl' if audit else 'agent_blind.jsonl')
    train = load('agent_train.jsonl')
    size = 70 if final else 42 if audit else 56
    topics = agent.TOPICS
    if (Counter((r['topic'],r['action']) for r in test) !=
            Counter({(t,a):size//14 for t in topics for a in ['inspect','request']})
            or len({r['id'] for r in test}) != size or len({norm(r['query']) for r in test}) != size):
        raise ValueError('Invalid holdout')
    overlap = {norm(r['query']) for r in train} & {norm(r['query']) for r in test}
    if final:
        overlap |= {norm(r['query']) for r in load('agent_audit.jsonl')} & {norm(r['query']) for r in test}
    if audit or final:
        overlap |= {norm(r['query']) for r in load('agent_blind.jsonl')} & {norm(r['query']) for r in test}
    if overlap:
        raise ValueError('Training questions repeated in holdout')
    rows = []
    for row in test:
        # The auditor wrote three clauses per offer. Preserve the text and
        # order in one policy sheet because local mode supports two inputs.
        documents = ['\n\n'.join(row['documents'])] if audit else row['documents']
        request = server.validate_request(dict(mode='local', query=row['query'], documents=documents))
        data,snaps = server.run_search(request)
        ctx = agent.context(data)
        data['next_step'] = agent.decide(ctx)
        server.compact_search_response(data)
        step = data.get('next_step',{})
        valid = None
        if step.get('action')=='inspect':
            ev = next(e for e in data['evidence'] if e['id']==step['evidence_id'])
            text = snaps[ev['id']]
            check = engine.check_citation(ev,text,dict(evidence_id=ev['id'],start=step['start'],end=step['end'],
                                                        quote=text[step['start']:step['end']]))
            valid = check['integrity']=='verified' and check['quotation']=='exact'
        rows.append(dict(id=row['id'],expected=row['topic'],topic=step.get('topic'),goal=row['action'],
                         action=step.get('action'),exact=valid,calls=data['usage']['calls'],
                         wire_bytes=len(server.json_bytes(data))))
    strict = lambda r: r['expected']==r['topic'] and r['goal']==r['action'] and r['exact'] is not False
    return dict(scope=f'{size} separately authored synthetic subscription questions. No correction memory. No live calls.',
                source_sha256=inventory(),count=len(rows),exact_query_overlap=0,
                topic=sum(r['expected']==r['topic'] for r in rows),action=sum(r['goal']==r['action'] for r in rows),
                joint=sum(map(strict,rows)),joint_by_topic={t:sum(strict(r) for r in rows if r['expected']==t) for t in topics},
                inspections=sum(r['action']=='inspect' for r in rows),exact=sum(r['exact'] is True for r in rows),
                inappropriate_inspections=sum(r['goal']=='request' and r['action']=='inspect' for r in rows),
                abstentions=sum(r['action']=='clarify' for r in rows),rows=rows)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    split=p.add_mutually_exclusive_group()
    split.add_argument('--audit',action='store_true')
    split.add_argument('--final',action='store_true')
    p.add_argument('--freeze',action='store_true')
    p.add_argument('--output',type=Path)
    args=p.parse_args()
    report = inventory() if args.freeze else evaluate(args.audit,args.final)
    if args.output:
        with args.output.open('x') as f:
            json.dump(report,f,indent=2)
    print(json.dumps({k:v for k,v in report.items() if k not in ('source_sha256','rows')},indent=2))
    if not args.freeze and (report['inspections']!=report['exact'] or
                             any(r['calls'] or r['wire_bytes']>10000 for r in report['rows'])):
        raise SystemExit(1)

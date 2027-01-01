"""Score the same unseen synthetic inputs on a selected release, without provider calls."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
FILES = ('engine.py', 'research.py', 'server.py', 'providers.py', 'mcp_stdio.py')
DATA = ROOT / 'benchmarks/showcase.jsonl'


def evaluate(source, studio=False, fresh=False):
    sys.path.insert(0, str(source))
    import engine
    import research
    import server
    import providers
    for module in (engine, research, server, providers):
        if Path(module.__file__).resolve().parent != source:
            raise ValueError('Mixed source roots')
    raw = (DATA.with_name('studio_fresh.jsonl') if fresh else DATA.with_name('studio.jsonl') if studio else DATA).read_bytes()
    cases = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if len(cases) != (12 if fresh else 30 if studio else 16) or len({row['id'] for row in cases}) != len(cases):
        raise ValueError('Invalid holdout inventory')
    rows = []
    for case in cases:
        request = server.validate_request(dict(query=case['query'], mode='fixture', workflow='research'))
        result, snapshots = engine.search(request, case['sources'])
        result['review'] = research.analyze(request, case['sources'], result, snapshots)
        server.compact_search_response(result)
        passages = {e['id']: e for e in result['evidence']}
        review = result['review']
        checks = [engine.check_citation(passages[f['evidence_id']], snapshots[f['evidence_id']], f)
                  for f in review['findings']]
        if not case['required_quotes'] or not all(any(q and q in s['text'] for s in case['sources'])
                                                  for q in case['required_quotes']):
            raise ValueError('Missing reference text ' + case['id'])
        missed = [q for q in case['required_quotes'] if not any(q in e['passage'] for e in passages.values())]
        rows.append(dict(id=case['id'], expected=case['expected_state'], observed=review['state'],
                         expected_minimum=case['expected_minimum'], minimum=review.get('calculation', {}).get('minimum'),
                         required=len(case['required_quotes']), missed=missed, findings=len(checks),
                         exact=sum(c['integrity']=='verified' and c['quotation']=='exact' for c in checks),
                         wire_bytes=len(server.json_bytes(result))))
    return dict(scope=f'{len(cases)} synthetic policy questions authored by a separate agent. Offline engine and review only.',
                input_sha256=hashlib.sha256(raw).hexdigest(),
                source_sha256={f:hashlib.sha256((source / f).read_bytes()).hexdigest() for f in FILES},
                cases=len(rows), states=sum(r['observed']==r['expected'] for r in rows),
                calculations=sum(r['minimum']==r['expected_minimum'] for r in rows),
                incorrect_totals=sum(r['minimum'] is not None and r['minimum']!=r['expected_minimum'] for r in rows),
                required=sum(r['required'] for r in rows), missed=sum(len(r['missed']) for r in rows),
                exact=sum(r['exact'] for r in rows), findings=sum(r['findings'] for r in rows), rows=rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--studio', action='store_true')
    group.add_argument('--fresh', action='store_true')
    args = parser.parse_args()
    report = evaluate(args.source.resolve(), args.studio, args.fresh)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if (report['incorrect_totals'] or not report['findings'] or report['exact'] != report['findings']
            or any(r['wire_bytes'] > 10000 for r in report['rows'])):
        sys.exit(1)

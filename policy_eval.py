"""Offline policy review evaluation. The cases were authored by the same team."""
from pathlib import Path
import hashlib
import json

import engine
import research
import server

ROOT = Path(__file__).resolve().parent


def evaluate(dataset='policy-review.jsonl'):
    data = (ROOT / 'benchmarks' / dataset).read_bytes()
    cases = [json.loads(line) for line in data.splitlines() if line.strip()]
    if len(cases) != {'policy-review.jsonl': 12, 'challenge.jsonl': 16, 'final-blind.jsonl': 10, 'sealed.jsonl': 15, 'fresh.jsonl': 12}[dataset] or len({case['id'] for case in cases}) != len(cases):
        raise ValueError('Unexpected case count or duplicate IDs')
    rows = []
    for case in cases:
        request = server.validate_request(dict(query=case['query'], workflow='research', mode='fixture'))
        response, snapshots = engine.search(request, case['sources'])
        response['review'] = research.analyze(request, case['sources'], response, snapshots)
        server.compact_search_response(response)
        review = response['review']
        items = {e['id']: e for e in response['evidence']}
        checks = [engine.check_citation(items[f['evidence_id']], snapshots[f['evidence_id']], f)
                  for f in review['findings']]
        exact = sum(c['integrity'] == 'verified' and c['quotation'] == 'exact' for c in checks)
        missed = [q for q in case['required_quotes'] if not any(q in e['passage'] for e in items.values())]
        rows.append(dict(id=case['id'], expected=case['expected_state'], observed=review['state'],
                         expected_minimum=case['expected_minimum'],
                         minimum=review.get('calculation', {}).get('minimum'), missed=missed,
                         required=len(case['required_quotes']), exact=exact, findings=len(checks)))
    return dict(scope='Same-team synthetic policy review, fixture retrieval only. No API requests.',
                input_sha256=hashlib.sha256(data).hexdigest(),
                source_sha256={p:hashlib.sha256((ROOT / p).read_bytes()).hexdigest()
                               for p in ['engine.py','research.py','policy_eval.py','server.py']},
                cases=len(rows), states_matched=sum(r['expected']==r['observed'] for r in rows),
                calculations_matched=sum(r['expected_minimum']==r['minimum'] for r in rows),
                quotes_required=sum(r['required'] for r in rows),
                quotes_missed=sum(len(r['missed']) for r in rows),
                findings=sum(r['findings'] for r in rows), exact=sum(r['exact'] for r in rows), rows=rows)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--fresh', action='store_true')
    options.add_argument('--sealed', action='store_true')
    options.add_argument('--blind', action='store_true')
    options.add_argument('--challenge', action='store_true')
    args = parser.parse_args()
    report = evaluate('fresh.jsonl' if args.fresh else 'sealed.jsonl' if args.sealed else 'final-blind.jsonl' if args.blind else 'challenge.jsonl' if args.challenge else 'policy-review.jsonl')
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if (not report['findings'] or report['exact'] != report['findings']
            or report['quotes_missed'] or report['states_matched'] != report['cases']
            or report['calculations_matched'] != report['cases']):
        raise SystemExit(1)

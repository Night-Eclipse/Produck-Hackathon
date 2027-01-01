"""Run a single opt-in public documentation probe. Save only operational metrics."""
import argparse
import datetime
import getpass
import hashlib
import json
import os
from pathlib import Path

import server
import engine


PROBES = {
    'github': ('docs.github.com', 'GitHub refund policy subscriptions cancellation billing refunds'),
    'slack': ('slack.com', 'Slack fair billing policy refunds credits cancellation paid plan'),
    'adobe': ('helpx.adobe.com', 'Adobe subscription cancellation refund policy annual plan monthly'),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--case', choices=PROBES, default='github')
    args = parser.parse_args()
    host, query = PROBES[args.case]
    if args.output.exists():
        parser.error('Choose an unused receipt path')
    if not os.environ.get('PRODUCK_API_KEY'):
        os.environ['PRODUCK_API_KEY'] = getpass.getpass('Produck key (hidden): ')
    request = server.validate_request(dict(mode='live', workflow='research',
        query=query,
        include_domains=[host], timeout_ms=30000, max_results=2))
    response, snapshots = server.run_search(request)
    server.compact_search_response(response)
    evidence = response['evidence']
    checks = [engine.check_citation(e, snapshots[e['id']], dict(quote=e['passage'],
              start=e['start'], end=e['end'], evidence_id=e['id'])) for e in evidence]
    verified = sum(c['integrity']=='verified' and c['quotation']=='exact' for c in checks)
    steps = response.get('trace', [])
    passed = (any(e.get('role') == 'primary' for e in evidence) and verified == len(evidence)
              and all(any(step['phase']==phase and step['status']=='ok' for step in steps)
                      for phase in ('discover','search','extract')))
    review = response['review']
    links = {e['id']: e for e in evidence}
    findings = review.get('findings', [])
    exact = sum(engine.check_citation(links[f['evidence_id']], snapshots[f['evidence_id']], f)['quotation'] == 'exact'
                for f in findings if f['evidence_id'] in links)
    passed = passed and exact == len(findings)
    receipt = dict(findings=len(findings), exact_findings=exact,
        issues=[dict(label=row['label'], cited=bool(row['evidence_id'])) for row in review.get('coverage', [])],
        analysis_sha256=hashlib.sha256(Path(__file__).with_name('research.py').read_bytes()).hexdigest(),
        utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        scope=f'One public {host} billing query. Passage integrity only.', case=args.case,
        passed=passed, status=response['status'], usage=response['usage'], trace=steps,
        evidence=len(evidence), verified=verified, review=response['review']['state'],
        errors=[f['reason'] for f in response['failures']],
        adapter_sha256=hashlib.sha256(Path(server.providers.__file__).read_bytes()).hexdigest())
    data = json.dumps(receipt, indent=2)
    if os.environ.get('PRODUCK_API_KEY','') in data:
        raise SystemExit('Refused receipt')
    with args.output.open('x') as stream:
        stream.write(data+'\n')
    print(data)
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())

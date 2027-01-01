"""Verify the internal consistency of a ProofSearch export without network access."""
import argparse
import json
from pathlib import Path

import engine


def verify(bundle):
    if not isinstance(bundle, dict) or bundle.get('format') != 'proofsearch-evidence-v1':
        raise ValueError('Unknown file format')
    records = bundle.get('records')
    if not isinstance(records, list) or not 1 <= len(records) <= 5:
        raise ValueError('Expected one to five records')
    seen = set()
    for index, record in enumerate(records, 1):
        if not isinstance(record, dict) or not isinstance(record.get('evidence'), dict):
            raise ValueError(f'Missing evidence in record {index}')
        ev, snapshot = record['evidence'], record.get('snapshot')
        if not isinstance(snapshot, str) or len(snapshot) > 100000:
            raise ValueError(f'Invalid snapshot in record {index}')
        check = engine.check_citation(ev, snapshot, {
            'evidence_id': ev.get('id'), 'quote': ev.get('passage'),
            'start': ev.get('start'), 'end': ev.get('end'),
        })
        if check['integrity'] != 'verified' or check['quotation'] != 'exact':
            raise ValueError(f'Record {index} failed integrity or quotation verification')
        if ev['id'] in seen:
            raise ValueError(f'Duplicate evidence in record {index}')
        seen.add(ev['id'])
    findings = bundle.get('findings', [])
    if not isinstance(findings, list) or len(findings) > 20:
        raise ValueError('Invalid findings list')
    for f in findings:
        if not isinstance(f, dict) or not {'quote','evidence_id','start','end'} <= f.keys():
            raise ValueError('Invalid review quote')
        row = next((r for r in records if r['evidence']['id'] == f['evidence_id']), None)
        if row is None or engine.check_citation(row['evidence'], row['snapshot'], f)['quotation'] != 'exact':
            raise ValueError('A review quote failed its evidence check')
    return len(seen)


def locate(bundle, quote):
    """First occurrence per record. Call only after verifying the bundle."""
    if not quote.strip():
        raise ValueError('Quote cannot be empty')
    for i, record in enumerate(bundle['records'], 1):
        item = record['evidence']
        position = item['passage'].find(quote)
        if position >= 0:
            start = item['start'] + position
            yield dict(record=i, evidence_id=item['id'], start=start, end=start + len(quote))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    parser.add_argument('--quote', action='append', default=[], help='Exact text to locate. Repeat for more quotes.')
    args = parser.parse_args()
    try:
        with args.file.open('rb') as stream:
            raw = stream.read(4000001)
        if len(raw) > 4000000:
            raise ValueError('File exceeds 4 MB')
        bundle = json.loads(raw.decode('utf-8'))
        count = verify(bundle)
        locations = [list(locate(bundle, quote)) for quote in args.quote]
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(1, f'Check failed. {exc}\n')
    print(f'{count}/{count} passages match their snapshots and IDs. Origin and claim support remain unverified.')

    if locations:
        print(json.dumps(locations, indent=2))
        if not all(locations):
            raise SystemExit(2)


if __name__ == '__main__':
    main()

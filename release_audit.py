"""Offline release measurements. Does not rewrite the reference cases."""
from pathlib import Path
import argparse
import json
import hashlib
import http.client
import statistics
import threading
import engine
import server
from benchmarks.run import evaluate_suite, load_jsonl

BASE = Path(__file__).resolve().parent / 'benchmarks'


def measure(name):
    path = BASE / (name + '.jsonl')
    cases = load_jsonl(path)
    data = evaluate_suite(cases, engine_module=engine)
    sys = data['systems']
    gold_floor, retained = [], []
    misses, statuses = [], []
    for row, real, full in zip(cases, sys['real_engine']['cases'], sys['full_pages']['cases'], strict=True):
        if not row['id'] == full['id'] == real['id']:
            raise ValueError('Mismatched benchmark IDs')
        if not real['status_match']:
            statuses.append(row['id'])
        if not row.get('gold'):
            continue
        if full['output_chars'] <= 0:
            raise ValueError('Invalid baseline size')
        # A passage containing the longest literal reference must be at least
        # that long. This is an optimistic bound even for multiple references.
        gold_floor.append(1 - max(map(len, row['gold'])) / full['output_chars'])
        if not real['all_gold_hit']:
            misses.append(row['id'])
        elif full['all_gold_hit']:
            retained.append(1 - real['output_chars'] / full['output_chars'])
    # Optimistic upper bound even if we could choose which 80% to retrieve.
    best = sorted(gold_floor, reverse=True)[:(4*len(gold_floor)+4)//5]
    def percent(rows):
        return round(100*statistics.median(rows), 2) if rows else None
    summary = sys['real_engine']['summary']
    return dict(sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                cases=len(cases), scored=len(gold_floor), retained=len(retained),
                median_saving_pct=percent(retained), ideal_median_pct=percent(gold_floor),
                best_at_80_pct_coverage=percent(best), missed=misses, status_disagreements=statuses,
                attacks=summary['hostile_only_flag_comparison'],
                **{k:summary[k] for k in ('recall_at_5','integrity_pass_rate','freshness_rank_1_rate','status_match_rate','total_evidence_items')})


def wire():
    with server.Server(('127.0.0.1',0), server.Handler) as srv:
        worker = threading.Thread(target=srv.serve_forever, daemon=True)
        worker.start()
        try:
            client = http.client.HTTPConnection(*srv.server_address,timeout=8)
            payload = dict(mode='fixture', query='Aurora battery '+chr(0x1f50d)*1985)
            client.request('POST','/v1/search',json.dumps(payload),{'Content-Type':'application/json'})
            response = client.getresponse()
            raw = response.read()
            client.close()
            result = json.loads(raw)
            if response.status != 200 or len(raw) > 10000:
                raise ValueError('HTTP wire budget check failed')
            if result['status'] != 'ok' or len(result['evidence']) != 3:
                raise ValueError('HTTP evidence retention check failed')
            return dict(bytes=len(raw),query_chars=len(payload['query']),echo_shortened=result.get('query_truncated',False),
                        evidence=len(result['evidence']),chars=result['usage']['output_chars'])
        finally:
            srv.shutdown()
            worker.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline', action='store_true', help='CPU-only measurements; omit the separate HTTP wire check')
    parser.add_argument('--output', type=Path, help='Optional JSON report path')
    args = parser.parse_args()
    report = {name:measure(name) for name in ('cases','holdout','longform','unseen','reviewed-v2')}
    report['engine_sha256'] = hashlib.sha256(Path(engine.__file__).read_bytes()).hexdigest()
    report['method'] = 'Visible regression suites after tuning; reviewed-v2 has separately documented annotation changes. No fresh independent blind test.'
    if not args.offline:
        report['http'] = wire()
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report,indent=2))

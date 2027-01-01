"""Build a local review ZIP from allowlisted source and verification artifacts."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='Unused local ZIP path')
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        parser.error('Choose an unused output path')
    docs = ('Dockerfile','.dockerignore','compose.yaml','docs/.nojekyll','docs/index.html',
            'docs/watch.html','docs/demo.webm','docs/demo.js','docs/demo.css','docs/commitment.json','docs/live.json',
            '.gitignore','README.md','SUBMISSION.md','CHECKLIST.md','TRAINING.md','AGENT_PROMPT.md',
            'MCP.md','DEPLOYMENT.md','FOUNDATIONS.md','requirements-training.txt','agent_weights.json')
    files = [ROOT/name for name in docs]
    files += [*ROOT.glob('*.py'), *ROOT.glob('tests/test_*.py'), ROOT/'benchmarks/__init__.py',
              ROOT/'benchmarks/run.py', *ROOT.glob('benchmarks/*.jsonl'), ROOT/'benchmarks/label-review.json']
    files += [ROOT/'static'/n for n in ('index.html','app.js','styles.css','favicon.svg')]
    files += [ROOT/'review'/n for n in ('ProofSearch-Agent.webm','battery.json','commitment.json')]
    results = ROOT/'benchmarks/results'
    files += [results/name for name in (
        'continuation/browser.json','continuation/mobile.png','continuation/desktop.png',
        'continuation/verification/verification.json','continuation/verification/audit.json',
        'continuation/verification/benchmark/report.json','continuation/verification/benchmark/report.md',
        'final/fresh-repeat.json','final/sealed-repeat.json','showcase/faults.json','showcase/revised.json',
        'studio/blind-first.json','studio/fresh-first.json','studio/stress-first.json','studio/stress-baseline.json',
        'studio/stress-revised.json','studio/matrix.json','studio/browser.json','studio/connection.png',
        'trials/github-final.json','trials/slack-final.json','trials/adobe-final.json')]
    files += [results/'continuation/verification'/(n+'.log') for n in
              ('agent','coaching','unit','policy','challenge','blind_repeat','commitment','bundle',
               'http','https','benchmark','audit','javascript')]
    files += [results/'agent'/n for n in (
        'workspace.png','coaching.png','mobile.png','browser.json','live.json','coach.json',
        'first.json','freeze.json','audit.json','audit-freeze.json','input-freeze.json',
        'regression56.json','regression42.json','final-freeze.json','final.json')]
    payloads = {}
    for path in sorted(set(files)):
        if path.is_symlink() or not path.is_file() or ROOT not in path.resolve().parents:
            raise ValueError('Missing or unsafe allowlisted path: ' + str(path.relative_to(ROOT)))
        payloads['proofsearch/' + path.relative_to(ROOT).as_posix()] = path.read_bytes()
    if payloads['proofsearch/docs/demo.webm'] != payloads['proofsearch/review/ProofSearch-Agent.webm']:
        raise ValueError('Pages video differs from submission')
    for source in ('review/commitment.json','benchmarks/results/agent/live.json'):
        if payloads['proofsearch/'+source] != payloads['proofsearch/docs/'+Path(source).name]:
            raise ValueError('Demo copy differs from ' + source)
    verification = json.loads(payloads['proofsearch/benchmarks/results/continuation/verification/verification.json'])
    if verification.get('passed') is not True:
        raise ValueError('Offline verification has not passed')
    browser = json.loads(payloads['proofsearch/benchmarks/results/continuation/browser.json'])
    if (browser.get('status') != 'passed' or browser.get('page_errors') != []
            or len(set(browser.get('checks', []))) < 29):
        raise ValueError('Showcase browser rehearsal missing or incomplete')
    def report(name):
        return json.loads(payloads['proofsearch/benchmarks/results/'+name+'.json'])
    import agent_eval
    from judge import same_predictions
    if (not report('agent/browser')['passed'] or len(report('agent/browser')['checks']) < 10
            or not report('studio/browser')['passed'] or len(report('studio/browser')['checks']) < 21):
        raise ValueError('Incomplete browser suite')
    if (not report('agent/coach')['adaptation']['passed'] or not report('studio/matrix')['passed']
            or report('studio/stress-revised')['outcome']['outcome_matches'] != 240):
        raise ValueError('Incomplete regression checks')
    if (agent_eval.inventory()!=report('agent/final-freeze') or
            not same_predictions(agent_eval.evaluate(final=True), report('agent/final'))):
        raise ValueError('Final audit cannot be reproduced')
    live=report('agent/live')
    if (not live['disconnected'] or len(live['rows'])!=6 or any(
            not row['primary'] or row['exact']!=row['findings'] or row['calls']>2 or not row['next_step']['action']
            for row in live['rows']) or any(verification['source_sha256'][k]!=v
            for k,v in live['source_sha256'].items())):
        raise ValueError('Live evidence missing or stale')
    required = {str(path.relative_to(ROOT)) for path in files
                if path.suffix in ('.py', '.jsonl') or path.parent == ROOT / 'static'
                or path in (ROOT/'benchmarks/label-review.json', ROOT/'review/battery.json',
                            ROOT/'review/commitment.json', ROOT/'agent_weights.json')}
    if required != set(verification['source_sha256']):
        raise ValueError('Package inputs differ from verified source inventory')
    for name, expected in verification['source_sha256'].items():
        data = payloads.get('proofsearch/' + name)
        if data is None or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError('Source changed after verification: ' + name)
    manifest = {'format': 'proofsearch-local-review-v1',
                'scope': 'Local judging build. Synthetic audit, no official rating. Saved workflow replay unverified.',
                'files': {name: {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                          for name, data in sorted(payloads.items())}}
    payloads['proofsearch/MANIFEST.json'] = (json.dumps(manifest, indent=2) + '\n').encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(payloads.items()):
            info = zipfile.ZipInfo(name, date_time=(2027, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    with zipfile.ZipFile(output) as archive:
        if archive.testzip() is not None:
            raise ValueError('Archive CRC check failed')
        for name, data in payloads.items():
            if archive.read(name) != data:
                raise ValueError('Archive byte comparison failed')
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix + '.sha256').write_text(digest + '  ' + output.name + '\n')
    print(json.dumps({'archive': str(output), 'entries': len(payloads), 'bytes': output.stat().st_size,
                      'sha256': digest}, indent=2))


if __name__ == '__main__':
    main()

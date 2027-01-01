"""Reproduce local offline checks and save their outcomes without live keys."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tempfile

ROOT = Path(__file__).resolve().parent


def accept_benchmark(benchmark):
    negatives = benchmark['negative_tests']
    required = {'evaluator_self_checks': 10, 'engine_citation_checks': 8}
    structural = (
        {'cases', 'holdout'} <= benchmark['splits'].keys()
        and all(negatives[name]['total'] >= count for name, count in required.items())
        and all(item['total'] > 0 and item['passed'] == item['total']
                for item in negatives.values())
    )
    for name, split in benchmark['splits'].items():
        summary = split['systems']['real_engine']['summary']
        expected = {'cases': 24, 'holdout': 12}.get(name, 1)
        structural &= (summary['total_cases'] >= expected and summary['total_evidence_items'] > 0
                       and summary['error_cases'] == 0 and summary['integrity_pass_rate'] == 1.0
                       and summary['recall_at_5'] >= 0.8 and summary['budget_compliance_rate'] == 1.0)
    return bool(structural)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out-dir', type=Path, required=True)
    args = parser.parse_args()
    output = args.out_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    environment.pop('PRODUCK_API_KEY', None)
    # Mocked provider requests must never consume the live daily allowance.
    scratch = tempfile.TemporaryDirectory()
    environment['PROOFSEARCH_BUDGET_DB'] = str(Path(scratch.name) / 'test.sqlite3')
    environment['PROOFSEARCH_REQUEST_CALL_LIMIT'] = '2'
    environment['PROOFSEARCH_DAILY_CALL_LIMIT'] = '100'
    commands = [
        ('agent', [sys.executable, 'agent_eval.py', '--final']),
        ('coaching', [sys.executable, 'coach_eval.py']),
        ('unit', [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests']),
        ('bundle', [sys.executable, 'check_bundle.py', 'review/battery.json', '--quote', '8 hours at −10 °C']),
        ('policy', [sys.executable, 'policy_eval.py']),
        ('challenge', [sys.executable, 'policy_eval.py', '--challenge']),
        ('blind_repeat', [sys.executable, 'policy_eval.py', '--blind']),
        ('commitment', [sys.executable, 'check_bundle.py', 'review/commitment.json']),
        ('http', [sys.executable, 'integration_smoke.py']),
        ('https', [sys.executable, 'https_smoke.py']),
        ('benchmark', [sys.executable, 'benchmarks/run.py', '--out-dir', str(output / 'benchmark')]),
        ('audit', [sys.executable, 'release_audit.py', '--output', str(output / 'audit.json')]),
    ]
    if shutil.which('node'):
        commands.append(('javascript', ['node', '--check', 'static/app.js']))
    checks = []
    for name, command in commands:
        started = time.monotonic()
        try:
            result = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                                    text=True, timeout=120)
            log = result.stdout + result.stderr
            passed = result.returncode == 0
        except subprocess.TimeoutExpired:
            log, passed = 'Check exceeded 120 seconds; marked failed.\n', False
        log = log.replace(str(output), '<verification>').replace(str(ROOT), '<project>')
        (output / (name + '.log')).write_text(log)
        checks.append(dict(name=name, passed=passed, seconds=round(time.monotonic() - started, 3)))
        print(('PASS' if passed else 'FAIL') + ': ' + name, flush=True)
    try:
        benchmark = json.loads((output / 'benchmark/report.json').read_text())
        structural = accept_benchmark(benchmark)
        checks.append(dict(name='benchmark_acceptance', passed=bool(structural)))
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        checks.append(dict(name='benchmark_acceptance', passed=False))
    files = [*ROOT.glob('*.py'), *ROOT.glob('tests/*.py'), ROOT / 'benchmarks/run.py', ROOT / 'benchmarks/__init__.py',
             *ROOT.glob('static/*'), *ROOT.glob('benchmarks/*.jsonl'), ROOT / 'benchmarks/label-review.json', ROOT / 'review/battery.json', ROOT / 'review/commitment.json', ROOT/'agent_weights.json']
    report = dict(recorded_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  passed=all(c['passed'] for c in checks), checks=checks,
                  live_provider_calls=0, browser='Run browser_smoke.py separately if Playwright and Chromium are installed.',
                  source_sha256={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                 for p in sorted(files) if p.is_file()})
    (output / 'verification.json').write_text(json.dumps(report, indent=2) + '\n')
    scratch.cleanup()
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

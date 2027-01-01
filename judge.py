"""Reproduce the submission checks with temporary output and no provider calls."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def check(condition, message):
    if not condition:
        raise SystemExit('FAIL ' + message)


def same_predictions(actual, archived):
    """Compare the full freeze except byte counts, which include elapsed_ms digits."""
    for report in (actual, archived):
        rows = report['rows']
        if (not rows or len(rows) != report['count'] or
                any(type(row.get('wire_bytes')) is not int or not 0 < row['wire_bytes'] <= 10000
                    or row['calls'] != 0 for row in rows)):
            return False

    def predictions(report):
        return dict(report, rows=[{k: v for k, v in row.items() if k != 'wire_bytes'}
                                  for row in report['rows']])

    return predictions(actual) == predictions(archived)


def main():
    os.environ.pop('PRODUCK_API_KEY', None)
    os.chdir(ROOT)
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory)
        os.environ['PROOFSEARCH_BUDGET_DB'] = str(output / 'test.sqlite3')
        run = subprocess.run([sys.executable, 'verify.py', '--out-dir', directory])
        report = json.loads((output / 'verification.json').read_text())
        for item in report['checks']:
            log = output / (item['name'] + '.log')
            if not item['passed'] and log.exists():
                print(log.read_text()[-3000:], file=sys.stderr)
        check(run.returncode == 0 and report['passed'], 'offline release checks')
        unit = (output / 'unit.log').read_text()
        count = re.search(r'^Ran (\d+) tests', unit, re.M)
        check(count and int(count[1]) >= 203 and unit.rstrip().endswith('OK'), 'unit coverage')
        print(f'Unit tests passed {count[1]}')
        import agent_eval
        import studio_matrix
        import studio_stress
        agent = agent_eval.evaluate(final=True)
        saved = ROOT / 'benchmarks/results/agent'
        check(agent_eval.inventory() == json.loads((saved / 'final-freeze.json').read_text()),
              'agent source or dataset changed since the freeze')
        check(same_predictions(agent, json.loads((saved / 'final.json').read_text())), 'frozen predictions changed')
        print('Frozen synthetic set, topic + action {joint}/{count}, topic {topic}/{count}, '
              'action {action}/{count}, exact inspections {exact}/{inspections}'.format(**agent))
        print(f"Internal joint score {100 * agent['joint'] / agent['count']:.2f}%")
        stress = studio_stress.run_benchmark()
        integrity = stress['integrity']
        check(stress['outcome']['outcome_matches'] == stress['case_count'] == 240
              and integrity['exact_citations'] == integrity['tamper_rejections'] == integrity['evidence'] > 0
              and integrity['valid_bundles'] == integrity['invalid_bundle_rejections'] == 240
              and not stress['validation']['mismatches']
              and stress['retrieval']['local_provider_calls'] == 0, 'stress cases')
        print(f"Stress outcomes 240/240, altered quotations rejected {integrity['tamper_rejections']}")
        matrix = studio_matrix.run()
        check(matrix['passed'] and matrix['totals']['cases'] == 1600, 'pricing matrix')
        print('Pricing templates 1600/1600')
        print('PASS offline judging checks. No live calls. Browser and live receipts are separate.')


if __name__ == '__main__':
    main()

"""Render a local, read-only comparison of three archived Produck receipts."""
from html import escape
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def render():
    cards = []
    for name, title in [('github','GitHub'), ('slack','Slack'), ('adobe','Adobe')]:
        receipt = json.loads((ROOT / f'benchmarks/results/trials/{name}-final.json').read_text())
        trace = receipt['trace']
        if (receipt['case'] != name or receipt['passed'] is not True or
                [step['phase'] for step in trace] != ['discover', 'search', 'discover', 'extract']
                or any(step['status'] != 'ok' for step in trace)):
            raise ValueError('Archived trial changed')
        missing = ', '.join(escape(i['label']) for i in receipt['issues'] if not i['cited'])
        phases = ''.join(f'<li>{escape(step["provider"].title())} · {escape(step["phase"])} <b>{step["elapsed_ms"] / 1000:.2f}s</b></li>'
                         for step in trace)
        cards.append(f"""<article>
            <h4>{title} <span>{receipt['usage']['elapsed_ms'] / 1000:.2f}s</span></h4>
            <ol>{phases}</ol>
            <p>{receipt['exact_findings']}/{receipt['findings']} exact findings · {receipt['usage']['calls']} calls</p>
            <p>Missing wording · {missing or 'None'}</p>
          </article>""")
    return '\n          '.join(cards)


if __name__ == '__main__':
    print(render())


def fault_options():
    """Build options from the exact rows enforced in test_fault_campaign."""
    labels = {
        'happy_path': ('Tavily → Firecrawl', 'The selected search URL yielded a primary page. Review its conditions.'),
        'exa_first': ('Exa → Firecrawl', 'Starting with Exa left one attempt for primary extraction.'),
        'auth_failure': ('Missing key', 'Configuration blocked the request before any paid operation.'),
        'http_401': ('Authentication rejected', 'The rejected request was counted. No automatic retry.'),
        'fallback_502': ('Tavily outage → Exa', 'Exa found a snippet. Both attempts were spent, so extraction was skipped and the decision withheld.'),
        'malformed': ('Invalid provider response', 'A malformed result could not be used as evidence.'),
        'partial_extraction': ('Incomplete extraction', 'A partial page was rejected as primary evidence.'),
        'wrong_search_host': ('Off-site search result', 'The result was outside the requested hostname. Extraction stopped.'),
        'wrong_extract_host': ('Off-site extraction', 'The extracted page reported a different host. Only discovery evidence remains.'),
        'deadline': ('Deadline reached', 'The deadline passed before execution.'),
        'cancelled': ('Search cancelled', 'The user cancelled before execution.'),
        'budget_disabled': ('Daily limit of zero', 'The ledger prevented any provider execution.'),
    }
    rows = json.loads((ROOT / 'benchmarks/results/showcase/faults.json').read_text())['cases']
    options = []
    for row in rows:
        name = row['case']
        title, outcome = labels[name]
        if row['ledger_count'] != row['calls'] or row['overshoot']:
            raise ValueError('Ledger mismatch')
        decision = row['review_state'].replace('_', ' ')
        status = f"{row['calls']}/2 attempts · {row['status']} · {decision}"
        selected = ' selected' if name == 'fallback_502' else ''
        options.append(f'<option value="{escape(name)}" data-status="{escape(status)}" data-detail="{escape(outcome)}"{selected}>{escape(title)}</option>')
    return '\n'.join(options)

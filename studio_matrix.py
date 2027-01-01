"""Controlled perturbations of billing wording and omitted conditions, offline."""
from decimal import Decimal
from itertools import product
import json
import server
import engine

# The expected amount is derived from the typed offer, before parsing.
PRICES = ('9', '12.50', '19.99', '101', '250.25')
MONTHS = (2, 4, 6, 12, 24)
TEMPLATES = (
    'The plan costs ${price} per month with a {months}-month binding commitment.',
    'The monthly price is ${price} under a {months}-month agreement.',
    'The plan costs ${price} monthly for a {months} month minimum term.',
    'The service costs ${price}/month with a {months}-month contract.'
)
CONDITIONS = (
    '',
    'You can cancel at any time without a penalty.',
    'An additional fee may apply.',
    'The account includes a free trial.',
    'A mandatory surcharge applies to each payment.',
    'The price varies by country.',
    'The price is per active user.',
    'The final rate is subject to a discount.',
    'An alternative rate of $999 per month may apply.',
    'An additional seat is billed separately.',
    'VAT is charged separately.',
    'The contract is non-binding.',
    'The plan is month-to-month.',
    'The initial payment is waived for students.',
    'A one-time setup fee applies.',
    'The annual subscription is billed in CAD.',
)


def run():
    totals = dict(cases=0, positives=0, correct_estimates=0, exclusions=0, withheld=0,
                  exact=0, evidence=0, bounded=0, calls=0)
    failures = []
    for i, (price, months, template, condition) in enumerate(product(PRICES, MONTHS, TEMPLATES, CONDITIONS)):
        offer = template.format(price=price, months=months)
        # A short result list can omit later fine print. Rules must still
        # apply to the entire snapshot before any total is displayed.
        request = server.validate_request(dict(query='What is the monthly price and minimum term?',
            mode='local', workflow='research', max_results=1, documents=[offer+'\n\n'+condition]))
        result, snapshots = server.run_search(request)
        server.compact_search_response(result)
        calc = result.get('review', {}).get('calculation')
        totals['cases'] += 1
        totals['calls'] += result['usage']['calls']
        totals['bounded'] += int(len(server.json_bytes(result)) <= server.MAX_SEARCH_BYTES)
        totals['evidence'] += len(result['evidence'])
        for item in result['evidence']:
            c = engine.check_citation(item,snapshots[item['id']],dict(evidence_id=item['id'],quote=item['passage']))
            totals['exact'] += int(c['integrity']=='verified' and c['quotation']=='exact')
        if condition:
            ok = calc is None
            totals['exclusions'] += 1
            totals['withheld'] += int(ok)
        else:
            ok = calc == dict(monthly='$'+price, months=months,minimum=f'${Decimal(price)*months:,.2f}')
            totals['positives'] += 1
            totals['correct_estimates'] += int(ok)
        if not ok or result['status']=='failed' or not result['evidence']:
            failures.append(i)
    passed = (not failures and totals['calls']==0 and totals['bounded']==totals['cases']
              and totals['exact']==totals['evidence']==totals['cases'])
    return dict(passed=passed, totals=totals, failed_indices=failures,
                scope='5 prices x 5 terms x 4 phrasings x 16 conditions. Template regression coverage only.')


if __name__=='__main__':
    report = run()
    print(json.dumps(report,indent=2))
    raise SystemExit(0 if report['passed'] else 1)

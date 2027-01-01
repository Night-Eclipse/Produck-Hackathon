"""Deterministic review preparation for pricing and cancellation questions.

This module checks citation integrity and surfaces relevant terms. It does not
judge legal meaning or claim that a passage supports a user's conclusion.
"""
import json
import re
from decimal import Decimal

import engine


_PRICE = re.compile(r'(?i)(?<![\w.,])(?:USD\s*|\$\s*)(\d{1,8}(?:\.\d{1,2})?)(?![\d,]|\.\d)')
_RATE = re.compile(r'(?i)^\s*(?:monthly\b|(?:/\s*|per\s+|a\s+|each\s+)(?:month|mo)\b)')
_PREFIX_RATE = re.compile(r'(?i)\bmonthly (?:membership(?: rate)?|package|charge|fee|rate|price|cost)(?: for [^$€£.!?]{1,90}?)?\s*(?:is|will be|of|:|=)\s*$')
_WORD_MONTHS = 'one two three four five six seven eight nine ten eleven twelve'.split()
_SPELLED_TERM = re.compile(r'(?i)\b(' + '|'.join(_WORD_MONTHS) + r')[- ]month (?:binding )?(?:term|commitment|contract|agreement)\b')
_TERM = re.compile(r'(?i)\b(?:fixed for the full term|binding commitment|minimum commitment|commitment of|'
                   r'\d+[- ]month (?:(?:initial|binding|minimum) )?(?:commitment|contract|term|agreement)|annual commitment|'
                   r'commits? (?:the )?(?:customer|subscriber|user) for \d+ months?|required contract length|locked[- ]in|lock[- ]in|minimum term|term of \d+ months?)\b|' + _SPELLED_TERM.pattern[4:])
_MONTHS = re.compile(r'(?i)\b(\d{1,4})[ -]+months?\b')
_CONDITION = re.compile(r'(?i)\b(?:unless|except\w*|only if|provided that|subject to|waiv\w*|'
                        r'(?:sign[- ]?up|enroll|register) by|prepay|first[- ]time|add[- ]on|surcharges?|additional lines?|enrollment charge|introductory|available only|first month free|forfeit\w*|leaving|discretion|discretionary|case[- ]by[- ]case|prohibited|named (?:person|user)|suspension|may be blocked|varies by|cancel\w*|terminat\w*|notice|deadline|opt out|discontinue|money back|reimburs\w*|credits?|non[- ]?refundable|(?:early )?(?:exit|termination|cancellation) charges?|early exit|one-time|recurring|currency|remaining monthly charges|fees?|penalt\w*|refund\w*|renew\w*)\b')
_UNKNOWN = re.compile(r'(?i)\b(?:(?:does|do) not (?:state|specify|list|disclose)|not (?:specified|available|disclosed)|unknown|unavailable|not provided|not stated|not listed|not mentioned|not published|silent on|no information|not addressed|not covered|no details|not defined)\b')
_AMBIGUOUS = re.compile(r'(?i)\b(?:unless|except\w*|only if|provided that|up to|not|no|'
                        r'waiv\w*|discount\w*|introductory|trial|promotion\w*|first|free|from|may vary|per (?:active )?(?:user|seat)|plus (?:tax|fees?|charges?|additional)|credit\w*|CAD|AUD|NZD|SGD|HKD|EUR|GBP|Canadian|Australian|approximately|starting|upfront|prorat\w*)\b')


def _findings(response, snapshots):
    for item in response.get('evidence', []):
        eid = item.get('id')
        snapshot = snapshots.get(eid)
        if item.get('span_clipped') or not isinstance(snapshot, str):
            continue
        passage = item.get('passage')
        check = engine.check_citation(item, snapshot, dict(evidence_id=eid, quote=passage))
        if check['integrity'] != 'verified' or check['quotation'] != 'exact':
            continue
        for a, b, _, _ in engine._blocks(passage):
            quote = passage[a:b]
            if engine._HOSTILE.search(quote):
                continue
            kinds = [('price', _PRICE), ('commitment', _TERM),
                     ('billing', re.compile(r'(?i)[€£¥]\s*\d|per (?:active )?(?:seat|user)|billed annually')),
                     ('condition', _CONDITION), ('duration', _MONTHS)]
            if _UNKNOWN.search(quote) and not any(pattern.search(quote) for _, pattern in kinds):
                kinds.append(('missing information', _UNKNOWN))
            for kind, pattern in kinds:
                if kind == 'duration' and _TERM.search(quote):
                    continue
                if pattern.search(quote):
                    yield dict(kind=kind, evidence_id=eid, quote=quote,
                               start=item['start'] + a, end=item['start'] + b)


_ISSUES = [
    ('Monthly price', re.compile(r'(?i)monthly|per month|\$'),
     re.compile(r'(?i)(?:[$€£¥]|USD\s*)\s*\d+(?:\.\d+)?\s*(?:per (?:active )?(?:seat|user) )?(?:(?:per|a|each|/)\s*)?month(?:ly)?\b')),
    ('Recurring rate', re.compile(r'(?i)recurring'), re.compile(r'(?i)(?:[$€£¥]|USD)\s*\d+[^.]{0,40}(?:per month|monthly|per year|annually)')),
    ('Annual price', re.compile(r'(?i)annual|per year'), re.compile(r'(?i)(?:[$€£¥]|USD\s*)\s*\d+(?:\.\d+)?\s*(?:per year|annually|/year)')),
    ('Minimum term', re.compile(r'(?i)\bterms?\b|commitment|cancel|contract|minimum|lock(?:ed)?[- ]in'), _TERM),
    ('Cancellation', re.compile(r'(?i)cancel|terminat|leave|exit|quit|opt out|discontinue'),
     re.compile(r'(?i)\b(?:cancel\w*|terminat\w*|early exit|leave|leaving|opt out|discontinue)\b')),
    ('Refund', re.compile(r'(?i)refund|money back|reimburs'), re.compile(r'(?i)refund\w*|money back|reimburs\w*')),
    ('Fees', re.compile(r'(?i)(?<!recurring )\bfees?\b|penalt|(?:exit|termination|cancellation) charge'), re.compile(r'(?i)\b(?:enrollment charge|surcharges?|fees?|penalt\w*|(?:termination|(?:early )?exit|cancellation) charges?|charge (?:equal|is waived)|payment of the remaining|remaining monthly charges|remaining payments)\b')),
    ('Renewal', re.compile(r'(?i)renew|notice|deadline'), re.compile(r'(?i)\b(?:renew\w*|notice|deadline|\d+ days before the next billing date|auto[- ]?renew\w*)\b')),
    ('Exceptions', re.compile(r'(?i)except|waiv|unless|exempt'),
     re.compile(r'(?i)\b(?:unless|except\w*|waiv\w*|exempt\w*|provided that|only if)\b')),
]


def _operator_action(quote):
    """A service shutdown right is not evidence for customer cancellation."""
    return bool(re.search(
        r'(?i)\b(?:we|the provider|the company|the service provider)\s+'
        r'(?:may|can|reserves? (?:the |our )?right to|has the right to)\b'
        r'[^.!?]{0,100}\b(?:discontinue|terminat\w*|cancel\w*|suspend)\b', quote)
        and not re.search(r'(?i)\b(?:you|customers?|subscribers?) (?:can|may|must) (?:cancel|terminate)', quote))


def coverage(query, findings):
    rows = []
    for label, requested, pattern in _ISSUES:
        if label in ('Recurring rate', 'Renewal') and not requested.search(query):
            continue
        if (label == 'Fees' and re.search(r'(?i)monthly fees?\b', query)
                and not requested.search(re.sub(r'(?i)monthly fees?\b', '', query))
                and any(i['label'] == 'Monthly price' and i['evidence_id'] for i in rows)):
            continue
        ordered = findings
        if label == 'Cancellation':
            ordered = sorted((f for f in findings if not _operator_action(f['quote'])), key=lambda f: not re.search(r'(?i)can (?:be )?cancel|may cancel|must cancel|early cancellation|termination', f['quote']))
        hit = next((f for f in ordered if (pattern.search(f['quote']) or
                    (label == 'Monthly price' and any(_PREFIX_RATE.search(f['quote'][:m.start()])
                                                      for m in _PRICE.finditer(f['quote']))))
                    and not _UNKNOWN.search(f['quote'])
                    and not re.search(r'(?i)\b(?:contact|ask|inquire|call support)\b', f['quote'])), None)
        if hit or requested.search(query):
            rows.append(dict(label=label, evidence_id=hit['evidence_id'] if hit else None,
                             start=hit['start'] if hit else None))
    return rows


# These statements describe a later renewal or expressly rule out
# adjustments. Strip only complete clauses for the initial-term cost guard.
_LATER = re.compile(
    r"(?i)\b(?:after (?:the )?(?:initial|first) (?:term|period),? (?:it |the plan )?renews month[- ]to[- ]month unless cancel(?:l)?ed(?: with \d+ days['’]? notice)?"
    r"|after (?:that|the initial) term,? (?:it |the plan )?renews (?:monthly|for one month at a time) unless cancel(?:l)?ed(?: with \d+ days['’]? notice)?"
    r"|no discounts, add[- ]on charges, or early termination option"
    r"|the (?:agreement|plan) renews monthly afterward unless you give \d+ days['’]? notice"
    r"|(?:there are )?no (?:promotional )?discounts(?:, setup fees,)? (?:or|and) (?:early[- ]exit )?exceptions(?: apply| for this offer)?)(?=[.!?]|$)")
_BOUND = re.compile(r'(?i)^\s*(?:with|for|under|on)\s+(?:(?:a|an|the|binding|minimum|fixed)\s+)*(?:\d+|' +
                    '|'.join(_WORD_MONTHS) + r')[- ]months?\b')


def analyze(request, sources, response, snapshots):
    """Surface exact terms for human review. Do not infer permission to act."""
    findings = list(_findings(response, snapshots))
    # Avoid spending a constrained response budget on repeated copies of a
    # sentence. Prefer price and term tags, preserving each distinct citation.
    unique = {}
    for f in findings:
        key = (f['evidence_id'], f['start'], f['end'])
        tag = f['kind'] if f['kind'] in ('price', 'commitment') else 'other'
        if (tag == 'other' and (key, 'commitment') in unique
                and not re.search(r'(?i)cancel|terminat|refund|fee|penalty', f['quote'])):
            continue
        unique.setdefault((key, tag), f)
    findings = list(unique.values())
    passages = {f['quote'] for f in findings}
    rates, yearly, terms, illustrations = set(), set(), set(), []
    # An explicitly excluded tier or add-on is context, not a second base price.
    excluded = re.compile(r'(?i)\boptional\b.*\badditional\b|\b(?:separate|optional)\b.*\b(?:not included|not part|optional)\b')
    base = {q for q in passages if not excluded.search(q)}
    eligible = {e['id'] for e in response['evidence'] if e.get('role') != 'discovery'}
    primary_quotes = {f['quote'] for f in findings if f['evidence_id'] in eligible}
    # Attach a fixed-rate qualifier only to the adjacent price in the
    # same document. Never combine unrelated sources into a minimum.
    fixed_quotes = set()
    for f in findings:
        if f['evidence_id'] in eligible and re.search(r'(?i)\bfixed for the full term\b', f['quote']):
            previous = snapshots[f['evidence_id']][:f['start']].rstrip()
            fixed_quotes.update(q for q in primary_quotes if previous.endswith(q))
    for quote in sorted(base):
        amounts = list(_PRICE.finditer(quote))
        monthly = [m for m in amounts if _RATE.match(quote[m.end():])
                   or _PREFIX_RATE.search(quote[:m.start()])]
        rates.update(Decimal(m[1]) for m in monthly)
        for m in amounts:
            if re.match(r'(?i)^\s*(?:annually|yearly|(?:/|per |each |a )year)\b', quote[m.end():]):
                yearly.add(Decimal(m[1]))
        # A monthly *promotion* for N months is not a binding term.
        duration_offer = bool(re.search(r'(?i)\bper month for \d+ months\b', quote)
                              and (quote in fixed_quotes or re.search(r'(?i)\brequires? (?:USD\s*|\$)', quote)))
        if _TERM.search(quote) or duration_offer:
            durations = [int(m[1]) for m in _MONTHS.finditer(quote)]
            durations.extend(1 + _WORD_MONTHS.index(m[1].lower()) for m in _SPELLED_TERM.finditer(quote))
            terms.update(durations)
            if (len(durations) == len(amounts) == len(monthly) == 1
                    and _BOUND.match(_RATE.sub('', quote[monthly[0].end():], count=1))
                    and quote in primary_quotes and 0 < durations[0] <= 1200 and not _AMBIGUOUS.search(quote)):
                amount = Decimal(monthly[0][1])
                illustrations.append(dict(monthly='$' + monthly[0][1], months=durations[0],
                                          minimum=f'${amount * durations[0]:,.2f}'))
    wants_cancel = re.search(r'(?i)cancel|leave|exit|quit|terminat|opt out|discontinue', request.get('query', ''))
    scoped = bool(terms) or any(_CONDITION.search(q) or _TERM.search(q) for q in base)
    gap = any(_UNKNOWN.search(q) for q in passages)
    unrestricted = any(re.search(r'(?i)\bon a rolling basis\b', q) for q in passages) or any(re.search(r'(?i)\bno (?:separate )?(?:minimum )?(?:commitment|term|required contract length)\b', q) for q in passages)
    restricted = re.compile(r'(?i)\b(?:unless|except\w*|fees?|penalt\w*|subject to|provided that|only if|non[- ]?refundable|notice|must|only after|at least|not refund\w*|waiv\w*|before|remaining charges)\b')
    exception = any(restricted.search(re.sub(
        r'(?i)\b(?:no\s+|without (?:a |an )?)(?:early )?(?:enrollment |cancellation |termination |exit )?(?:fee|penalty|charge)\b', '', q))
                    for q in base)
    clear_exit = any(re.search(r'(?i)\b(?:(?:may|can) (?:be )?(?:cancel\w*|terminate|opt out)|cancel (?:at any time|anytime)|no (?:cancellation|exit) (?:fees?|penalt\w*))\b', q) for q in base)
    if not terms and not exception and (unrestricted or clear_exit):
        scoped = False
    if (unrestricted and not terms and not wants_cancel and not re.search(r'(?i)renew|refund|notice|deadline', request.get('query', ''))
            and all(not restricted.search(q) or re.search(r'(?i)renew\w*.*unless cancel', q) for q in base)):
        scoped = False
    one_time = any(re.search(r'(?i)one[- ]time|setup charge|activation fee', q) for q in base)
    if one_time:
        scoped = True
    if clear_exit and any(re.search(r'(?i)\b(?:but|however|unless|only|must|no refunds?|non[- ]?refundable|cannot|not (?:eligible|entitled))\b', q) for q in base):
        scoped = True
    # Two prices can describe sequential phases of the same plan.
    phased = len(rates) == 2 and any(
        re.search(r'(?i)first \d+ months?.{0,100}(?:after (?:that|this)|then|thereafter).{0,60}\$', item['passage'])
        for item in response['evidence'])
    # Distinguish two explicitly named rates under different eligibility
    # conditions from competing prices for the same product.
    tier_pattern = re.compile(r'(?i)\b(standard|basic|family|individual|student|business|premium|enterprise) (?:pass|rate|tier|plan|membership)\b')
    tiers = {}
    for q in base:
        for amount in _PRICE.finditer(q):
            if _RATE.match(q[amount.end():]):
                tier = tier_pattern.search(q[:amount.start()])
                tiers.setdefault(Decimal(amount[1]), set()).add(tier[1].lower() if tier else None)
    tiered = (len(rates) == len(tiers) == 2 and all(len(t) == 1 and None not in t for t in tiers.values())
              and len(set.union(*tiers.values())) == 2
              and any(re.search(r'(?i)\b(?:when|eligible|only for|otherwise)\b', q) for q in base))
    if len(rates) == 2:
        # Only count an explicit qualifier alongside an alternative rate.
        tiered |= (any(re.search(r'(?i)\bstudent (?:members|subscribers).+verif',q) and _PRICE.search(q) for q in base)
                   and any(re.search(r'(?i)\bstandard (?:is|rate)',q) and _PRICE.search(q) for q in base))
        tiered |= any(re.search(r'(?i)\b(?:must also purchase|requires?).*\badd[- ]on\b|\badditional line adds\b|\bmonthly (?:\w+ )?surcharge\b',q)
                      and _PRICE.search(q) for q in base)
        phased |= any(re.search(r'(?i)\bfirst (?:\d+|[a-z]+) months?,? then .+thereafter', q) for q in base)
    # Accept an explicit sequential rate change only when the start
    # month immediately follows the stated promotional duration.
    if len(rates) == 2:
        for item in response['evidence']:
            window = snapshots.get(item['id'], '')
            sequence = re.search(r'(?i)\bfirst (\d{1,4}) months?[^.]{0,90}\.\s*starting in month (\d{1,4}),', window)
            if sequence and int(sequence[2]) == int(sequence[1]) + 1:
                nearby = window[max(0,sequence.start()-80):sequence.end()+80]
                quoted = {Decimal(m[1]) for m in _PRICE.finditer(nearby) if _RATE.match(nearby[m.end():])}
                if quoted == rates and not engine._HOSTILE.search(nearby):
                    phased = True
                    break
    alternatives = len(rates) == len(terms) == 2 and any(
        re.search(r'(?i)\bmonth term,? or .+month term\b', q) and len(_PRICE.findall(q)) == 2 for q in base)
    if phased or tiered or alternatives:
        scoped = True
    anytime = any(re.search(r'(?i)(?:terminat\w*|cancel\w*) at any time', q) for q in base)
    renewal_only = any(re.search(r'(?i)(?:terminat\w*|cancel\w*) only at renewal', q) for q in base)
    mixed_terms = (unrestricted and bool(terms)) or (anytime and renewal_only)
    if (len(rates) > 1 and not (phased or tiered or alternatives)) or len(yearly) > 1 or (len(terms) > 1 and not alternatives) or mixed_terms:
        state, summary = 'conflict', 'Compare dates, plan names and discounts. Different figures may apply to different periods.'
    elif not findings or (gap and not one_time and not any(
            re.search(r'(?i)not refund|non[- ]refundable|must pay|fee applies', q)
            and not _UNKNOWN.search(q) for q in base)) or (wants_cancel and not scoped and not unrestricted and not clear_exit):
        state, summary = 'insufficient', 'The returned passages do not establish the applicable terms. Check the full policy before acting.'
    elif scoped:
        state, summary = 'review_required', 'Check the commitment, cancellation terms and any exceptions before relying on the advertised price.'
    else:
        state, summary = 'evidence_found', 'Relevant wording found. Check which plan and time period it covers.'
    query = request.get('query', '')
    issues = coverage(query, findings)
    if re.search(r'(?i)\bprepaid (?:fees?|charges?|payments?)\b', query):
        # A prepaid-fee question is resolved by specific refund wording.
        refund = next((f for f in findings if re.search(
            r'(?i)\bprepaid\b.*\b(?:refund\w*|non[- ]?refundable|reimburs\w*)\b', f['quote'])
                       and not _UNKNOWN.search(f['quote'])), None)
        if refund:
            for row in issues:
                if row['label'] == 'Fees' and not row['evidence_id']:
                    row.update(evidence_id=refund['evidence_id'], start=refund['start'])
    if (state != 'conflict' and wants_cancel and any(_operator_action(q) for q in base)
            and not any(i['label'] == 'Cancellation' and i['evidence_id'] for i in issues)):
        state, summary = 'insufficient', 'The provider’s right to end service does not establish customer cancellation terms.'
    if state != 'conflict' and any(row['label'] in ('Refund', 'Fees', 'Exceptions', 'Renewal') and not row['evidence_id']
                                   for row in issues):
        state, summary = 'insufficient', 'At least one requested condition has no cited wording. Check the full policy.'
    if state != 'conflict' and re.search(r'(?i)\b(?:price|cost|rate|how much|monthly fee)\b', query) and not any(
            re.search(r'(?i)(?:[$£¥€]|USD|EUR|GBP)\s*\d|\b(?:free|no charge)\b', q) for q in base):
        state, summary = 'insufficient', 'The passages do not identify a price. Check billing details before estimating costs.'
    if state == 'evidence_found' and not any(row['evidence_id'] for row in issues) and issues:
        state, summary = 'insufficient', 'No cited wording for the requested issues. Check the full terms.'
    # A starting rate is inadequate when the user asks for an inclusive price.
    if (state != 'conflict' and re.search(r'(?i)includ(?:e|ing)|total|all[- ]in', query)
            and any(re.search(r'(?i)starts? at|starting at|calculated based on|depends on usage', q) for q in base)):
        state, summary = 'insufficient', 'The base rate does not determine the total. Request an itemized quote.'
    if state != 'conflict' and any(re.search(
            r'(?i)\branges? from\b|\b(?:pricing|amount|price) (?:depends on|varies by)\b', q) for q in base):
        state, summary = 'insufficient', 'The rate depends on information missing from the question. Request a specific quote.'
    open_topics = [i['label'].lower() for i in issues if not i['evidence_id']]
    if state == 'review_required' and open_topics:
        summary = 'Check the cited conditions. Still missing ' + ', '.join(open_topics) + '.'
    elif state == 'review_required' and tiered:
        summary = 'Compare the eligibility terms for the different plans before choosing a rate.'
    elif state == 'review_required' and wants_cancel:
        summary = 'Check when cancellation takes effect and whether the remaining payments are due.'
    elif state == 'insufficient' and open_topics:
        summary = 'Ask the provider to confirm ' + ', '.join(open_topics) + ' for this plan.'
    result = dict(state=state, summary=summary, findings=findings, coverage=issues)
    # A matching sentence alone cannot rule out exceptions omitted by ranking.
    # Check all eligible snapshots, even when max_results is one.
    caveat = re.compile(r'(?i)\b(?:per (?:active )?(?:seat|user|member)|currency|waiv\w*|unless|except\w*|if|otherwise|discount\w*|promotional|introductory|subject to|tiered|free trial|varies|without (?:a )?fee)\b')
    variable = re.compile(r'(?i)\b(?:add[- ]on|prepay|first[- ]time|surcharge\w*|additional (?:seat|line)|tax may apply|per (?:licensed |additional )?(?:person|license|device|account|agent)|each (?:seat|user)|trial|per[- ]seat|per[- ]user|additional (?:fee|charge)|one[- ]time|setup fee|starting at|(?:first|next) \d+ months?|price (?:changes|increases)|different (?:price|rate)|plus tax|VAT)\b')
    # A stated billing period alone cannot establish a minimum spend when
    # the text grants a cost-free exit or supplies a separate termination rate.
    flexible = re.compile(r'(?i)\b(?:at any time|anytime|at will|without (?:a |an )?(?:early )?(?:(?:exit|termination|cancellation) )?(?:charge|penalty|fee)|no (?:early )?(?:(?:exit|termination|cancellation) )?(?:charge|fee|penalty)|no (?:minimum )?(?:term|commitment)|month[- ]to[- ]month|cancel freely|pro[- ]?rated|non[- ]binding)\b')
    ambiguous = False
    for source in sources:
        raw = _LATER.sub('', str(source.get('text') or ''))
        # Unsupported number formats or mixed currencies can hide a second rate.
        if re.search(r'(?i)(?:[$£€¥]\s*\d{1,3},\d{3}|[£€¥]\s*\d|\b(?:EUR|GBP|AUD|CAD|NZD)\b|\bplus\s+\$)', raw):
            ambiguous = True
            break
        if (flexible.search(raw) or caveat.search(raw) or variable.search(raw) or source.get('truncated')
                or engine._HOSTILE.search(raw)):
            ambiguous = True
            break
        # A low result cap should never conceal another price or commitment.
        all_rates = {Decimal(m[1]) for m in _PRICE.finditer(raw) if _RATE.match(raw[m.end():m.end()+32])}
        if any(_PREFIX_RATE.search(raw[max(0,m.start()-150):m.start()]) and Decimal(m[1]) not in rates
               for m in _PRICE.finditer(raw)):
            ambiguous = True
            break
        if all_rates - rates or any(int(m[1]) not in terms for m in _MONTHS.finditer(raw)
                                    if _TERM.search(raw[m.start():m.end()+28])):
            ambiguous = True
            break
    if (state == 'review_required' and not ambiguous and not one_time and not gap and len(illustrations) == 1 and response.get('status') == 'ok'
            and not any(_AMBIGUOUS.search(_LATER.sub('', q)) for q in passages)
            and not any(item.get('flags') or item.get('truncated') for item in response['evidence'])):
        result['calculation'] = illustrations[0]
        if (fixed_quotes and re.search(r'(?i)\btotal\b', query) and not wants_cancel
                and not any(_CONDITION.search(_LATER.sub('', q)) for q in base)):
            result.update(state='evidence_found', summary='The cited fixed rate covers the requested period. The estimate includes base payments only.')
    # A sentence can have multiple tags. On a tight budget preserve distinct
    # quotes and checklist links before dropping evidence or changing state.
    if len(json.dumps(result, ensure_ascii=False).encode()) > 1800:
        seen = set()
        compact = []
        for f in findings:
            key = (f['evidence_id'], f['start'], f['end'])
            if key not in seen:
                seen.add(key)
                compact.append(f)
        findings[:] = compact
    if len(json.dumps(result, ensure_ascii=False).encode()) > 1800:
        result.pop('calculation', None)
        result.update(state='insufficient', summary='More conditions were found than fit this review. Inspect the full sources.')
        while findings and len(json.dumps(result, ensure_ascii=False).encode()) > 1800:
            findings.pop()
            result['coverage'] = coverage(query, findings)
    return result


def fixtures(scenario):
    """Small authored engine source sets for review scenarios."""
    base = {'provider': 'fixture', 'retrieval_mode': 'fixture',
            'published_at': '2026-09-01T00:00:00Z', 'retrieved_at': '2026-12-31T00:00:00Z',
            'access_status': 'ok', 'truncated': False}
    records = {
        'commitment': [
            ('https://billing.acme.example/plans', 'Acme plans and billing',
             'Acme Pro costs $15 monthly with a 12-month binding commitment. The advertised monthly price is billed each month.'),
            ('https://terms.acme.example/pro', 'Acme Pro service terms',
             'The Acme Pro binding commitment applies to this plan. Early cancellation may require payment of the remaining commitment.'),
        ],
        'dispute': [
            ('https://billing.acme.example/current', 'Acme current pricing',
             'Acme Pro costs $15 monthly under the current plan.'),
            ('https://archive.acme.example/offer', 'Acme promotional offer',
             'Acme Pro costs $12 monthly during the introductory offer. The offer applies for 3 months.'),
        ],
        'missing_terms': [
            ('https://help.acme.example/cancel', 'Acme cancellation help',
             'Contact Acme support to ask about cancellation. This page does not state a minimum term or an early cancellation fee.'),
        ],
    }
    if scenario not in records:
        raise ValueError('unknown scenario')
    return [dict(base, url=url, title=title, text=text) for url, title, text in records[scenario]]
